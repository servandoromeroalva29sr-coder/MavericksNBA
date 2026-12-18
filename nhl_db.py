# -*- coding: utf-8 -*-
"""Persistencia del dominio NHL, desacoplada de la BD de NBA.

Archivo propio (nhl_analytics.db junto a nba_analytics.db; en producción
READ_ONLY se usa nhl_slim.db si existe), SQLite WAL, tablas nhl_* con
columna sport='NHL' en predicciones. Escritura controlada: la web en
modo READ_ONLY abre mode=ro (o memoria vacía si el archivo no existe,
p. ej. un primer deploy sin slim NHL horneada) y nunca escribe.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def is_readonly_mode() -> bool:
    return os.environ.get("MAVERICKS_READ_ONLY") == "1"


def resolve_db_path() -> Path:
    env_path = os.environ.get("MAVERICKS_NHL_DB")
    if env_path:
        return Path(env_path)
    if is_readonly_mode():
        slim = BASE_DIR / "nhl_slim.db"
        if slim.exists():
            return slim
    return BASE_DIR / "nhl_analytics.db"


SCHEMA = """
CREATE TABLE IF NOT EXISTS nhl_games (
    game_id TEXT PRIMARY KEY,
    sport TEXT NOT NULL DEFAULT 'NHL',
    game_date TEXT NOT NULL,
    start_time TEXT,
    home_abbr TEXT NOT NULL,
    away_abbr TEXT NOT NULL,
    home_team_id TEXT,
    away_team_id TEXT,
    home_name TEXT DEFAULT '',
    away_name TEXT DEFAULT '',
    status TEXT DEFAULT 'Scheduled',
    status_detail TEXT DEFAULT '',
    home_score INTEGER,
    away_score INTEGER,
    period INTEGER,
    clock TEXT,
    venue TEXT DEFAULT '',
    source TEXT DEFAULT 'espn-nhl',
    start_time_utc TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_nhl_games_date ON nhl_games(game_date);
CREATE TABLE IF NOT EXISTS nhl_market_lines (
    game_id TEXT NOT NULL,
    market TEXT NOT NULL,
    selection TEXT NOT NULL,
    line REAL,
    odds REAL,
    source TEXT DEFAULT 'espn-nhl',
    bookmaker TEXT,
    captured_at TEXT,
    PRIMARY KEY (game_id, market, selection, source)
);
CREATE TABLE IF NOT EXISTS nhl_team_stats (
    team_abbr TEXT NOT NULL,
    as_of_date TEXT NOT NULL,
    season TEXT DEFAULT '',
    gp INTEGER,
    wins INTEGER,
    losses INTEGER,
    otl INTEGER,
    goals_for_pg REAL,
    goals_against_pg REAL,
    save_pct REAL,
    shots_for_pg REAL,
    sog_pg REAL,
    shots_against_pg REAL,
    blocked_pg REAL,
    saves_pg REAL,
    shooting_pct REAL,
    pp_goals_pg REAL,
    pim_pg REAL,
    faceoff_pct REAL,
    ot_losses_pg REAL,
    corsi_pct_proxy REAL,
    pdo_proxy REAL,
    xgf_proxy REAL,
    xga_proxy REAL,
    metrics_source TEXT DEFAULT 'proxy',
    source TEXT DEFAULT 'espn-nhl',
    updated_at TEXT,
    PRIMARY KEY (team_abbr, as_of_date)
);
CREATE TABLE IF NOT EXISTS nhl_predictions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id TEXT NOT NULL UNIQUE,
    sport TEXT NOT NULL DEFAULT 'NHL',
    created_at TEXT,
    updated_at TEXT,
    exp_home_goals REAL,
    exp_away_goals REAL,
    exp_total REAL,
    exp_diff REAL,
    prob_home_ml REAL,
    prob_away_ml REAL,
    prob_home_puck REAL,
    prob_away_puck REAL,
    prob_over REAL,
    prob_under REAL,
    spread_line REAL,
    total_line REAL,
    odds_json TEXT,
    features_json TEXT,
    lambda_home REAL,
    lambda_away REAL,
    p_home_reg REAL,
    p_draw_reg REAL,
    p_away_reg REAL,
    p_home_2way REAL,
    p_away_2way REAL,
    total_60 REAL,
    total_full REAL,
    odds_timestamp TEXT,
    ev_basis TEXT,
    metrics_source TEXT,
    model_version TEXT,
    is_frozen INTEGER DEFAULT 0,
    frozen_source TEXT,
    frozen_at TEXT
);
CREATE TABLE IF NOT EXISTS nhl_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id TEXT NOT NULL,
    sport TEXT NOT NULL DEFAULT 'NHL',
    snapshot_date TEXT NOT NULL,
    created_at TEXT,
    market TEXT NOT NULL,
    selection TEXT NOT NULL,
    line REAL,
    odds REAL,
    odds_timestamp TEXT,
    model_prob REAL,
    ev_pct REAL,
    frozen INTEGER DEFAULT 1,
    result TEXT DEFAULT 'pending',
    closing_odds REAL,
    clv_pct REAL,
    UNIQUE (game_id, market, selection, snapshot_date)
);
CREATE INDEX IF NOT EXISTS idx_nhl_snapshots_result ON nhl_snapshots(result);
CREATE TABLE IF NOT EXISTS nhl_standings (
    team_abbr TEXT PRIMARY KEY,
    season INTEGER,
    conference TEXT DEFAULT '',
    division TEXT DEFAULT '',
    gp INTEGER, wins INTEGER, losses INTEGER, otl INTEGER, pts INTEGER,
    gf INTEGER, ga INTEGER, diff INTEGER,
    pp_pct REAL, pk_pct REAL, streak TEXT DEFAULT '',
    conf_rank INTEGER, div_rank INTEGER, playoff INTEGER DEFAULT 0,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS nhl_goalies (
    game_id TEXT NOT NULL,
    team_abbr TEXT NOT NULL,
    player_name TEXT DEFAULT '',
    confirmed INTEGER DEFAULT 0,
    save_pct REAL,
    gsax_proxy REAL,
    goalie_delta REAL,
    updated_at TEXT,
    PRIMARY KEY (game_id, team_abbr)
);
CREATE TABLE IF NOT EXISTS nhl_injuries_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    team_abbr TEXT NOT NULL,
    player_name TEXT NOT NULL,
    status TEXT DEFAULT '',
    position TEXT DEFAULT '',
    is_goalie INTEGER DEFAULT 0,
    updated_at TEXT,
    UNIQUE (team_abbr, player_name)
);
"""


_MIGRATION_COLUMNS: Dict[str, Dict[str, str]] = {
    "nhl_games": {"start_time_utc": "TEXT"},
    "nhl_team_stats": {
        "otl": "INTEGER",
        "sog_pg": "REAL", "shots_against_pg": "REAL", "blocked_pg": "REAL",
        "saves_pg": "REAL", "shooting_pct": "REAL", "pp_goals_pg": "REAL",
        "pim_pg": "REAL", "faceoff_pct": "REAL", "ot_losses_pg": "REAL",
        "corsi_pct_proxy": "REAL", "pdo_proxy": "REAL", "xgf_proxy": "REAL",
        "xga_proxy": "REAL", "metrics_source": "TEXT DEFAULT 'proxy'",
    },
    "nhl_goalies": {"gsax_proxy": "REAL", "goalie_delta": "REAL"},
    "nhl_predictions": {
        "is_frozen": "INTEGER DEFAULT 0", "frozen_source": "TEXT", "frozen_at": "TEXT",
        "lambda_home": "REAL", "lambda_away": "REAL", "p_home_reg": "REAL",
        "p_draw_reg": "REAL", "p_away_reg": "REAL", "p_home_2way": "REAL",
        "p_away_2way": "REAL", "total_60": "REAL", "total_full": "REAL",
        "odds_timestamp": "TEXT", "ev_basis": "TEXT", "metrics_source": "TEXT",
        "model_version": "TEXT",
    },
}


def _ensure_columns(conn: sqlite3.Connection) -> None:
    """Migración aditiva para BDs NHL creadas antes de v1.3 (solo writable)."""
    for table, cols in _MIGRATION_COLUMNS.items():
        try:
            existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        except sqlite3.Error:
            continue
        for col, decl in cols.items():
            if col not in existing:
                try:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
                except sqlite3.Error:
                    pass


def connect(path: Optional[Path] = None, readonly: Optional[bool] = None) -> sqlite3.Connection:
    """Conexión NHL según el modo (mismo patrón que football_db.connect).

    - writable: crea/abre el archivo, WAL y esquema.
    - readonly con archivo existente: mode=ro + query_only.
    - readonly sin archivo: memoria con esquema (consultas vacías,
      la web sintetiza en memoria; nunca se crea archivo escribible).
    """
    if readonly is None:
        readonly = is_readonly_mode()
    path = Path(path) if path else resolve_db_path()
    if readonly:
        if path.exists() and path.stat().st_size > 0:
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            return conn
        conn = sqlite3.connect(":memory:", timeout=30)
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        conn.commit()
        return conn
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    _ensure_columns(conn)
    conn.commit()
    return conn


def _commit(conn: sqlite3.Connection) -> None:
    try:
        conn.commit()
    except sqlite3.Error:
        pass


def upsert_games(conn: sqlite3.Connection, games: List[Dict[str, Any]]) -> int:
    now = _now_iso()
    count = 0
    for g in games:
        if not g.get("game_id"):
            continue
        conn.execute(
            "INSERT INTO nhl_games(game_id, sport, game_date, start_time, home_abbr, away_abbr,"
            " home_team_id, away_team_id, home_name, away_name, status, status_detail,"
            " home_score, away_score, period, clock, venue, source, start_time_utc, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(game_id) DO UPDATE SET game_date=excluded.game_date,"
            " start_time=excluded.start_time, home_abbr=excluded.home_abbr,"
            " away_abbr=excluded.away_abbr, home_team_id=excluded.home_team_id,"
            " away_team_id=excluded.away_team_id, home_name=excluded.home_name,"
            " away_name=excluded.away_name, status=excluded.status,"
            " status_detail=excluded.status_detail, home_score=COALESCE(excluded.home_score, nhl_games.home_score),"
            " away_score=COALESCE(excluded.away_score, nhl_games.away_score),"
            " period=excluded.period, clock=excluded.clock, venue=excluded.venue,"
            " source=excluded.source, start_time_utc=COALESCE(excluded.start_time_utc, nhl_games.start_time_utc),"
            " updated_at=excluded.updated_at",
            (
                str(g["game_id"]), "NHL", str(g.get("game_date") or ""), g.get("start_time"),
                str(g.get("home_abbr") or ""), str(g.get("away_abbr") or ""),
                str(g.get("home_team_id") or "") or None, str(g.get("away_team_id") or "") or None,
                str(g.get("home_name") or ""), str(g.get("away_name") or ""),
                str(g.get("status") or "Scheduled"), str(g.get("status_detail") or ""),
                g.get("home_score"), g.get("away_score"), g.get("period"), g.get("clock"),
                str(g.get("venue") or ""), str(g.get("source") or "espn-nhl"),
                g.get("start_time_utc"), now,
            ),
        )
        count += 1
    _commit(conn)
    return count


def get_games(conn: sqlite3.Connection, game_date: str) -> List[Dict[str, Any]]:
    try:
        rows = conn.execute(
            "SELECT * FROM nhl_games WHERE game_date=? ORDER BY start_time", (game_date,)
        ).fetchall()
    except sqlite3.Error:
        return []
    return [dict(r) for r in rows]


def get_games_range(conn: sqlite3.Connection, start_date: str, end_date: str) -> List[Dict[str, Any]]:
    try:
        rows = conn.execute(
            "SELECT * FROM nhl_games WHERE game_date BETWEEN ? AND ? ORDER BY start_time",
            (start_date, end_date),
        ).fetchall()
    except sqlite3.Error:
        return []
    return [dict(r) for r in rows]


def count_games_last4(conn, team_abbr: str, game_date: str) -> int:
    """Juegos del equipo en las 4 noches previas (para 3-en-4 / fatiga)."""
    try:
        from datetime import date as _date_cls, timedelta as _td

        end = _date_cls.fromisoformat(game_date)
        start = (end - _td(days=4)).isoformat()
        row = conn.execute(
            "SELECT COUNT(*) c FROM nhl_games WHERE game_date>=? AND game_date<?"
            " AND (home_abbr=? OR away_abbr=?)",
            (start, game_date, str(team_abbr or "").upper(), str(team_abbr or "").upper()),
        ).fetchone()
        return int(row["c"]) if row else 0
    except Exception:
        return 0


def save_market_line(conn, game_id, market, selection, line, odds, source="espn-nhl", bookmaker=None) -> None:
    conn.execute(
        "INSERT INTO nhl_market_lines(game_id, market, selection, line, odds, source, bookmaker, captured_at)"
        " VALUES (?,?,?,?,?,?,?,?)"
        " ON CONFLICT(game_id, market, selection, source) DO UPDATE SET line=excluded.line,"
        " odds=excluded.odds, bookmaker=excluded.bookmaker, captured_at=excluded.captured_at",
        (str(game_id), str(market), str(selection), line, odds, str(source or "espn-nhl"), bookmaker, _now_iso()),
    )
    _commit(conn)


def get_market_lines(conn, game_id) -> Dict[str, Dict[str, Any]]:
    try:
        rows = conn.execute(
            "SELECT * FROM nhl_market_lines WHERE game_id=?", (str(game_id),)
        ).fetchall()
    except sqlite3.Error:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        d = dict(r)
        out[f"{d['market']}:{d['selection']}"] = d
    return out


def save_team_stats(conn, rows_list) -> int:
    now = _now_iso()
    count = 0
    for s in rows_list:
        if not s.get("team_abbr"):
            continue
        conn.execute(
            "INSERT INTO nhl_team_stats(team_abbr, as_of_date, season, gp, wins, losses, otl,"
            " goals_for_pg, goals_against_pg, save_pct, shots_for_pg, sog_pg, shots_against_pg,"
            " blocked_pg, saves_pg, shooting_pct, pp_goals_pg, pim_pg, faceoff_pct, ot_losses_pg,"
            " corsi_pct_proxy, pdo_proxy, xgf_proxy, xga_proxy, metrics_source, source, updated_at)"
            f" VALUES ({','.join(['?'] * 27)})"
            " ON CONFLICT(team_abbr, as_of_date) DO UPDATE SET season=excluded.season,"
            " gp=excluded.gp, wins=excluded.wins, losses=excluded.losses, otl=excluded.otl,"
            " goals_for_pg=excluded.goals_for_pg, goals_against_pg=excluded.goals_against_pg,"
            " save_pct=excluded.save_pct, shots_for_pg=excluded.shots_for_pg,"
            " sog_pg=excluded.sog_pg, shots_against_pg=excluded.shots_against_pg,"
            " blocked_pg=excluded.blocked_pg, saves_pg=excluded.saves_pg,"
            " shooting_pct=excluded.shooting_pct, pp_goals_pg=excluded.pp_goals_pg,"
            " pim_pg=excluded.pim_pg, faceoff_pct=excluded.faceoff_pct,"
            " ot_losses_pg=excluded.ot_losses_pg, corsi_pct_proxy=excluded.corsi_pct_proxy,"
            " pdo_proxy=excluded.pdo_proxy, xgf_proxy=excluded.xgf_proxy,"
            " xga_proxy=excluded.xga_proxy, metrics_source=excluded.metrics_source,"
            " source=excluded.source, updated_at=excluded.updated_at",
            (
                str(s["team_abbr"]), str(s.get("as_of_date") or ""), str(s.get("season") or ""),
                s.get("gp"), s.get("wins"), s.get("losses"), s.get("otl"), s.get("goals_for_pg"),
                s.get("goals_against_pg"), s.get("save_pct"), s.get("shots_for_pg"),
                s.get("sog_pg"), s.get("shots_against_pg"), s.get("blocked_pg"), s.get("saves_pg"),
                s.get("shooting_pct"), s.get("pp_goals_pg"), s.get("pim_pg"), s.get("faceoff_pct"),
                s.get("ot_losses_pg"), s.get("corsi_pct_proxy"), s.get("pdo_proxy"),
                s.get("xgf_proxy"), s.get("xga_proxy"),
                str(s.get("metrics_source") or "proxy"),
                str(s.get("source") or "espn-nhl"), now,
            ),
        )
        count += 1
    _commit(conn)
    return count


def get_team_stats(conn, abbr: str, as_of_date: Optional[str] = None) -> Optional[Dict[str, Any]]:
    abbr = str(abbr or "").upper()
    try:
        if as_of_date:
            row = conn.execute(
                "SELECT * FROM nhl_team_stats WHERE team_abbr=? AND as_of_date<=?"
                " ORDER BY as_of_date DESC LIMIT 1", (abbr, as_of_date),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM nhl_team_stats WHERE team_abbr=? ORDER BY as_of_date DESC LIMIT 1",
                (abbr,),
            ).fetchone()
    except sqlite3.Error:
        return None
    return dict(row) if row else None


def save_prediction(conn, pred: Dict[str, Any]) -> None:
    import json as _json

    now = _now_iso()
    conn.execute(
        "INSERT INTO nhl_predictions(game_id, sport, created_at, updated_at, exp_home_goals,"
        " exp_away_goals, exp_total, exp_diff, prob_home_ml, prob_away_ml, prob_home_puck,"
        " prob_away_puck, prob_over, prob_under, spread_line, total_line, odds_json, features_json,"
        " lambda_home, lambda_away, p_home_reg, p_draw_reg, p_away_reg, p_home_2way, p_away_2way,"
        " total_60, total_full, odds_timestamp, ev_basis, metrics_source, model_version,"
        " is_frozen, frozen_source, frozen_at)"
        f" VALUES ({','.join(['?'] * 34)})"
        " ON CONFLICT(game_id) DO UPDATE SET updated_at=excluded.updated_at,"
        " exp_home_goals=excluded.exp_home_goals, exp_away_goals=excluded.exp_away_goals,"
        " exp_total=excluded.exp_total, exp_diff=excluded.exp_diff,"
        " prob_home_ml=excluded.prob_home_ml, prob_away_ml=excluded.prob_away_ml,"
        " prob_home_puck=excluded.prob_home_puck, prob_away_puck=excluded.prob_away_puck,"
        " prob_over=excluded.prob_over, prob_under=excluded.prob_under,"
        " spread_line=excluded.spread_line, total_line=excluded.total_line,"
        " odds_json=excluded.odds_json, features_json=excluded.features_json,"
        " lambda_home=excluded.lambda_home, lambda_away=excluded.lambda_away,"
        " p_home_reg=excluded.p_home_reg, p_draw_reg=excluded.p_draw_reg,"
        " p_away_reg=excluded.p_away_reg, p_home_2way=excluded.p_home_2way,"
        " p_away_2way=excluded.p_away_2way, total_60=excluded.total_60,"
        " total_full=excluded.total_full, odds_timestamp=excluded.odds_timestamp,"
        " ev_basis=excluded.ev_basis, metrics_source=excluded.metrics_source,"
        " model_version=excluded.model_version,"
        " is_frozen=excluded.is_frozen, frozen_source=excluded.frozen_source,"
        " frozen_at=excluded.frozen_at",
        (
            str(pred["game_id"]), "NHL", now, now, pred.get("exp_home_goals"),
            pred.get("exp_away_goals"), pred.get("exp_total"), pred.get("exp_diff"),
            pred.get("prob_home_ml"), pred.get("prob_away_ml"), pred.get("prob_home_puck"),
            pred.get("prob_away_puck"), pred.get("prob_over"), pred.get("prob_under"),
            pred.get("spread_line"), pred.get("total_line"),
            _json.dumps(pred.get("odds") or {}),
            _json.dumps(pred.get("features") or {}),
            pred.get("lambda_home", pred.get("exp_home_goals")),
            pred.get("lambda_away", pred.get("exp_away_goals")),
            pred.get("p_home_reg"), pred.get("p_draw_reg"), pred.get("p_away_reg"),
            pred.get("p_home_2way", pred.get("prob_home_ml")),
            pred.get("p_away_2way", pred.get("prob_away_ml")),
            pred.get("total_60"), pred.get("total_full", pred.get("exp_total")),
            pred.get("odds_timestamp"), pred.get("ev_basis"),
            pred.get("metrics_source"), pred.get("model_version"),
            1 if pred.get("is_frozen") else 0, pred.get("frozen_source"), pred.get("frozen_at"),
        ),
    )
    _commit(conn)


def get_prediction(conn, game_id) -> Optional[Dict[str, Any]]:
    try:
        row = conn.execute("SELECT * FROM nhl_predictions WHERE game_id=?", (str(game_id),)).fetchone()
    except sqlite3.Error:
        return None
    return dict(row) if row else None


def save_goalie(conn, game_id, team_abbr, goalie: Dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO nhl_goalies(game_id, team_abbr, player_name, confirmed, save_pct,"
        " gsax_proxy, goalie_delta, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?)"
        " ON CONFLICT(game_id, team_abbr) DO UPDATE SET player_name=excluded.player_name,"
        " confirmed=excluded.confirmed, save_pct=excluded.save_pct,"
        " gsax_proxy=excluded.gsax_proxy, goalie_delta=excluded.goalie_delta,"
        " updated_at=excluded.updated_at",
        (
            str(game_id), str(team_abbr or "").upper(), str(goalie.get("name") or ""),
            1 if goalie.get("confirmed") else 0, goalie.get("save_pct"),
            goalie.get("gsax_proxy"), goalie.get("goalie_delta"), _now_iso(),
        ),
    )
    _commit(conn)


def get_goalies(conn, game_id) -> Dict[str, Dict[str, Any]]:
    try:
        rows = conn.execute("SELECT * FROM nhl_goalies WHERE game_id=?", (str(game_id),)).fetchall()
    except sqlite3.Error:
        return {}
    return {str(r["team_abbr"]): dict(r) for r in rows}


def get_last_goalie(conn, team_abbr: str) -> Optional[Dict[str, Any]]:
    """Último portero conocido de un equipo (fallback si ESPN no lo confirma)."""
    try:
        row = conn.execute(
            "SELECT * FROM nhl_goalies WHERE team_abbr=? ORDER BY updated_at DESC, game_id DESC LIMIT 1",
            (str(team_abbr or "").upper(),),
        ).fetchone()
    except sqlite3.Error:
        return None
    return dict(row) if row else None


def save_injuries(conn, records) -> int:
    now = _now_iso()
    count = 0
    for rec in records:
        conn.execute(
            "INSERT INTO nhl_injuries_log(team_abbr, player_name, status, position, is_goalie, updated_at)"
            " VALUES (?,?,?,?,?,?)"
            " ON CONFLICT(team_abbr, player_name) DO UPDATE SET status=excluded.status,"
            " position=excluded.position, is_goalie=excluded.is_goalie, updated_at=excluded.updated_at",
            (
                str(rec.get("team_abbr") or "").upper(), str(rec.get("player_name") or ""),
                str(rec.get("status") or ""), str(rec.get("position") or ""),
                1 if rec.get("is_goalie") else 0, now,
            ),
        )
        count += 1
    _commit(conn)
    return count


def get_injuries_for_teams(conn, *abbrs: str) -> List[Dict[str, Any]]:
    wanted = [str(a or "").upper() for a in abbrs if a]
    if not wanted:
        return []
    placeholders = ",".join("?" for _ in wanted)
    try:
        rows = conn.execute(
            f"SELECT * FROM nhl_injuries_log WHERE team_abbr IN ({placeholders}) ORDER BY team_abbr, player_name",
            wanted,
        ).fetchall()
    except sqlite3.Error:
        return []
    return [dict(r) for r in rows]


def last_game_date_before(conn, team_abbr: str, game_date: str) -> Optional[str]:
    """Fecha del partido anterior del equipo (para descanso/back-to-back)."""
    try:
        row = conn.execute(
            "SELECT MAX(game_date) d FROM nhl_games WHERE game_date<? AND (home_abbr=? OR away_abbr=?)",
            (game_date, str(team_abbr or "").upper(), str(team_abbr or "").upper()),
        ).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    return row["d"] if row["d"] else None


# ============================================================================
# Snapshots, liquidación y backtesting (Rendimiento/Aprendizaje NHL)
# ============================================================================

def save_snapshots(conn, game: Dict[str, Any], analysis: Dict[str, Any], frozen: bool = True) -> int:
    """Guarda un snapshot por mercado del análisis (prob/cuota/EV/frozen).

    Un snapshot por (juego, mercado, selección, fecha local): re-correr
    el runner el mismo día actualiza prob/cuota sin duplicar."""
    from tzutil import local_today as _tz_today

    snapshot_date = str(game.get("game_date_local") or game.get("game_date") or _tz_today().isoformat())
    now = _now_iso()
    count = 0
    for row in (analysis.get("markets") or []):
        conn.execute(
            "INSERT INTO nhl_snapshots(game_id, sport, snapshot_date, created_at, market,"
            " selection, line, odds, odds_timestamp, model_prob, ev_pct, frozen, result)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(game_id, market, selection, snapshot_date) DO UPDATE SET"
            " line=excluded.line, odds=excluded.odds, odds_timestamp=excluded.odds_timestamp,"
            " model_prob=excluded.model_prob, ev_pct=excluded.ev_pct, frozen=excluded.frozen",
            (
                str(game["game_id"]), "NHL", snapshot_date, now,
                str(row.get("market") or ""), str(row.get("selection") or ""),
                row.get("line"), row.get("odds"), row.get("odds_timestamp") or analysis.get("odds_timestamp"),
                row.get("prob"), row.get("ev_pct"), 1 if frozen else 0, "pending",
            ),
        )
        count += 1
    _commit(conn)
    return count


def settle_finished(conn) -> int:
    """Liquida snapshots pendientes de juegos Finales y fija CLV aprox.

    CLV: cuota actual en nhl_market_lines (cierre aprox.) vs cuota del
    snapshot. El mercado puck_line se mapea a spread en líneas ESPN."""
    from nhl_engine import settle_nhl_pick

    try:
        rows = conn.execute(
            "SELECT s.id, s.game_id, s.market, s.selection, s.line, s.odds,"
            " g.home_score, g.away_score FROM nhl_snapshots s"
            " JOIN nhl_games g ON g.game_id = s.game_id"
            " WHERE s.result = 'pending' AND g.status = 'Final'"
            " AND g.home_score IS NOT NULL AND g.away_score IS NOT NULL"
        ).fetchall()
    except sqlite3.Error:
        return 0
    settled = 0
    for r in rows:
        d = dict(r)
        result = settle_nhl_pick(
            {"market": d["market"], "selection": d["selection"], "line": d["line"]},
            int(d["home_score"]), int(d["away_score"]),
        )
        line_market = "spread" if d["market"] == "puck_line" else d["market"]
        closing = None
        try:
            crow = conn.execute(
                "SELECT odds FROM nhl_market_lines WHERE game_id=? AND market=? AND selection=? LIMIT 1",
                (d["game_id"], line_market, d["selection"]),
            ).fetchone()
            closing = crow["odds"] if crow else None
        except sqlite3.Error:
            closing = None
        clv = None
        if closing and d.get("odds"):
            try:
                clv = round((float(closing) / float(d["odds"]) - 1.0) * 100.0, 2)
            except (TypeError, ValueError, ZeroDivisionError):
                clv = None
        conn.execute(
            "UPDATE nhl_snapshots SET result=?, closing_odds=?, clv_pct=? WHERE id=?",
            (result, closing, clv, d["id"]),
        )
        settled += 1
    _commit(conn)
    return settled


def backtest_metrics(conn) -> Dict[str, Any]:
    """Brier, log-loss, ROI plano, CLV y calibración desde snapshots."""
    import math as _math

    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM nhl_snapshots WHERE result IN ('hit', 'miss', 'push')"
        ).fetchall()]
    except sqlite3.Error:
        rows = []
    settled = [r for r in rows if r.get("result") in ("hit", "miss", "push")]
    if not settled:
        return {
            "n_settled": 0, "n_bets": 0, "hit_rate": None, "brier": None,
            "log_loss": None, "roi_per_unit": None, "avg_clv_pct": None,
            "by_market": {}, "by_state": {}, "calibration": [],
            "message": "Sin snapshots liquidados para NHL",
        }
    bets = [r for r in settled if r["result"] in ("hit", "miss")]
    hits = sum(1 for r in bets if r["result"] == "hit")
    brier_vals = []
    log_vals = []
    for r in bets:
        p = r.get("model_prob")
        if p is None:
            continue
        y = 1.0 if r["result"] == "hit" else 0.0
        p_clipped = min(max(float(p), 1e-6), 1.0 - 1e-6)
        brier_vals.append((p_clipped - y) ** 2)
        log_vals.append(-(y * _math.log(p_clipped) + (1.0 - y) * _math.log(1.0 - p_clipped)))
    pnl = 0.0
    roi_n = 0
    for r in settled:
        if r.get("odds") is None:
            continue
        roi_n += 1
        if r["result"] == "hit":
            pnl += float(r["odds"]) - 1.0
        elif r["result"] == "miss":
            pnl -= 1.0
    clv_vals = [float(r["clv_pct"]) for r in settled if r.get("clv_pct") is not None]
    by_market: Dict[str, Dict[str, Any]] = {}
    for market in sorted({str(r.get("market") or "") for r in settled}):
        mrows = [r for r in settled if str(r.get("market") or "") == market]
        mbets = [r for r in mrows if r["result"] in ("hit", "miss")]
        mhits = sum(1 for r in mbets if r["result"] == "hit")
        mpnl = 0.0
        mn = 0
        for r in mrows:
            if r.get("odds") is None:
                continue
            mn += 1
            if r["result"] == "hit":
                mpnl += float(r["odds"]) - 1.0
            elif r["result"] == "miss":
                mpnl -= 1.0
        by_market[market] = {
            "n": len(mrows), "hits": mhits,
            "hit_rate": (mhits / len(mbets)) if mbets else None,
            "roi_per_unit": (mpnl / mn) if mn else None,
        }
    calibration = []
    for b in range(10):
        lo, hi = b / 10.0, (b + 1) / 10.0
        brows = [r for r in bets if r.get("model_prob") is not None and lo <= float(r["model_prob"]) < hi]
        if not brows:
            continue
        calibration.append({
            "bucket": f"{lo:.1f}-{hi:.1f}", "n": len(brows),
            "avg_prob": sum(float(r["model_prob"]) for r in brows) / len(brows),
            "hit_rate": sum(1 for r in brows if r["result"] == "hit") / len(brows),
        })
    def _slice(rows_slice):
        sb = [r for r in rows_slice if r["result"] in ("hit", "miss")]
        sh = sum(1 for r in sb if r["result"] == "hit")
        spnl = 0.0
        sn = 0
        for r in rows_slice:
            if r.get("odds") is None:
                continue
            sn += 1
            if r["result"] == "hit":
                spnl += float(r["odds"]) - 1.0
            elif r["result"] == "miss":
                spnl -= 1.0
        return {
            "n": len(rows_slice),
            "hit_rate": (sh / len(sb)) if sb else None,
            "roi_per_unit": (spnl / sn) if sn else None,
        }

    by_state = {
        "frozen": _slice([r for r in settled if r.get("frozen")]),
        "synthesized": _slice([r for r in settled if not r.get("frozen")]),
    }
    return {
        "n_settled": len(settled), "n_bets": len(bets), "hits": hits,
        "pushes": sum(1 for r in settled if r["result"] == "push"),
        "hit_rate": (hits / len(bets)) if bets else None,
        "brier": (sum(brier_vals) / len(brier_vals)) if brier_vals else None,
        "log_loss": (sum(log_vals) / len(log_vals)) if log_vals else None,
        "roi_per_unit": (pnl / roi_n) if roi_n else None,
        "avg_clv_pct": (sum(clv_vals) / len(clv_vals)) if clv_vals else None,
        "by_market": by_market,
        "by_state": by_state,
        "calibration": calibration,
        "message": "",
    }


def save_standings(conn, rows, season=None) -> int:
    now = _now_iso()
    count = 0
    if season is not None:
        # Reemplazo por temporada: evita filas huérfanas de siglas viejas (UTAH→UTA).
        try:
            conn.execute("DELETE FROM nhl_standings WHERE season=?", (season,))
        except sqlite3.Error:
            pass
    for r in rows or []:
        abbr = str(r.get("team_abbr") or "").upper()
        if not abbr:
            continue
        diff = None
        if r.get("gf") is not None and r.get("ga") is not None:
            diff = int(r["gf"]) - int(r["ga"])
        conn.execute(
            "INSERT INTO nhl_standings(team_abbr, season, conference, division, gp, wins,"
            " losses, otl, pts, gf, ga, diff, pp_pct, pk_pct, streak, conf_rank, div_rank,"
            " playoff, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(team_abbr) DO UPDATE SET season=excluded.season,"
            " conference=excluded.conference, division=excluded.division, gp=excluded.gp,"
            " wins=excluded.wins, losses=excluded.losses, otl=excluded.otl, pts=excluded.pts,"
            " gf=excluded.gf, ga=excluded.ga, diff=excluded.diff, pp_pct=excluded.pp_pct,"
            " pk_pct=excluded.pk_pct, streak=excluded.streak, conf_rank=excluded.conf_rank,"
            " div_rank=excluded.div_rank, playoff=excluded.playoff, updated_at=excluded.updated_at",
            (
                abbr, season, str(r.get("conference") or ""), str(r.get("division") or ""),
                r.get("gp"), r.get("wins"), r.get("losses"), r.get("otl"), r.get("pts"),
                r.get("gf"), r.get("ga"), diff, r.get("pp_pct"), r.get("pk_pct"),
                str(r.get("streak") or ""), r.get("conf_rank"), r.get("div_rank"),
                1 if r.get("playoff") else 0, now,
            ),
        )
        count += 1
    _commit(conn)
    return count


def get_standings(conn) -> List[Dict[str, Any]]:
    try:
        rows = conn.execute(
            "SELECT * FROM nhl_standings ORDER BY conference, division,"
            " COALESCE(conf_rank, 99), pts DESC"
        ).fetchall()
    except sqlite3.Error:
        return []
    return [dict(r) for r in rows]


def recent_snapshots(conn, limit: int = 10) -> List[Dict[str, Any]]:
    try:
        rows = conn.execute(
            "SELECT s.*, g.home_abbr, g.away_abbr, g.home_score, g.away_score"
            " FROM nhl_snapshots s LEFT JOIN nhl_games g ON g.game_id = s.game_id"
            " WHERE s.result IN ('hit', 'miss', 'push')"
            " ORDER BY COALESCE(s.created_at, ''), s.id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    except sqlite3.Error:
        return []
    return [dict(r) for r in rows]


def _instant_of(value):
    from tzutil import parse_instant_utc

    return parse_instant_utc(value)


def recovered_picks_for_game(conn, game_id) -> Optional[List[Dict[str, Any]]]:
    """Picks pre-partido desde el snapshot más antiguo previo al inicio.

    Fuentes en orden dentro de la BD dada: filas de nhl_snapshots con
    created_at < start_time del juego (si ninguna, el snapshot más
    antiguo disponible). Devuelve hasta 2 picks (total + lado) con los
    valores exactos del snapshot, o None si no hay snapshot previo.
    """
    try:
        game_row = conn.execute(
            "SELECT start_time_utc, start_time, home_abbr, away_abbr FROM nhl_games WHERE game_id=?", (str(game_id),)
        ).fetchone()
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM nhl_snapshots WHERE game_id=? ORDER BY created_at ASC, id ASC",
            (str(game_id),),
        ).fetchall()]
    except sqlite3.Error:
        return None
    if not rows:
        return None
    start_instant = None
    if game_row:
        start_instant = _instant_of(game_row["start_time_utc"] or game_row["start_time"])
    pre_rows = rows
    if start_instant is not None:
        pre = []
        for r in rows:
            created = _instant_of(r.get("created_at"))
            if created is not None and created < start_instant:
                pre.append(r)
        if pre:
            pre_rows = pre
    earliest_date = pre_rows[0].get("snapshot_date")
    batch = [r for r in pre_rows if r.get("snapshot_date") == earliest_date] or pre_rows[:1]
    frozen_at = batch[0].get("created_at")

    _abbr_by_sel = {
        "home": str(game_row["home_abbr"] or "") if game_row else "",
        "away": str(game_row["away_abbr"] or "") if game_row else "",
    }

    def _pick(row):
        _team = _abbr_by_sel.get(str(row.get("selection") or ""), "")
        if str(row.get("market") or "") == "total":
            _label = f"{str(row.get('selection') or '').capitalize()} {row.get('line'):g}" if row.get("line") is not None else str(row.get("selection") or "").capitalize()
        elif str(row.get("market") or "") == "puck_line" and row.get("line") is not None:
            _label = f"{_team} Puck Line {float(row['line']):+.1f}"
        elif _team:
            _label = _team
        else:
            _label = str(row.get("selection") or "")
        return {
            "market": row.get("market"), "selection": row.get("selection"),
            "label": _label,
            "line": row.get("line"), "prob": row.get("model_prob"),
            "odds": row.get("odds"), "ev_pct": row.get("ev_pct"),
            "odds_missing": row.get("odds") is None, "frozen": True,
            "frozen_source": "recovered_snapshot", "frozen_at": frozen_at,
            "reason": "Pick pre-partido congelado (snapshot al inicio).",
        }

    def _best(cands):
        if not cands:
            return None
        with_ev = [c for c in cands if c.get("ev_pct") is not None]
        pool = with_ev or cands
        return max(pool, key=lambda c: (float(c.get("ev_pct") or 0) if c.get("ev_pct") is not None else -1e9,
                                         float(c.get("model_prob") or 0)))

    picks = []
    total_pick = _best([r for r in batch if r.get("market") == "total"])
    if total_pick:
        picks.append(_pick(total_pick))
    side_pick = _best([r for r in batch if r.get("market") in ("ml", "puck_line")])
    if side_pick:
        picks.append(_pick(side_pick))
    return picks or None


def _apply_frozen_picks(conn, game_id, picks, source, frozen_at) -> None:
    """Marca la predicción del juego como congelada con esos picks exactos."""
    import json as _json

    existing = get_prediction(conn, game_id)
    features: Dict[str, Any] = {}
    if existing:
        try:
            features = _json.loads(existing.get("features_json") or "{}") or {}
        except Exception:
            features = {}
    features["two_picks"] = picks
    if existing:
        conn.execute(
            "UPDATE nhl_predictions SET features_json=?, is_frozen=1, frozen_source=?,"
            " frozen_at=?, updated_at=? WHERE game_id=?",
            (_json.dumps(features), source, frozen_at, _now_iso(), str(game_id)),
        )
    else:
        conn.execute(
            "INSERT INTO nhl_predictions(game_id, sport, created_at, updated_at, features_json,"
            " is_frozen, frozen_source, frozen_at) VALUES (?,?,?,?,?,?,?,?)",
            (str(game_id), "NHL", frozen_at or _now_iso(), _now_iso(), _json.dumps(features), 1, source, frozen_at),
        )
    _commit(conn)


def _in_or_post_games(conn) -> List[Dict[str, Any]]:
    try:
        rows = conn.execute(
            "SELECT * FROM nhl_games WHERE lower(status) != 'scheduled'"
        ).fetchall()
    except sqlite3.Error:
        return []
    return [dict(r) for r in rows]


def recover_frozen_from_snapshots(conn) -> Dict[str, int]:
    """Recupera picks congelados desde nhl_snapshots pre-partido.

    Devuelve conteos: recuperados de snapshot y juegos sin fuente."""
    recovered = 0
    missing = 0
    for game in _in_or_post_games(conn):
        gid = str(game["game_id"])
        existing = get_prediction(conn, gid)
        if existing and existing.get("is_frozen"):
            continue
        picks = recovered_picks_for_game(conn, gid)
        if picks:
            _apply_frozen_picks(conn, gid, picks, "recovered_snapshot", picks[0].get("frozen_at"))
            recovered += 1
        else:
            missing += 1
    return {"recovered_snapshot": recovered, "missing": missing}


def recover_frozen_from_previous_slim(conn, prev_path) -> Dict[str, int]:
    """Restaura picks congelados desde una slim previa (historial Git).

    Lee nhl_predictions.features.two_picks (o snapshots) de la BD previa
    para juegos que ya están en vivo/finales y aún no están congelados.
    """
    recovered = 0
    try:
        prev = sqlite3.connect(f"file:{prev_path}?mode=ro", uri=True)
        prev.row_factory = sqlite3.Row
    except Exception:
        return {"recovered_git": 0}
    try:
        current_ids = {g["game_id"] for g in _in_or_post_games(conn)}
        prev_games = {}
        try:
            for r in prev.execute("SELECT game_id, start_time_utc, start_time, status FROM nhl_games").fetchall():
                prev_games[str(r["game_id"])] = dict(r)
        except sqlite3.Error:
            prev_games = {}
        for gid in sorted(current_ids):
            existing = get_prediction(conn, gid)
            if existing and existing.get("is_frozen"):
                continue
            picks = None
            try:
                prow = prev.execute(
                    "SELECT features_json, updated_at FROM nhl_predictions WHERE game_id=?", (gid,)
                ).fetchone()
            except sqlite3.Error:
                prow = None
            if prow:
                import json as _json

                try:
                    feats = _json.loads(prow["features_json"] or "{}") or {}
                except Exception:
                    feats = {}
                cand = feats.get("two_picks") or []
                if cand:
                    # Check if picks have real market data (odds/EV)
                    has_real_data = any(
                        isinstance(p, dict) and p.get("odds") is not None and p.get("ev_pct") is not None
                        for p in cand
                    )
                    is_frozen = has_real_data
                    source = "recovered_git" if has_real_data else "live_reanalyze"
                    picks = [
                        {**p, "frozen": is_frozen, "frozen_source": source,
                         "frozen_at": prow["updated_at"], "informational": not has_real_data}
                        for p in cand if isinstance(p, dict)
                    ][:2]
                    frozen_at = prow["updated_at"]
            if not picks:
                picks = recovered_picks_for_game(prev, gid)
                if picks:
                    # Keep recovered_snapshot source for real pre-game snapshots
                    frozen_at = picks[0].get("frozen_at")
            if picks:
                _apply_frozen_picks(conn, gid, picks, picks[0].get("frozen_source", "recovered_git"), frozen_at)
                recovered += 1
    finally:
        prev.close()
    return {"recovered_git": recovered}


def export_slim(source_conn, dest_path) -> Path:
    """Exporta nhl_slim.db liviana (backup + poda + VACUUM) para Render.

    Conserva juegos de los últimos 45 días, sus líneas/predicciones/
    snapshots, últimas 3 stats por equipo, porteros recientes y bajas
    vigentes. La copia queda en WAL sin efecto al ser archivo nuevo."""
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        try:
            Path(str(dest) + suffix).unlink()
        except OSError:
            pass
    dest_conn = sqlite3.connect(str(dest), timeout=30)
    dest_conn.row_factory = sqlite3.Row
    try:
        source_conn.backup(dest_conn)
        cutoff_row = dest_conn.execute("SELECT date('now', '-45 days') AS d").fetchone()
        cutoff = cutoff_row["d"] if cutoff_row else "0000-01-01"
        dest_conn.execute(
            "DELETE FROM nhl_snapshots WHERE game_id IN"
            " (SELECT game_id FROM nhl_games WHERE game_date < ?)", (cutoff,))
        dest_conn.execute(
            "DELETE FROM nhl_predictions WHERE game_id IN"
            " (SELECT game_id FROM nhl_games WHERE game_date < ?)", (cutoff,))
        dest_conn.execute(
            "DELETE FROM nhl_market_lines WHERE game_id IN"
            " (SELECT game_id FROM nhl_games WHERE game_date < ?)", (cutoff,))
        dest_conn.execute(
            "DELETE FROM nhl_goalies WHERE game_id IN"
            " (SELECT game_id FROM nhl_games WHERE game_date < ?)", (cutoff,))
        dest_conn.execute("DELETE FROM nhl_games WHERE game_date < ?", (cutoff,))
        dest_conn.execute(
            "DELETE FROM nhl_team_stats WHERE rowid NOT IN ("
            " SELECT rowid FROM (SELECT rowid, ROW_NUMBER() OVER"
            " (PARTITION BY team_abbr ORDER BY as_of_date DESC) AS rn"
            " FROM nhl_team_stats) WHERE rn <= 3)")
        try:
            dest_conn.execute(
                "DELETE FROM nhl_standings WHERE season != (SELECT MAX(season) FROM nhl_standings)")
        except sqlite3.Error:
            pass
        dest_conn.commit()
        dest_conn.isolation_level = None
        dest_conn.execute("VACUUM")
    finally:
        dest_conn.close()
    return dest
