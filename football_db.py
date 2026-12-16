# -*- coding: utf-8 -*-
"""Persistencia del dominio Futbol, desacoplada de la BD de NBA.

Archivo propio (football_analytics.db junto a nba_analytics.db), SQLite WAL,
escritura controlada con wal_checkpoint(TRUNCATE) al sellar snapshots y
lectura segura mode=ro + query_only en modo solo lectura. Las metricas xG y
npxG se guardan por proveedor en tablas separadas: nunca se mezclan escalas.
"""
from __future__ import annotations

import json
import math
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import DB_PATH as NBA_DB_PATH
from football_engine import (
    COMPETITIONS,
    ENGINE_NAME,
    ENGINE_VERSION,
    analyze_match,
    apply_congestion,
    apply_fatigue_load,
    fatigue_load,
    apply_script_adjustment,
    circuit_breaker,
    clamp,
    classify_script,
    clv_pct,
    estimate_lambdas,
    fuse_lambdas,
    motivation_factor,
    select_top_pick,
    select_two_picks,
    settle_selection,
    summarize_evaluations,
    temporal_weights,
)

DEMO_PROVIDER = "demo_opta"
DEMO_PROVIDER2 = "demo_wyscout"

SCHEMA = """
CREATE TABLE IF NOT EXISTS competitions (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    grp TEXT NOT NULL,
    country TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS teams (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    short_name TEXT NOT NULL DEFAULT '',
    country TEXT NOT NULL DEFAULT '',
    logo_url TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS team_aliases (
    team_id INTEGER NOT NULL REFERENCES teams(id),
    alias TEXT NOT NULL,
    provider TEXT NOT NULL DEFAULT 'manual',
    PRIMARY KEY (alias, provider)
);
CREATE TABLE IF NOT EXISTS matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    competition_code TEXT NOT NULL REFERENCES competitions(code),
    provider TEXT NOT NULL DEFAULT 'demo',
    provider_match_id TEXT NOT NULL,
    match_date TEXT NOT NULL,
    home_team_id INTEGER NOT NULL REFERENCES teams(id),
    away_team_id INTEGER NOT NULL REFERENCES teams(id),
    home_goals INTEGER,
    away_goals INTEGER,
    status TEXT NOT NULL DEFAULT 'scheduled',
    period TEXT NOT NULL DEFAULT '',
    clock TEXT NOT NULL DEFAULT '',
    status_detail TEXT NOT NULL DEFAULT '',
    UNIQUE (provider, provider_match_id)
);
CREATE TABLE IF NOT EXISTS match_metrics (
    match_id INTEGER NOT NULL REFERENCES matches(id),
    team_id INTEGER NOT NULL REFERENCES teams(id),
    provider TEXT NOT NULL,
    xg REAL,
    npxg REAL,
    shots_on_target REAL,
    shots REAL,
    PRIMARY KEY (match_id, team_id, provider)
);
CREATE TABLE IF NOT EXISTS team_season_metrics (
    team_id INTEGER NOT NULL REFERENCES teams(id),
    provider TEXT NOT NULL,
    season TEXT NOT NULL DEFAULT '2026',
    sample_matches INTEGER NOT NULL DEFAULT 0,
    xg_for_avg REAL,
    xg_against_avg REAL,
    npxg_for_avg REAL,
    npxg_against_avg REAL,
    updated_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (team_id, provider, season)
);
CREATE TABLE IF NOT EXISTS elo_daily (
    team_id INTEGER NOT NULL REFERENCES teams(id),
    day TEXT NOT NULL,
    elo REAL NOT NULL,
    PRIMARY KEY (team_id, day)
);
CREATE TABLE IF NOT EXISTS market_odds_ticks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id INTEGER NOT NULL REFERENCES matches(id),
    market TEXT NOT NULL,
    selection TEXT NOT NULL,
    line REAL,
    bookmaker TEXT NOT NULL DEFAULT 'demo',
    odds_decimal REAL NOT NULL,
    odds_input TEXT NOT NULL DEFAULT '',
    ts TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_odds_ticks_match ON market_odds_ticks(match_id, market, selection);
CREATE TABLE IF NOT EXISTS model_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id INTEGER NOT NULL REFERENCES matches(id),
    params_json TEXT NOT NULL DEFAULT '{}',
    rho REAL NOT NULL DEFAULT -0.08,
    xi REAL NOT NULL DEFAULT 0.001,
    max_goals INTEGER NOT NULL DEFAULT 8,
    created_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS team_strengths (
    team_id INTEGER NOT NULL REFERENCES teams(id),
    competition_code TEXT NOT NULL REFERENCES competitions(code),
    as_of_date TEXT NOT NULL,
    provider TEXT NOT NULL DEFAULT 'demo_opta',
    metric TEXT NOT NULL DEFAULT 'xg',
    attack REAL NOT NULL,
    defence REAL NOT NULL,
    sample_matches INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (team_id, competition_code, as_of_date, provider)
);
CREATE TABLE IF NOT EXISTS prediction_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model_run_id INTEGER NOT NULL REFERENCES model_runs(id),
    match_id INTEGER NOT NULL REFERENCES matches(id),
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'frozen')),
    lambda_home REAL NOT NULL,
    lambda_away REAL NOT NULL,
    markets_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT '',
    sealed_at TEXT
);
CREATE TRIGGER IF NOT EXISTS trg_snapshot_frozen_immutable
BEFORE UPDATE ON prediction_snapshots
WHEN OLD.status = 'frozen'
BEGIN
    SELECT RAISE(ABORT, 'prediction_snapshots FROZEN es inmutable');
END;
CREATE TABLE IF NOT EXISTS picks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_id INTEGER NOT NULL REFERENCES prediction_snapshots(id),
    market TEXT NOT NULL,
    selection TEXT NOT NULL,
    line REAL,
    prob REAL,
    odds REAL,
    ev_pct REAL,
    kelly REAL,
    stake_units REAL,
    closing_odds REAL,
    clv_pct REAL,
    created_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS pick_settlements (
    pick_id INTEGER PRIMARY KEY REFERENCES picks(id),
    result TEXT NOT NULL CHECK (result IN ('win', 'push', 'loss', 'void')),
    profit_units REAL NOT NULL DEFAULT 0,
    settled_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS rag_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS tactical_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    chunk_text TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def resolve_db_path() -> Path:
    env = os.environ.get("FOOTBALL_DB_PATH") or os.environ.get("MAVERICKS_FOOTBALL_DB")
    if env:
        return Path(env)
    return Path(NBA_DB_PATH).parent / "football_analytics.db"


def is_readonly_mode() -> bool:
    return os.environ.get("MAVERICKS_READ_ONLY") == "1"


def _configure(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA foreign_keys=ON;")


def init_schema(conn: sqlite3.Connection) -> Dict[str, bool]:
    """Crea el esquema completo; FTS5 y sqlite-vec son opcionales y nunca
    rompen el arranque si el entorno no los soporta."""
    _configure(conn)
    conn.executescript(SCHEMA)
    # Migracion suave para BDs de futbol creadas antes de period/clock/status_detail.
    try:
        _cols = {r[1] for r in conn.execute("PRAGMA table_info(matches)").fetchall()}
        for _col in ("period", "clock", "status_detail"):
            if _col not in _cols:
                conn.execute(f"ALTER TABLE matches ADD COLUMN {_col} TEXT NOT NULL DEFAULT ''")
        _tcols = {r[1] for r in conn.execute("PRAGMA table_info(teams)").fetchall()}
        if "logo_url" not in _tcols:
            conn.execute("ALTER TABLE teams ADD COLUMN logo_url TEXT NOT NULL DEFAULT ''")
        _pcols = {r[1] for r in conn.execute("PRAGMA table_info(picks)").fetchall()}
        if "closing_odds" not in _pcols:
            conn.execute("ALTER TABLE picks ADD COLUMN closing_odds REAL")
        if "clv_pct" not in _pcols:
            conn.execute("ALTER TABLE picks ADD COLUMN clv_pct REAL")
        _mcols = {r[1] for r in conn.execute("PRAGMA table_info(match_metrics)").fetchall()}
        if "shots_on_target" not in _mcols:
            conn.execute("ALTER TABLE match_metrics ADD COLUMN shots_on_target REAL")
        if "shots" not in _mcols:
            conn.execute("ALTER TABLE match_metrics ADD COLUMN shots REAL")
        conn.commit()
    except Exception:
        pass
    caps: Dict[str, bool] = {}
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS tactical_chunks_fts "
            "USING fts5(source, chunk_text, tokenize='porter unicode61')"
        )
        conn.commit()
        caps["fts5"] = True
    except Exception:
        caps["fts5"] = False
    caps["sqlite_vec"] = _try_sqlite_vec(conn)
    for k, v in caps.items():
        conn.execute(
            "INSERT OR REPLACE INTO rag_meta(key, value) VALUES (?, ?)",
            (f"capability_{k}", "1" if v else "0"),
        )
    conn.commit()
    return caps


def _try_sqlite_vec(conn: sqlite3.Connection) -> bool:
    try:
        import sqlite_vec  # type: ignore

        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS tactical_vec "
            "USING vec0(chunk_id INTEGER PRIMARY KEY, embedding float[8])"
        )
        conn.commit()
        return True
    except Exception:
        return False


def connect(path: Optional[Path] = None, readonly: Optional[bool] = None) -> sqlite3.Connection:
    """Conexion de Futbol segun el modo:
    - writable: crea/abre el archivo WAL y el esquema (con seed si es nueva).
    - readonly con archivo existente: mode=ro + query_only.
    - readonly sin archivo (p.ej. Fly): memoria con esquema + seed demo.
    """
    if readonly is None:
        readonly = is_readonly_mode()
    path = Path(path) if path else resolve_db_path()
    if readonly:
        if path.exists():
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON;")
            conn.execute("PRAGMA cache_size=-1000;")
            conn.execute("PRAGMA mmap_size=0;")
            conn.execute("PRAGMA temp_store=FILE;")
            _configure(conn)
            return conn
        conn = sqlite3.connect(":memory:", timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=MEMORY;")
        init_schema(conn)
        seed_base(conn)
        return conn
    path.parent.mkdir(parents=True, exist_ok=True)
    existed = path.exists()
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    init_schema(conn)
    tops = conn.execute("SELECT COUNT(*) c FROM competitions").fetchone()
    if not existed or not tops or not tops["c"]:
        seed_base(conn)
    return conn


def seal_snapshot(conn: sqlite3.Connection, snapshot_id: int) -> Dict[str, Any]:
    """Sella un snapshot (DRAFT -> FROZEN) y consolida el WAL.

    El disparador BEFORE UPDATE bloquea cualquier cambio posterior sobre
    filas ya FROZEN.
    """
    now = _now()
    cur = conn.execute(
        "UPDATE prediction_snapshots SET status='frozen', sealed_at=? WHERE id=? AND status='draft'",
        (now, snapshot_id),
    )
    conn.commit()
    if cur.rowcount == 0:
        row = conn.execute("SELECT status FROM prediction_snapshots WHERE id=?", (snapshot_id,)).fetchone()
        return {"sealed": False, "reason": "no_encontrado_o_ya_sellado",
                "status": row["status"] if row else None}
    checkpoint = conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()
    conn.commit()
    return {"sealed": True, "snapshot_id": snapshot_id, "sealed_at": now,
            "wal_checkpoint": list(checkpoint) if checkpoint else None}


# --------------------------------------------------------------------------
# Datos demo (deterministas, sin red): una eliminatoria UEFA y una liga con
# linea asiatica de cuarto de gol, con metricas xG y npxG de dos proveedores
# --------------------------------------------------------------------------
_DEMO_TEAMS = [
    ("Arsenal", "ARS", "England", 1.92, 0.98, 1.61, 0.88, 2050),
    ("Bayern München", "BAY", "Germany", 2.21, 1.05, 1.83, 0.94, 2080),
    ("Real Madrid", "RMA", "Spain", 2.05, 1.12, 1.74, 1.01, 2040),
    ("Girona", "GIR", "Spain", 1.48, 1.52, 1.29, 1.40, 1780),
]
_DEMO_MATCHES = [
    # (external_id, competition, fecha, home, away, odds_map)
    ("demo-ucl-ars-bay", "CL", "2026-12-16", "Arsenal", "Bayern München",
     {"1X2": {"home": 2.30, "draw": 3.40, "away": 2.90},
      "AH": {"line_home": -0.25, "home": 1.95, "away": 1.95},
      "OU": {"line": 2.75, "over": 1.95, "under": 1.95},
      "BTTS": {"yes": 1.75, "no": 2.05}}),
    ("demo-pd-rma-gir", "PD", "2026-12-13", "Real Madrid", "Girona",
     {"1X2": {"home": 1.45, "draw": 4.50, "away": 6.50},
      "AH": {"line_home": -1.25, "home": 1.98, "away": 1.92},
      "OU": {"line": 3.5, "over": 1.95, "under": 1.95},
      "BTTS": {"yes": 1.85, "no": 1.95}}),
]


def _team_id(conn: sqlite3.Connection, name: str) -> int:
    row = conn.execute("SELECT id FROM teams WHERE name=?", (name,)).fetchone()
    return int(row["id"])


def seed_base(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Siembra minima permanente: solo las competiciones (sin partidos demo).

    Los partidos demo ficticios NO se siembran nunca en la BD real; solo
    existen bajo demanda en tests/demo en memoria via build_demo_scenario.
    """
    for c in COMPETITIONS:
        conn.execute("INSERT OR IGNORE INTO competitions(code,name,grp,country) VALUES (?,?,?,?)",
                     (c["code"], c["name"], c["group"], c["country"]))
    conn.commit()
    return {"competitions": len(COMPETITIONS)}


def seed_demo(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Siembra equipos/metricas demo (sin partidos). Los partidos demo se
    crean solo con build_demo_scenario (tests/demo en memoria)."""
    now = _now()
    for c in COMPETITIONS:
        conn.execute("INSERT OR IGNORE INTO competitions(code,name,grp,country) VALUES (?,?,?,?)",
                     (c["code"], c["name"], c["group"], c["country"]))
    team_rows = {}
    for name, short, country, xgf, xga, nxgf, nxga, elo in _DEMO_TEAMS:
        conn.execute("INSERT OR IGNORE INTO teams(name,short_name,country) VALUES (?,?,?)",
                     (name, short, country))
        tid = _team_id(conn, name)
        team_rows[name] = tid
        conn.execute("INSERT OR IGNORE INTO team_aliases(team_id,alias,provider) VALUES (?,?,?)",
                     (tid, name, "demo"))
        conn.execute("INSERT OR IGNORE INTO team_aliases(team_id,alias,provider) VALUES (?,?,?)",
                     (tid, short, "demo"))
        # Dos proveedores, escalas distintas y separadas (nunca mezclar).
        conn.execute(
            "INSERT OR IGNORE INTO team_season_metrics"
            "(team_id,provider,season,sample_matches,xg_for_avg,xg_against_avg,npxg_for_avg,npxg_against_avg,updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (tid, DEMO_PROVIDER, "2026", 14, xgf, xga, nxgf, nxga, now))
        conn.execute(
            "INSERT OR IGNORE INTO team_season_metrics"
            "(team_id,provider,season,sample_matches,xg_for_avg,xg_against_avg,npxg_for_avg,npxg_against_avg,updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (tid, DEMO_PROVIDER2, "2026", 14, xgf * 0.94, xga * 0.97, nxgf * 0.91, nxga * 0.95, now))
        conn.execute("INSERT OR IGNORE INTO elo_daily(team_id,day,elo) VALUES (?,?,?)",
                     (tid, "2026-12-12", float(elo)))
    conn.commit()
    return {"matches": []}


def build_demo_scenario(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Crea los partidos demo + snapshots FROZEN solo bajo demanda explicita
    (tests en memoria / demo). connect() nunca lo invoca."""
    seed_demo(conn)
    now = _now()
    seeded_matches = []
    for ext_id, comp, date, home_name, away_name, odds_map in _DEMO_MATCHES:
        existing = conn.execute("SELECT id FROM matches WHERE provider='demo' AND provider_match_id=?",
                                (ext_id,)).fetchone()
        if existing:
            seeded_matches.append(int(existing["id"]))
            continue
        home_id, away_id = _team_id(conn, home_name), _team_id(conn, away_name)
        cur = conn.execute(
            "INSERT INTO matches(competition_code,provider,provider_match_id,match_date,home_team_id,away_team_id,status)"
            " VALUES (?,?,?,?,?,?,'scheduled')",
            (comp, "demo", ext_id, date, home_id, away_id))
        match_id = int(cur.lastrowid)
        # Cuotas demo como ticks (para EV en vivo desde BD).
        for market, sel_map in odds_map.items():
            line = sel_map.get("line_home") if market == "AH" else sel_map.get("line")
            for sel, dec in sel_map.items():
                if sel.startswith("line"):
                    continue
                conn.execute(
                    "INSERT INTO market_odds_ticks(match_id,market,selection,line,bookmaker,odds_decimal,odds_input,ts)"
                    " VALUES (?,?,?,?,?,?,?,?)",
                    (match_id, market, sel, line, "demo", float(dec), "", now))
        # Metricas por partido (proveedor demo_opta, xG; el otro queda en agregados).
        metrics = {t[0]: t for t in _DEMO_TEAMS}
        for tid, nm in ((home_id, home_name), (away_id, away_name)):
            m = metrics[nm]
            conn.execute(
                "INSERT OR IGNORE INTO match_metrics(match_id,team_id,provider,xg,npxg) VALUES (?,?,?,?,?)",
                (match_id, tid, DEMO_PROVIDER, m[3], m[5]))
        conn.commit()
        # Analisis demo y snapshot sellado.
        seeded_matches.append(match_id)
        _build_demo_snapshot(conn, match_id, comp, home_name, away_name, odds_map, now)
    return {"matches": seeded_matches}


def _sot_form_rows(conn: sqlite3.Connection, tid: int, before_iso: Optional[str] = None) -> Dict[str, Any]:
    """Forma SoT (ultimos 5) y medias de temporada desde filas ESPN."""
    try:
        q = ("SELECT m.match_date AS md, mm.shots_on_target AS sot, opp.shots_on_target AS opp_sot "
             "FROM match_metrics mm JOIN matches m ON m.id=mm.match_id "
             "LEFT JOIN match_metrics opp ON opp.match_id=mm.match_id AND opp.team_id != mm.team_id AND opp.provider='espn' "
             "WHERE mm.team_id=? AND mm.provider='espn' AND mm.shots_on_target IS NOT NULL AND m.status='final' ")
        args: List[Any] = [tid]
        if before_iso:
            q += "AND substr(m.match_date,1,10) < ? "
            args.append(str(before_iso)[:10])
        q += "ORDER BY m.match_date"
        rows = [dict(r) for r in conn.execute(q, args).fetchall()]
    except Exception:
        return {}
    if len(rows) < 3:
        return {}

    def _avg(vals):
        vals = [float(v) for v in vals if v is not None]
        return (sum(vals) / len(vals)) if vals else None

    last5 = rows[-5:]
    return {"sot_for": _avg([r["sot"] for r in last5]), "sot_against": _avg([r["opp_sot"] for r in last5]),
            "sot_for_avg": _avg([r["sot"] for r in rows]), "sot_against_avg": _avg([r["opp_sot"] for r in rows])}


def _venue_form_from_rows(rows: List[Dict[str, Any]], tid: int) -> Dict[str, Any]:
    """Splits casa/fuera + forma ultimos 5 desde filas por partido homogeneas.

    Cada fila: {hid, xg, npxg, sot, opp_xg, opp_npxg, opp_sot} (metricas del
    equipo y del rival en ese partido, misma fuente). Sin muestra -> {}.
    """
    def _avg(vals):
        vals = [float(v) for v in vals if v is not None]
        return (sum(vals) / len(vals)) if vals else None

    home_rows = [r for r in rows if int(r["hid"]) == tid]
    away_rows = [r for r in rows if int(r["hid"]) != tid]
    out: Dict[str, Any] = {}
    for met, col, opp in (("xg", "xg", "opp_xg"), ("npxg", "npxg", "opp_npxg")):
        out[f"venue_{met}_for_home"] = _avg([r.get(col) for r in home_rows])
        out[f"venue_{met}_against_home"] = _avg([r.get(opp) for r in home_rows])
        out[f"venue_{met}_for_away"] = _avg([r.get(col) for r in away_rows])
        out[f"venue_{met}_against_away"] = _avg([r.get(opp) for r in away_rows])
    if len(rows) >= 3:
        last5 = rows[-5:]
        out["form_recent"] = {
            "gf_xg": _avg([r.get("xg") for r in last5]), "ga_xg": _avg([r.get("opp_xg") for r in last5]),
            "gf_npxg": _avg([r.get("npxg") for r in last5]), "ga_npxg": _avg([r.get("opp_npxg") for r in last5]),
            "sot_for": _avg([r.get("sot") for r in last5]), "sot_against": _avg([r.get("opp_sot") for r in last5]),
        }
        out["sot_for_avg"] = _avg([r.get("sot") for r in rows])
        out["sot_against_avg"] = _avg([r.get("opp_sot") for r in rows])
    return out


def _metrics_for(conn: sqlite3.Connection, team_name: str, provider: str = DEMO_PROVIDER, metric: str = "xg",
                 before_iso: Optional[str] = None) -> Dict[str, Any]:
    tid = _team_id(conn, team_name)
    # Prioridad de fuente homogenea: understat > la pedida (demo) > ninguna.
    # Nunca mezclar proveedores: se devuelve `source` para que el llamador
    # solo use npxG si AMBOS equipos comparten la misma fuente con npxG.
    row = None
    row_provider = None
    for cand in ("understat", "footballdata", provider, DEMO_PROVIDER):
        if cand == row_provider:
            continue
        r = conn.execute(
            "SELECT * FROM team_season_metrics WHERE team_id=? AND provider=? ORDER BY season DESC LIMIT 1",
            (tid, cand)).fetchone()
        if r:
            row, row_provider = r, cand
            break
    elo_row = conn.execute("SELECT elo FROM elo_daily WHERE team_id=? ORDER BY day DESC LIMIT 1", (tid,)).fetchone()
    base = {"sample_matches": 0, "elo": float(elo_row["elo"]) if elo_row else None, "source": None}
    if row:
        base.update({"sample_matches": row["sample_matches"], "source": row_provider,
                     "xg_for_avg": row["xg_for_avg"], "xg_against_avg": row["xg_against_avg"],
                     "npxg_for_avg": row["npxg_for_avg"], "npxg_against_avg": row["npxg_against_avg"]})
        try:
            _q = ("SELECT m.match_date AS md, m.home_team_id AS hid, mm.xg AS xg, mm.npxg AS npxg, "
                  "mm.shots_on_target AS sot, opp.xg AS opp_xg, opp.npxg AS opp_npxg, opp.shots_on_target AS opp_sot "
                  "FROM match_metrics mm JOIN matches m ON m.id=mm.match_id "
                  "LEFT JOIN match_metrics opp ON opp.match_id=mm.match_id AND opp.team_id != mm.team_id AND opp.provider=mm.provider "
                  "WHERE mm.team_id=? AND mm.provider=? AND m.status='final' ")
            _args = [tid, row_provider]
            if before_iso:
                _q += "AND substr(m.match_date,1,10) < ? "
                _args.append(str(before_iso)[:10])
            _q += "ORDER BY m.match_date"
            _prows = [dict(r) for r in conn.execute(_q, _args).fetchall()]
            if _prows:
                base.update(_venue_form_from_rows(_prows, tid))
                # SoT de forma via espn si esta fuente no trae tiros.
                if base.get("form_recent") is not None and base["form_recent"].get("sot_for") is None:
                    _sr = _sot_form_rows(conn, tid, before_iso)
                    if _sr:
                        base["form_recent"].update(_sr)
                        base.setdefault("sot_for_avg", _sr.get("sot_for_avg"))
                        base.setdefault("sot_against_avg", _sr.get("sot_against_avg"))
        except Exception:
            pass
        return base
    # Fallback sin metricas de proveedor: goles reales ponderados por xi
    # sobre los partidos ya jugados en BD (nunca mezcla con xG de proveedor).
    try:
        _pq = ("SELECT match_date, home_team_id, away_team_id, home_goals, away_goals FROM matches "
               "WHERE status='final' AND home_goals IS NOT NULL AND away_goals IS NOT NULL AND (home_team_id=? OR away_team_id=?) ")
        _pargs: List[Any] = [tid, tid]
        if before_iso:
            _pq += "AND substr(match_date,1,10) < ? "
            _pargs.append(str(before_iso)[:10])
        _pq += "ORDER BY match_date"
        played = conn.execute(_pq, _pargs).fetchall()
    except Exception:
        played = []
    if played:
        from datetime import datetime as _dt
        def _d(s):
            try:
                return _dt.fromisoformat(str(s)[:10]).date()
            except Exception:
                return None
        dated = [(_d(r["match_date"]), r) for r in played]
        dated = [(d, r) for d, r in dated if d is not None]
        if dated:
            ref = max(d for d, _ in dated)
            ages = [(ref - d).days for d, _ in dated]
            ws = temporal_weights(ages)
            scored = conceded = 0.0
            for w, (_d0, r) in zip(ws, dated):
                if int(r["home_team_id"]) == tid:
                    scored += w * float(r["home_goals"])
                    conceded += w * float(r["away_goals"])
                else:
                    scored += w * float(r["away_goals"])
                    conceded += w * float(r["home_goals"])
            tw = sum(ws)
            if tw > 0:
                base.update({"sample_matches": len(dated), "source": "goals_espn",
                             "xg_for_avg": scored / tw, "xg_against_avg": conceded / tw,
                             "npxg_for_avg": scored / tw, "npxg_against_avg": conceded / tw})
                try:
                    _vrows = []
                    for _d0, r in dated:
                        _ish = int(r["home_team_id"]) == tid
                        _gf = float(r["home_goals"]) if _ish else float(r["away_goals"])
                        _ga = float(r["away_goals"]) if _ish else float(r["home_goals"])
                        _vrows.append({"hid": int(r["home_team_id"]), "xg": _gf, "opp_xg": _ga,
                                       "npxg": _gf, "opp_npxg": _ga, "sot": None, "opp_sot": None})
                    _ov = _venue_form_from_rows(_vrows, tid)
                    _sr = _sot_form_rows(conn, tid, before_iso)
                    if _sr:
                        _ov.setdefault("form_recent", {}).update(
                            {k: _sr[k] for k in ("sot_for", "sot_against") if _sr.get(k) is not None})
                        _ov["sot_for_avg"] = _sr.get("sot_for_avg")
                        _ov["sot_against_avg"] = _sr.get("sot_against_avg")
                    base.update(_ov)
                except Exception:
                    pass
    return base


def _build_demo_snapshot(conn, match_id, comp, home_name, away_name, odds_map, now) -> int:
    home_m = _metrics_for(conn, home_name)
    away_m = _metrics_for(conn, away_name)
    lam = estimate_lambdas(home_m, away_m, metric="xg")
    analysis = analyze_match(lam["lambda_home"], lam["lambda_away"], odds_map=odds_map,
                             home_name=home_name, away_name=away_name)
    cur = conn.execute(
        "INSERT INTO model_runs(match_id,params_json,rho,xi,max_goals,created_at) VALUES (?,?,?,?,?,?)",
        (match_id, json.dumps({"metric": "xg", "provider": DEMO_PROVIDER, "demo": True}), -0.08, 0.001, 8, now))
    run_id = int(cur.lastrowid)
    markets_payload = {"markets": analysis["markets"], "rows": analysis["rows"],
                       "lambda_home": analysis["lambda_home"], "lambda_away": analysis["lambda_away"]}
    cur = conn.execute(
        "INSERT INTO prediction_snapshots(model_run_id,match_id,status,lambda_home,lambda_away,markets_json,created_at)"
        " VALUES (?,?, 'draft', ?, ?, ?, ?)",
        (run_id, match_id, analysis["lambda_home"], analysis["lambda_away"],
         json.dumps(markets_payload), now))
    snap_id = int(cur.lastrowid)
    conn.commit()
    seal_snapshot(conn, snap_id)
    for r in analysis["rows"]:
        if r["ev_pct"] is None or r["action"] == "veto":
            continue
        conn.execute(
            "INSERT INTO picks(snapshot_id,market,selection,line,prob,odds,ev_pct,kelly,stake_units,created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (snap_id, r["market"], r["selection"], r["line"], r["prob"], r["odds"],
             r["ev_pct"], r["kelly"], round(r["kelly"] * r["stake_factor"] * 100.0, 2), now))
    conn.commit()
    return snap_id


def register_match_pick(conn: sqlite3.Connection, match_id: int) -> Dict[str, Any]:
    """Persiste run + snapshot FROZEN + hasta dos picks si aun no existe para el
    partido (idempotente). No reescribe snapshots ya sellados."""
    existing = conn.execute(
        "SELECT id FROM prediction_snapshots WHERE match_id=? AND status='frozen' ORDER BY id DESC LIMIT 1",
        (int(match_id),)).fetchone()
    if existing:
        return {"registered": False, "reason": "ya_hay_snapshot_frozen", "snapshot_id": int(existing[0])}
    _mrow = conn.execute("SELECT status FROM matches WHERE id=?", (int(match_id),)).fetchone()
    if _mrow and str(_mrow[0] or "").lower().startswith("final"):
        # Nunca crear un pick "oficial" retroactivo para un partido ya jugado.
        return {"registered": False, "reason": "partido_finalizado_sin_snapshot_previo"}
    a = match_analysis(conn, int(match_id))
    picks = a.get("picks2") or ([a["pick"]] if a.get("pick") else [])
    if not picks:
        return {"registered": False, "reason": "sin_pick_valido"}
    now = _now()
    cur = conn.execute(
        "INSERT INTO model_runs(match_id,params_json,rho,xi,max_goals,created_at) VALUES (?,?,?,?,?,?)",
        (int(match_id), json.dumps({"source": "register_analysis", "metrics_source": a.get("metrics_source"),
                                     "congestion": a.get("congestion")}), -0.08, 0.001, 8, now))
    run_id = int(cur.lastrowid)
    payload = {"markets": a["markets"], "rows": a["rows"], "lambdas": a["lambdas"],
               "congestion": a.get("congestion"), "metrics_source": a.get("metrics_source")}
    cur = conn.execute(
        "INSERT INTO prediction_snapshots(model_run_id,match_id,status,lambda_home,lambda_away,markets_json,created_at)"
        " VALUES (?,?,'draft',?,?,?,?)",
        (run_id, int(match_id), a["lambdas"]["home"], a["lambdas"]["away"], json.dumps(payload), now))
    snap_id = int(cur.lastrowid)
    conn.commit()
    seal_snapshot(conn, snap_id)
    pick_ids = []
    for pick in picks[:2]:
        cur = conn.execute(
            "INSERT INTO picks(snapshot_id,market,selection,line,prob,odds,ev_pct,kelly,stake_units,created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (snap_id, pick["market"], pick["selection"], pick.get("line"), pick.get("prob"), pick.get("odds"),
             pick.get("ev_pct"), pick.get("kelly"), pick.get("stake_units"), now))
        pick_ids.append(int(cur.lastrowid))
    conn.commit()
    return {"registered": True, "snapshot_id": snap_id, "pick_id": pick_ids[0], "pick_ids": pick_ids}


def settle_finished_picks(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Liquida picks de partidos finalizados: resultado, profit, cuota de
    cierre (ultimo tick) y CLV = (entrada/cierre - 1)*100."""
    rows = conn.execute(
        "SELECT p.id AS pick_id, p.market, p.selection, p.line, p.odds, p.stake_units, "
        "m.home_goals, m.away_goals, sn.match_id AS match_id "
        "FROM picks p JOIN prediction_snapshots sn ON sn.id=p.snapshot_id "
        "JOIN matches m ON m.id=sn.match_id "
        "WHERE m.status='final' AND m.home_goals IS NOT NULL AND m.away_goals IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM pick_settlements s WHERE s.pick_id=p.id)").fetchall()
    settled = 0
    for r in rows:
        result, factor = settle_selection(r["market"], r["selection"], r["line"],
                                          int(r["home_goals"]), int(r["away_goals"]))
        crow = conn.execute(
            "SELECT odds_decimal FROM market_odds_ticks WHERE match_id=? AND market=? AND selection=? "
            "ORDER BY ts DESC, id DESC LIMIT 1",
            (int(r["match_id"]), r["market"], r["selection"])).fetchone()
        closing = float(crow[0]) if crow and crow[0] else None
        clv = clv_pct(r["odds"], closing)
        stake = float(r["stake_units"] or 0.0)
        odds = float(r["odds"] or 0.0)
        profit = stake * (factor * (odds - 1.0) if factor > 0 else factor) if odds > 1.0 else 0.0
        conn.execute(
            "INSERT INTO pick_settlements(pick_id,result,profit_units,settled_at) VALUES (?,?,?,?)",
            (int(r["pick_id"]), result, round(profit, 2), _now()))
        conn.execute("UPDATE picks SET closing_odds=?, clv_pct=? WHERE id=?",
                     (closing, clv, int(r["pick_id"])))
        settled += 1
    conn.commit()
    return {"settled": settled}


def audit_summary(conn: sqlite3.Connection, as_of: Optional[str] = None,
                  window_days: int = 30) -> Dict[str, Any]:
    """Auditoria walk-forward sobre picks liquidados (sin shuffling):
    metricas por (competicion, mercado) hasta `as_of` y breakers recientes."""
    rows = conn.execute(
        "SELECT m.competition_code AS competition, substr(m.match_date,1,10) AS eval_date, "
        "p.market, p.selection, p.prob, p.odds, p.closing_odds, p.clv_pct, s.result, s.profit_units "
        "FROM picks p JOIN prediction_snapshots sn ON sn.id=p.snapshot_id "
        "JOIN matches m ON m.id=sn.match_id JOIN pick_settlements s ON s.pick_id=p.id "
        "ORDER BY m.match_date, p.id").fetchall()
    eval_rows = [dict(r) for r in rows]
    if as_of is None:
        as_of = max((str(r.get("eval_date") or "")[:10] for r in eval_rows), default=None)
    as_of_s = str(as_of)[:10] if as_of else None
    in_window = [r for r in eval_rows if as_of_s is None or str(r.get("eval_date") or "")[:10] <= as_of_s]
    groups = summarize_evaluations(eval_rows, as_of=as_of_s)
    # Ventana reciente por conteo: ultimos 60 liquidados por (liga, mercado).
    from collections import defaultdict as _dd
    _by_group: Dict[Tuple[str, str], List[Dict[str, Any]]] = _dd(list)
    for r in eval_rows:
        if as_of_s and str(r.get("eval_date") or "")[:10] > as_of_s:
            continue
        _by_group[(str(r.get("competition")), str(r.get("market")))].append(r)
    recent: List[Dict[str, Any]] = []
    for _items in _by_group.values():
        _decided = [r for r in _items if r.get("result") in ("win", "loss")]
        recent.extend(_decided[-60:])
        recent.extend([r for r in _items if r.get("result") == "push"])
    recent_groups = summarize_evaluations(recent, as_of=as_of_s)
    breakers: Dict[str, Any] = {}
    for g in recent_groups:
        b = circuit_breaker(g.get("ece"), g.get("avg_clv_pct"), g.get("n_decided") or g.get("n") or 0)
        g["breaker"] = b
        breakers[f"{g['competition']}|{g['market']}"] = b
    # Pausa global: Brier del modelo vs Brier implicito de cierre (n>=150 pares).
    _global: Dict[str, Any] = {"n": 0, "paused": False, "brier_ratio": None}
    _paired = [r for r in eval_rows
               if r.get("result") in ("win", "loss") and r.get("prob") is not None
               and r.get("closing_odds") and (as_of_s is None or str(r.get("eval_date") or "")[:10] <= as_of_s)]
    _global["n"] = len(_paired)
    if len(_paired) >= 150:
        from football_engine import brier_score as _bs
        _outcomes = [1 if r["result"] == "win" else 0 for r in _paired]
        _mb = _bs([float(r["prob"]) for r in _paired], _outcomes)
        _bb = _bs([min(0.999, max(0.001, 1.0 / float(r["closing_odds"]))) for r in _paired], _outcomes)
        if _mb is not None and _bb:
            _ratio = round(float(_mb) / float(_bb), 3)
            _global.update({"brier": _mb, "baseline_brier": _bb, "brier_ratio": _ratio})
            _gb = circuit_breaker(None, None, len(_paired), brier_ratio=_ratio)
            _global["paused"] = _gb.get("status") == "paused"
            if _global["paused"]:
                breakers["*"] = _gb
    by_competition = summarize_evaluations([dict(r, market="ALL") for r in eval_rows], as_of=as_of_s)
    return {
        "as_of": as_of_s, "window_days": int(window_days or 30),
        "total_settled": len(in_window),
        "groups": groups, "recent_groups": recent_groups,
        "by_competition": by_competition, "breakers": breakers, "global": _global,
        "engine": {"name": ENGINE_NAME, "version": ENGINE_VERSION},
        "sufficient_any": any(bool(b.get("sufficient")) for b in breakers.values()),
    }


def get_team_logo(conn: sqlite3.Connection, team_id: int) -> Optional[str]:
    """URL de logo ESPN guardada para el equipo (None si no hay)."""
    try:
        row = conn.execute("SELECT logo_url FROM teams WHERE id=?", (int(team_id),)).fetchone()
        return (row[0] or None) if row else None
    except Exception:
        return None


def list_competitions(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    rows = conn.execute("SELECT code,name,grp,country FROM competitions ORDER BY grp DESC, code").fetchall()
    return [dict(r) for r in rows]


def list_matches(conn: sqlite3.Connection, competition: Optional[str] = None,
                 date_from: Optional[str] = None, date_exact: Optional[str] = None) -> List[Dict[str, Any]]:
    q = ("SELECT m.id, m.competition_code, m.provider, m.provider_match_id, m.home_team_id, m.away_team_id, m.match_date, m.status, m.home_goals, m.away_goals, "
         "m.period, m.clock, m.status_detail, ht.logo_url AS home_logo, at.logo_url AS away_logo, "
         "ht.name AS home, at.name AS away FROM matches m "
         "JOIN teams ht ON ht.id=m.home_team_id JOIN teams at ON at.id=m.away_team_id")
    # Si un partido demo coincide con uno real de ESPN (mismos equipos/fecha),
    # se muestra solo el real (sin duplicados en la lista).
    q += (" WHERE NOT (m.provider='demo' AND EXISTS ("
          "SELECT 1 FROM matches x JOIN teams xh ON xh.id=x.home_team_id "
          "JOIN teams xa ON xa.id=x.away_team_id "
          "WHERE x.provider='espn' AND xh.name=ht.name AND xa.name=at.name "
          "AND substr(x.match_date,1,10)=substr(m.match_date,1,10)))")
    args: tuple = ()
    if competition:
        q += " AND m.competition_code=?"
        args = (competition,)
    if date_exact:
        q += " AND substr(m.match_date,1,10)=?"
        args = args + (str(date_exact)[:10],)
    elif date_from:
        q += " AND substr(m.match_date,1,10)>=?"
        args = args + (str(date_from)[:10],)
    q += " ORDER BY m.match_date, m.id"
    return [dict(r) for r in conn.execute(q, args).fetchall()]


def _sot_rate(conn: sqlite3.Connection, team_id: int, before_iso: str) -> Tuple[Optional[float], int]:
    """Tasa SoT a favor ponderada (xi=0.002/dia) con shrinkage a la media de liga."""
    try:
        rows = conn.execute(
            "SELECT m.match_date, mm.shots_on_target FROM match_metrics mm "
            "JOIN matches m ON m.id=mm.match_id "
            "WHERE mm.team_id=? AND mm.provider='espn' AND mm.shots_on_target IS NOT NULL "
            "AND m.status='final' AND substr(m.match_date,1,10) < ? ORDER BY m.match_date",
            (team_id, str(before_iso)[:10])).fetchall()
    except Exception:
        return None, 0
    if not rows:
        return None, 0
    from datetime import date as _date
    try:
        ref = _date.fromisoformat(str(before_iso)[:10])
    except Exception:
        return None, 0
    num = den = 0.0
    used = 0
    for r in rows:
        try:
            age = max(0, (ref - _date.fromisoformat(str(r[0])[:10])).days)
            w = math.exp(-0.002 * age)
            num += w * float(r[1])
            den += w
            used += 1
        except Exception:
            continue
    if den <= 0 or used == 0:
        return None, 0
    rate = num / den
    try:
        lg = conn.execute(
            "SELECT AVG(shots_on_target) FROM match_metrics WHERE provider='espn' AND shots_on_target IS NOT NULL").fetchone()[0]
    except Exception:
        lg = None
    if lg:
        rate = (used * rate + 10.0 * float(lg)) / (used + 10.0)
    return rate, used


def _motivation_for_match(conn: sqlite3.Connection, m: Any) -> Dict[str, Any]:
    """Tabla de la competicion desde finales en BD + restantes programados.
    Factor +-5% solo en ventana final (<=3 partidos restantes)."""
    out: Dict[str, Any] = {"home_factor": 1.0, "away_factor": 1.0,
                           "home_remaining": None, "away_remaining": None}
    try:
        code = str(m["competition_code"])
        # Solo temporada en curso (desde el 1 de agosto): la BD contiene
        # tambien ene-jun 2026 de la temporada anterior.
        _md = str(m["match_date"])[:10]
        _yr = int(_md[:4]) if len(_md) >= 4 and _md[:4].isdigit() else 2026
        _mo = int(_md[5:7]) if len(_md) >= 7 and _md[5:7].isdigit() else 12
        _season_start = f"{_yr if _mo >= 8 else _yr - 1}-08-01"
        pts: Dict[int, int] = {}
        for r in conn.execute(
                "SELECT home_team_id, away_team_id, home_goals, away_goals FROM matches "
                "WHERE competition_code=? AND status='final' AND home_goals IS NOT NULL "
                "AND substr(match_date,1,10) >= ?", (code, _season_start)).fetchall():
            h, a = int(r["home_team_id"]), int(r["away_team_id"])
            pts.setdefault(h, 0)
            pts.setdefault(a, 0)
            if r["home_goals"] > r["away_goals"]:
                pts[h] += 3
            elif r["away_goals"] > r["home_goals"]:
                pts[a] += 3
            else:
                pts[h] += 1
                pts[a] += 1
        if not pts:
            return out
        ranked = sorted(pts.values(), reverse=True)
        leader = ranked[0]
        europe = ranked[min(3, len(ranked) - 1)]
        relegation = ranked[max(0, len(ranked) - 3)]

        # ESPN solo publica ~1-2 semanas de fixtures: los programados en BD NO
        # miden el resto de temporada. Estimar contra el total esperado por
        # competicion menos los ya jugados (finales) del equipo.
        _TOTAL = {"PL": 38, "PD": 38, "SA": 38, "FL1": 34, "BL1": 34, "CL": 8, "EL": 8, "ECL": 6}

        def _rem(tid: int) -> int:
            played = int(conn.execute(
                "SELECT COUNT(*) FROM matches WHERE competition_code=? AND status='final' "
                "AND substr(match_date,1,10) >= ? AND (home_team_id=? OR away_team_id=?)",
                (code, _season_start, tid, tid)).fetchone()[0])
            return max(0, _TOTAL.get(code, 38) - played)

        hid, aid = int(m["home_team_id"]), int(m["away_team_id"])
        rh, ra = _rem(hid), _rem(aid)
        out["home_remaining"] = rh
        out["away_remaining"] = ra
        out["home_factor"] = motivation_factor(pts.get(hid, 0), rh, leader, europe, relegation)
        out["away_factor"] = motivation_factor(pts.get(aid, 0), ra, leader, europe, relegation)
    except Exception:
        pass
    return out


def _fatigue_info(conn: sqlite3.Connection, team_id: int, before_iso: str) -> Dict[str, Any]:
    """Carga acumulada del equipo desde finales reales previos (todas las
    competiciones; subconjunto UEFA para el regreso europeo)."""
    try:
        rows = conn.execute(
            "SELECT substr(match_date,1,10) AS d, competition_code FROM matches "
            "WHERE status='final' AND (home_team_id=? OR away_team_id=?) "
            "AND substr(match_date,1,10) < ? ORDER BY match_date",
            (team_id, team_id, str(before_iso)[:10])).fetchall()
        dates = [r["d"] for r in rows]
        euro = [r["d"] for r in rows if r["competition_code"] in ("CL", "EL", "ECL")]
    except Exception:
        dates, euro = [], []
    return fatigue_load(dates, before_iso, euro)


def _days_since_last_played(conn: sqlite3.Connection, team_id: int, before_iso: str) -> Optional[int]:
    """Dias desde el ultimo partido final del equipo antes de `before_iso`."""
    try:
        from datetime import date as _date
        row = conn.execute(
            "SELECT match_date FROM matches WHERE (home_team_id=? OR away_team_id=?) "
            "AND status='final' AND substr(match_date,1,10) < ? ORDER BY match_date DESC LIMIT 1",
            (team_id, team_id, str(before_iso)[:10])).fetchone()
        if not row:
            return None
        d0 = _date.fromisoformat(str(row[0])[:10])
        d1 = _date.fromisoformat(str(before_iso)[:10])
        return (d1 - d0).days
    except Exception:
        return None


def match_analysis(conn: sqlite3.Connection, match_id: int) -> Dict[str, Any]:
    """Analiza un partido desde metricas/odds guardados (sin escribir)."""
    m = conn.execute(
        "SELECT m.*, ht.name AS home, at.name AS away, ht.logo_url AS home_logo, at.logo_url AS away_logo FROM matches m "
        "JOIN teams ht ON ht.id=m.home_team_id JOIN teams at ON at.id=m.away_team_id WHERE m.id=?",
        (match_id,)).fetchone()
    if not m:
        raise KeyError(f"match {match_id} no encontrado")
    odds_map: Dict[str, Any] = {}
    ticks = conn.execute(
        "SELECT market,selection,line,odds_decimal FROM market_odds_ticks WHERE match_id=? "
        "ORDER BY ts DESC, id DESC", (match_id,)).fetchall()
    seen = set()
    for t in ticks:
        key = (t["market"], t["selection"])
        if key in seen:
            continue
        seen.add(key)
        slot = odds_map.setdefault(t["market"], {})
        slot[t["selection"]] = float(t["odds_decimal"])
        if t["market"] == "AH" and t["line"] is not None and t["selection"] == "home":
            slot["line_home"] = float(t["line"])
        elif t["market"] == "OU" and t["line"] is not None and t["selection"] == "over":
            slot["line"] = float(t["line"])
    home_m = _metrics_for(conn, m["home"], before_iso=m["match_date"])
    away_m = _metrics_for(conn, m["away"], before_iso=m["match_date"])
    # npxG solo si AMBOS equipos lo traen de la misma fuente (understat);
    # en cualquier otro caso se usa xG/goles de forma homogenea.
    _metric = "npxg" if (home_m.get("source") == "understat" and away_m.get("source") == "understat"
                         and home_m.get("npxg_for_avg") is not None and away_m.get("npxg_for_avg") is not None) else "xg"
    lam = estimate_lambdas(home_m, away_m, metric=_metric)
    _hd = _days_since_last_played(conn, int(m["home_team_id"]), m["match_date"])
    _ad = _days_since_last_played(conn, int(m["away_team_id"]), m["match_date"])
    _mot = _motivation_for_match(conn, m)
    _base_h = clamp(float(lam["lambda_home"]) * float(_mot.get("home_factor") or 1.0), 0.05, 5.0)
    _base_a = clamp(float(lam["lambda_away"]) * float(_mot.get("away_factor") or 1.0), 0.05, 5.0)
    # Metas por liga del sync walk-forward: rho, correlaciones, alpha/kappa
    # (proxy SoT), peso de pooling, calibrador L2 y puerta de fatiga.
    _rho_val = 0.0
    _corr_meta = None
    _alpha_val = 1.0
    _kappa_h = _kappa_a = 0.30
    _pool_w = 0.20
    _calib = None
    _fatigue_gate = False
    try:
        import json as _json2

        def _meta_json(key):
            _r = conn.execute("SELECT value FROM rag_meta WHERE key=?", (key,)).fetchone()
            return _json2.loads(_r[0]) if _r and _r[0] else None

        _code_m = str(m["competition_code"])
        _rm = _meta_json(f"fb_rho_{_code_m}")
        if _rm and _rm.get("activated"):
            _rho_val = float(_rm.get("rho") or 0.0)
        _corr_meta = _meta_json(f"fb_corr_{_code_m}")
        _am = _meta_json(f"fb_alpha_{_code_m}")
        if _am and _am.get("activated"):
            _alpha_val = float(_am.get("alpha") or 1.0)
        _km = _meta_json(f"fb_kappa_{_code_m}")
        if _km:
            _kappa_h = float(_km.get("kappa_home") or 0.30)
            _kappa_a = float(_km.get("kappa_away") or 0.30)
        _pw = _meta_json(f"fb_pool_w_{_code_m}")
        if _pw:
            _pool_w = float(_pw.get("w") or 0.20)
        _l2 = _meta_json(f"fb_l2_{_code_m}")
        if _l2 and _l2.get("activated") and _l2.get("coef"):
            _calib = _l2
        _fg = _meta_json("fb_fatigue_gate")
        if _fg and _fg.get("activated"):
            _fatigue_gate = True
    except Exception:
        pass
    # Carga acumulada (Radar Situacional): si la puerta walk-forward esta
    # activa, sustituye a la congestion simple por descanso; si no, se mantiene.
    _fat_h = _fatigue_info(conn, int(m["home_team_id"]), m["match_date"])
    _fat_a = _fatigue_info(conn, int(m["away_team_id"]), m["match_date"])
    if _fatigue_gate:
        _lam_h, _lam_a, _fat_info = apply_fatigue_load(_base_h, _base_a, _fat_h, _fat_a)
        _cong = {"applied": False, "reason": "reemplazado por fatigue_load (gate walk-forward activo)"}
    else:
        _lam_h, _lam_a, _cong = apply_congestion(_base_h, _base_a, _hd, _ad)
        _fat_info = {"applied": False, "tired_side": None, "home": _fat_h, "away": _fat_a}
    # Fusion proxy SoT (log-espacio) solo si alpha de liga activo y hay muestra.
    _sot_h, _sot_hn = _sot_rate(conn, int(m["home_team_id"]), m["match_date"])
    _sot_a, _sot_an = _sot_rate(conn, int(m["away_team_id"]), m["match_date"])
    if _alpha_val < 1.0 and _sot_h is not None and _sot_a is not None and _sot_hn >= 5 and _sot_an >= 5:
        _lam_h, _lam_a = fuse_lambdas(_lam_h, _lam_a, _kappa_h * _sot_h, _kappa_a * _sot_a, _alpha_val)
    # Lectura de guion tactico (clasifica con lambdas ya ajustadas; el ajuste
    # por perfil solo se aplica si la puerta walk-forward lo activo).
    _script = classify_script(
        _lam_h, _lam_a,
        elo_diff=((home_m.get("elo") or 1500.0) - (away_m.get("elo") or 1500.0)),
        sot_diff=((_sot_h - _sot_a) if (_sot_h is not None and _sot_a is not None) else None),
    )
    _script_gate: Dict[str, Any] = {}
    try:
        import json as _json3
        _rs = conn.execute("SELECT value FROM rag_meta WHERE key='fb_script_global'").fetchone()
        if _rs and _rs[0]:
            _script_gate = _json3.loads(_rs[0]) or {}
    except Exception:
        pass
    _script["applied"] = bool((_script_gate.get("activated") or {}).get(_script["profile"]))
    if _script["applied"]:
        _lam_h, _lam_a = apply_script_adjustment(_lam_h, _lam_a, _script["profile"])
    _elo_h = home_m.get("elo")
    _elo_a = away_m.get("elo")
    _calib_feat = {
        "elo_diff": (((_elo_h or 1500.0) - (_elo_a or 1500.0)) / 400.0),
        "rest_diff": max(-1.0, min(1.0, (((_ad if _ad is not None else 7) - (_hd if _hd is not None else 7)) / 7.0))),
        "sot_diff": ((_sot_h - _sot_a) if (_sot_h is not None and _sot_a is not None) else 0.0),
    }
    analysis = analyze_match(_lam_h, _lam_a, odds_map=odds_map, rho=_rho_val,
                             home_name=m["home"], away_name=m["away"],
                             pool_w=_pool_w, calibrator=_calib, calib_features=_calib_feat)
    snap = conn.execute(
        "SELECT id,status,sealed_at FROM prediction_snapshots WHERE match_id=? "
        "ORDER BY (status='frozen') DESC, id DESC LIMIT 1",
        (match_id,)).fetchone()
    mdict = dict(m)
    _audit = audit_summary(conn)
    _comp_code = str(m["competition_code"])
    _comp_breakers = {k.split("|", 1)[1]: v for k, v in (_audit.get("breakers") or {}).items()
                      if k.split("|", 1)[0] == _comp_code}
    if (_audit.get("breakers") or {}).get("*"):
        _comp_breakers["*"] = _audit["breakers"]["*"]
    _steam_map: Dict[str, float] = {}
    try:
        for _tr in conn.execute(
                "SELECT market, selection, odds_decimal FROM market_odds_ticks WHERE match_id=? "
                "ORDER BY ts ASC, id ASC", (int(m["id"]),)).fetchall():
            _k = f"{_tr['market']}:{_tr['selection']}"
            if _k not in _steam_map and _tr["odds_decimal"]:
                _steam_map[_k] = float(_tr["odds_decimal"])
    except Exception:
        pass
    _ctx = {"sot_diff": ((_sot_h - _sot_a) if (_sot_h is not None and _sot_a is not None) else None),
            "congestion": _cong,
            "fatigue": _fat_info,
            "script_profile": _script["profile"],
            "lam_total": analysis["lambda_home"] + analysis["lambda_away"],
            "lam_diff": analysis["lambda_home"] - analysis["lambda_away"],
            "btts_yes": (analysis.get("markets") or {}).get("btts", {}).get("yes"),
            "motivation": {"home_factor": _mot.get("home_factor"), "away_factor": _mot.get("away_factor")}}
    _picks2 = select_two_picks(
        analysis["rows"], breakers=_comp_breakers or None, corr_matrix=_corr_meta,
        steam_map=_steam_map or None, ctx=_ctx,
    )
    _pick = _picks2[0] if _picks2 else None
    # Blindaje anti-recalcula: si existe pick FROZEN registrado, ese es el
    # pick oficial del partido (inmutable); el recalculado va solo como
    # reevaluacion exploratoria. En finales sin snapshot previo no se
    # presenta el recalculo como pick oficial.
    _frozen_picks = []
    try:
        _frows = conn.execute(
            "SELECT p.id AS pick_id, p.market AS market, p.selection AS selection, p.line AS line, p.prob AS prob, "
            "p.odds AS odds, p.ev_pct AS ev_pct, p.kelly AS kelly, p.stake_units AS stake_units, "
            "s.id AS snap_id, s.markets_json AS markets_json "
            "FROM picks p JOIN prediction_snapshots s ON s.id=p.snapshot_id "
            "WHERE s.id=(SELECT id FROM prediction_snapshots WHERE match_id=? AND status='frozen' "
            "ORDER BY id DESC LIMIT 1) ORDER BY CASE p.market WHEN 'OU' THEN 0 ELSE 1 END, p.id",
            (int(match_id),)).fetchall()
        for _frow in _frows or []:
            _fd = dict(_frow)
            _flabel = None
            try:
                _mj = json.loads(_fd.get("markets_json") or "{}")
                for _r in _mj.get("rows") or []:
                    if _r.get("market") == _fd["market"] and _r.get("selection") == _fd["selection"]:
                        _flabel = _r.get("label")
                        break
            except Exception:
                pass
            _frozen_pick = {
                "market": _fd["market"], "selection": _fd["selection"], "line": _fd["line"],
                "prob": _fd["prob"], "odds": _fd["odds"], "ev_pct": _fd["ev_pct"],
                "kelly": _fd["kelly"], "stake_units": _fd["stake_units"],
                "label": _flabel or f"{_fd['market']} {_fd['selection']}",
                "pool": "goles" if _fd["market"] in ("OU", "BTTS") else "resultado",
                "frozen": True, "snapshot_id": int(_fd["snap_id"]),
            }
            _settle_row = None
            try:
                _settle_row = conn.execute(
                    "SELECT result FROM pick_settlements WHERE pick_id=?", (_fd["pick_id"],)
                ).fetchone()
            except Exception:
                _settle_row = None
            _smap = {"win": ("won", "Ganado"), "loss": ("lost", "Perdido"),
                     "push": ("push", "Push"), "void": ("pending", "Pendiente")}
            _skey = str(_settle_row[0] if _settle_row else "").lower()
            _frozen_pick["settlement_status"], _frozen_pick["result_label"] = _smap.get(_skey, ("pending", "Pendiente"))
            _frozen_picks.append(_frozen_pick)
    except Exception:
        _frozen_picks = []
    _frozen_pick = _frozen_picks[0] if _frozen_picks else None
    _is_final = str(m["status"] or "").lower().startswith("final")
    if _frozen_pick:
        _display_pick = _frozen_pick
        _display_picks = _frozen_picks
        _reanalysis = _pick if (_pick and (_pick.get("market"), _pick.get("selection"))
                                 != (_frozen_pick["market"], _frozen_pick["selection"])) else None
    elif _is_final:
        _display_pick = None
        _display_picks = []
        _reanalysis = _pick
    else:
        _display_pick = _pick
        _display_picks = _picks2
        _reanalysis = None
    for _displayed_pick in _display_picks:
        _displayed_pick.setdefault("settlement_status", "pending")
        _displayed_pick.setdefault("result_label", "Pendiente")
    _comp_group = next((g for g in _audit.get("by_competition", []) if g.get("competition") == _comp_code), None)
    return {
        "match": {"id": m["id"], "competition": m["competition_code"], "date": m["match_date"],
                  "home": m["home"], "away": m["away"], "status": m["status"],
                  "home_goals": mdict.get("home_goals"), "away_goals": mdict.get("away_goals"),
                  "period": mdict.get("period") or "", "clock": mdict.get("clock") or "",
                  "status_detail": mdict.get("status_detail") or "",
                  "home_logo": mdict.get("home_logo") or "", "away_logo": mdict.get("away_logo") or "",
                  "home_team_id": mdict.get("home_team_id"), "away_team_id": mdict.get("away_team_id")},
        "lambdas": {"home": analysis["lambda_home"], "away": analysis["lambda_away"]},
        "congestion": _cong,
        "fatigue": {"home": _fat_h, "away": _fat_a, "applied": _fat_info.get("applied"),
                    "tired_side": _fat_info.get("tired_side"), "gate_active": _fatigue_gate},
        "metrics_source": {"home": home_m.get("source"), "away": away_m.get("source"), "metric": _metric,
                           "home_sample": home_m.get("sample_matches"), "away_sample": away_m.get("sample_matches"),
                           "home_elo": home_m.get("elo"), "away_elo": away_m.get("elo")},
        "markets": analysis["markets"], "rows": analysis["rows"],
        "best_picks": analysis["best_picks"],
        "pick": _display_pick,
        "picks2": _display_picks,
        "pick_frozen": bool(_frozen_pick),
        "frozen_missing": bool(_is_final and not _frozen_pick),
        "frozen_reason": "Sin pick congelado registrado" if (_is_final and not _frozen_pick) else None,
        "reanalysis": _reanalysis,
        "rho": _rho_val,
        "alpha": _alpha_val,
        "motivation": _mot,
        "script": _script,
        "engine": {"name": ENGINE_NAME, "version": ENGINE_VERSION},
        "audit": {"competition": _comp_code, "settled_total": _audit.get("total_settled"),
                  "sufficient": _audit.get("sufficient_any"),
                  "ece": (_comp_group or {}).get("ece"), "avg_clv_pct": (_comp_group or {}).get("avg_clv_pct"),
                  "global_paused": bool((_audit.get("global") or {}).get("paused")),
                  "pick_breaker": (_comp_breakers.get(_display_pick["market"]) if _display_pick else None)},
        "snapshot": dict(snap) if snap else None,
        "matrix": analysis["matrix"],
    }
