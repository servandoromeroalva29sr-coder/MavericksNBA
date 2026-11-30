# -*- coding: utf-8 -*-
"""
database.py
===========
Persistencia SQLite (nba_analytics.db) con acceso thread-safe.

Tablas:
  teams, team_stats, games, injuries_log, predictions, market_lines,
  model_weights, training_samples, parlays, settings_meta

Todas las escrituras se serializan con un RLock y se confirman de inmediato,
lo que permite compartir la conexion entre el hilo de la interfaz y los
trabajadores de red sin bloquear la UI.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading

LOG = logging.getLogger("mavericks.db")
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from config import DB_PATH, DEFAULT_WEIGHTS, LEAGUE_DEFAULTS, normalize_abbr, now_iso

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS teams (
    team_id      INTEGER PRIMARY KEY,
    abbreviation TEXT UNIQUE NOT NULL,
    full_name    TEXT,
    city         TEXT,
    nickname     TEXT,
    espn_id      TEXT,
    conference   TEXT,
    division     TEXT,
    updated_at   TEXT
);

CREATE TABLE IF NOT EXISTS team_stats (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    team_abbr        TEXT NOT NULL,
    as_of_date       TEXT NOT NULL,
    season           TEXT NOT NULL,
    gp               INTEGER DEFAULT 0,
    wins             INTEGER DEFAULT 0,
    losses           INTEGER DEFAULT 0,
    pts_pg           REAL,
    opp_pts_pg       REAL,
    pace             REAL,
    ortg             REAL,
    drtg             REAL,
    net_rtg          REAL,
    efg_pct          REAL,
    tov_pct          REAL,
    orb_pct          REAL,
    ft_rate          REAL,
    opp_efg_pct      REAL,
    opp_tov_pct      REAL,
    opp_orb_pct      REAL,
    opp_ft_rate      REAL,
    home_gp          INTEGER DEFAULT 0,
    home_wins        INTEGER DEFAULT 0,
    home_pts_pg      REAL,
    home_opp_pts_pg  REAL,
    home_pace        REAL,
    home_ortg        REAL,
    home_drtg        REAL,
    away_gp          INTEGER DEFAULT 0,
    away_wins        INTEGER DEFAULT 0,
    away_pts_pg      REAL,
    away_opp_pts_pg  REAL,
    away_pace        REAL,
    away_ortg        REAL,
    away_drtg        REAL,
    l5_wins          INTEGER DEFAULT 0,
    l5_losses        INTEGER DEFAULT 0,
    l5_pts_pg        REAL,
    l5_opp_pts_pg    REAL,
    l5_margin        REAL,
    l5_ortg          REAL,
    l5_drtg          REAL,
    l5_pace          REAL,
    l10_wins         INTEGER DEFAULT 0,
    l10_losses       INTEGER DEFAULT 0,
    l10_pts_pg       REAL,
    l10_opp_pts_pg   REAL,
    l10_margin       REAL,
    l10_ortg         REAL,
    l10_drtg         REAL,
    l10_pace         REAL,
    last_game_date   TEXT,
    rest_days        INTEGER,
    b2b              INTEGER DEFAULT 0,
    source           TEXT,
    ff_opp_estimated INTEGER DEFAULT 0,
    updated_at       TEXT,
    UNIQUE(team_abbr, as_of_date)
);
CREATE INDEX IF NOT EXISTS idx_team_stats_abbr ON team_stats(team_abbr, as_of_date DESC);

CREATE TABLE IF NOT EXISTS games (
    game_id      TEXT PRIMARY KEY,
    game_date    TEXT NOT NULL,
    start_time   TEXT,
    season       TEXT,
    season_type  TEXT,
    home_abbr    TEXT NOT NULL,
    away_abbr    TEXT NOT NULL,
    home_team_id INTEGER,
    away_team_id INTEGER,
    status       TEXT,
    home_score   INTEGER,
    away_score   INTEGER,
    period       INTEGER,
    clock        TEXT,
    finalized_at TEXT,
    locked_at    TEXT,
    status_detail TEXT,
    live_summary TEXT,
    live_plays_json TEXT,
    period_scores_json TEXT,
    source_game_id TEXT,
    boxscore_json TEXT,
    lineups_json TEXT,
    venue        TEXT,
    source       TEXT,
    home_rest    INTEGER,
    away_rest    INTEGER,
    home_b2b     INTEGER DEFAULT 0,
    away_b2b     INTEGER DEFAULT 0,
    updated_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_games_date ON games(game_date);
CREATE INDEX IF NOT EXISTS idx_games_status ON games(status);

CREATE TABLE IF NOT EXISTS injuries_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id      TEXT,
    team_abbr    TEXT,
    player_name  TEXT,
    status       TEXT,
    prev_status  TEXT,
    reason       TEXT,
    is_change    INTEGER DEFAULT 0,
    is_key_player INTEGER DEFAULT 0,
    impact_pts   REAL DEFAULT 0,
    off_impact_pts REAL DEFAULT 0,
    def_impact_pts REAL DEFAULT 0,
    player_context_json TEXT,
    manual       INTEGER DEFAULT 0,
    source       TEXT,
    snapshot_date TEXT,
    snapshot_ts  TEXT,
    report_time_utc TEXT
);
CREATE INDEX IF NOT EXISTS idx_inj_game ON injuries_log(game_id, player_name, snapshot_ts DESC);
CREATE INDEX IF NOT EXISTS idx_inj_date ON injuries_log(snapshot_date);

CREATE TABLE IF NOT EXISTS predictions (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id            TEXT UNIQUE NOT NULL,
    created_at         TEXT,
    updated_at         TEXT,
    model_version      INTEGER,
    features_json      TEXT,
    home_poss          REAL,
    away_poss          REAL,
    home_pts           REAL,
    away_pts           REAL,
    exp_margin         REAL,
    exp_total          REAL,
    prob_home_ml       REAL,
    prob_away_ml       REAL,
    prob_home_spread   REAL,
    prob_away_spread   REAL,
    prob_over          REAL,
    prob_under         REAL,
    prob_home_tt_over  REAL,
    prob_home_tt_under REAL,
    prob_away_tt_over  REAL,
    prob_away_tt_under REAL,
    spread_line        REAL,
    total_line         REAL,
    home_tt_line       REAL,
    away_tt_line       REAL,
    odds_json          TEXT,
    ev_json            TEXT,
    settled            INTEGER DEFAULT 0,
    actual_home_score  INTEGER,
    actual_away_score  INTEGER,
    actual_margin      REAL,
    actual_total       REAL,
    res_ml             INTEGER,
    res_spread         INTEGER,
    res_total          INTEGER,
    res_home_tt        INTEGER,
    res_away_tt        INTEGER,
    brier_ml           REAL,
    err_margin         REAL,
    err_total          REAL,
    settled_at         TEXT,
    notes              TEXT,
    closing_spread     REAL,
    closing_total      REAL,
    closing_ml_home    REAL,
    closing_ml_away    REAL,
    clv_spread         REAL,
    clv_total          REAL,
    clv_ml             REAL,
    log_loss           REAL
);
CREATE INDEX IF NOT EXISTS idx_pred_settled ON predictions(settled);

CREATE TABLE IF NOT EXISTS market_lines (
    game_id    TEXT NOT NULL,
    market     TEXT NOT NULL,
    selection  TEXT NOT NULL,
    line       REAL,
    odds       REAL,
    odds_input TEXT,
    source     TEXT DEFAULT 'manual',
    bookmaker   TEXT,
    is_manual  INTEGER DEFAULT 1,
    frozen     INTEGER DEFAULT 0,
    frozen_at  TEXT,
    updated_at TEXT,
    captured_at_utc TEXT,
    PRIMARY KEY(game_id, market, selection)
);

CREATE TABLE IF NOT EXISTS market_lines_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id     TEXT NOT NULL,
    market      TEXT NOT NULL,
    selection   TEXT NOT NULL,
    line        REAL,
    odds        REAL,
    odds_input  TEXT,
    source      TEXT,
    bookmaker   TEXT,
    is_manual   INTEGER DEFAULT 0,
    snapshot_ts TEXT NOT NULL,
    snapshot_date TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ml_history_game ON market_lines_history(game_id, snapshot_ts);
CREATE INDEX IF NOT EXISTS idx_ml_history_date ON market_lines_history(snapshot_date);

CREATE TABLE IF NOT EXISTS model_weights (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    version       INTEGER NOT NULL,
    created_at    TEXT,
    season_weight REAL,
    l10_weight    REAL,
    home_court    REAL,
    b2b_penalty   REAL,
    rest_bonus    REAL,
    injury_factor REAL,
    pace_blend    REAL,
    rating_shrink REAL,
    margin_sd     REAL,
    total_sd      REAL,
    team_total_sd REAL,
    ff_weight     REAL,
    mae_margin    REAL,
    mae_total     REAL,
    brier_ml      REAL,
    acc_ml        REAL,
    acc_spread    REAL,
    acc_total     REAL,
    acc_tt        REAL,
    n_games       INTEGER,
    is_active     INTEGER DEFAULT 0,
    notes         TEXT
);

CREATE TABLE IF NOT EXISTS training_samples (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id       TEXT UNIQUE,
    game_date     TEXT,
    features_json TEXT,
    actual_margin REAL,
    actual_total  REAL,
    actual_home_score INTEGER,
    actual_away_score INTEGER,
    source        TEXT,
    created_at    TEXT
);

CREATE TABLE IF NOT EXISTS parlays (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at  TEXT,
    legs_json   TEXT,
    odds        REAL,
    prob        REAL,
    ev          REAL,
    stake       REAL,
    status      TEXT DEFAULT 'open',
    payout      REAL,
    notes       TEXT
);

CREATE TABLE IF NOT EXISTS settings_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS ai_explanations_cache (
    game_id        TEXT PRIMARY KEY,
    cache_key      TEXT NOT NULL,
    explanation    TEXT NOT NULL,
    model          TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ai_cache_game ON ai_explanations_cache(game_id);
"""


def _json_dumps(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return "{}"


def _utc_now() -> str:
    """Marca de tiempo UTC ISO-8601 (segundos) para capturas as-of."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _json_loads(value: Any, default: Any = None) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except Exception:
        return default


def _is_fixture_injury_name(name: Any) -> bool:
    normalized = str(name or "").strip().lower()
    return (
        normalized.startswith(("test ", "fixture ", "sample ", "demo "))
        or normalized in {"test player", "fixture player", "sample player"}
    )


class Database:
    def __init__(self, path: Path = DB_PATH):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.path),
            check_same_thread=False,
            timeout=30,
            isolation_level=None,  # autocommit; control explícito de transacciones
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            # WAL mode y pragmas de rendimiento / concurrencia
            self._conn.execute("PRAGMA journal_mode = WAL;")
            self._conn.execute("PRAGMA synchronous = NORMAL;")
            self._conn.execute("PRAGMA temp_store = MEMORY;")
            self._conn.execute("PRAGMA cache_size = -16000;")  # 16MB cache
            self._conn.execute("PRAGMA busy_timeout = 5000;")
            self._conn.execute("PRAGMA wal_autocheckpoint = 1000;")
            self._conn.commit()
        self._migrate()
        self._create_covering_indexes()

    def _migrate(self) -> None:
        """Migraciones ligeras para bases de datos creadas por versiones previas."""
        migrations = {
            "model_weights": {"rating_shrink": "REAL"},
            "games": {
                "period": "INTEGER",
                "clock": "TEXT",
                "finalized_at": "TEXT",
                "locked_at": "TEXT",
                "status_detail": "TEXT",
                "live_summary": "TEXT",
                "live_plays_json": "TEXT",
                "period_scores_json": "TEXT",
                "source_game_id": "TEXT",
                "boxscore_json": "TEXT",
                "lineups_json": "TEXT",
            },
            "injuries_log": {
                "off_impact_pts": "REAL DEFAULT 0",
                "def_impact_pts": "REAL DEFAULT 0",
                "player_context_json": "TEXT",
            },
            "market_lines": {
                "source": "TEXT DEFAULT 'manual'",
                "bookmaker": "TEXT",
                "is_manual": "INTEGER NOT NULL DEFAULT 1",
                "frozen": "INTEGER DEFAULT 0",
                "frozen_at": "TEXT",
                "captured_at_utc": "TEXT",
            },
            "injuries_log": {
                "report_time_utc": "TEXT",
            },
            "predictions": {
                "closing_spread": "REAL",
                "closing_total": "REAL",
                "closing_ml_home": "REAL",
                "closing_ml_away": "REAL",
                "clv_spread": "REAL",
                "clv_total": "REAL",
                "clv_ml": "REAL",
                "log_loss": "REAL",
            },
        }
        for table, columns in migrations.items():
            existing = {row["name"] for row in self.query(f"PRAGMA table_info({table})")}
            for name, declaration in columns.items():
                if name not in existing:
                    self.execute(
                        f"ALTER TABLE {table} ADD COLUMN {name} {declaration}"
                    )

    def _create_covering_indexes(self) -> None:
        """Crea índices cubrientes para consultas frecuentes."""
        indexes = [
            # Navegación instantánea por fecha y estado
            "CREATE INDEX IF NOT EXISTS idx_games_date_status_id "
            "ON games (game_date, status, game_id);",
            
            # Índice cubriente para cálculo directo de ROI, CLV y Brier Score
            "CREATE INDEX IF NOT EXISTS idx_predictions_settled_cover "
            "ON predictions (settled, prob_home_ml, prob_away_ml, "
            "prob_home_spread, prob_away_spread, prob_over, prob_under, "
            "ev_json);",
            
            # Índice para ventanas móviles (últimos 15 juegos por equipo)
            "CREATE INDEX IF NOT EXISTS idx_team_logs_team_date "
            "ON team_game_logs (team_abbr, game_date DESC);",
            
            # Índice para market_lines por juego y mercado
            "CREATE INDEX IF NOT EXISTS idx_market_lines_game_market "
            "ON market_lines (game_id, market, selection);",
            
            # Índice para injuries_log por juego y fecha
            "CREATE INDEX IF NOT EXISTS idx_injuries_game_date "
            "ON injuries_log (game_id, snapshot_date DESC);",
            
            # Índice para training_samples por fecha
            "CREATE INDEX IF NOT EXISTS idx_training_samples_date "
            "ON training_samples (game_date DESC);",

            # Índices as-of (captura temporal inmutable, sin lookahead).
            # Se crean aquí (tras _migrate) porque las columnas pueden añadirse
            # por migración en BDs previas.
            "CREATE INDEX IF NOT EXISTS idx_ml_captured "
            "ON market_lines (captured_at_utc);",
            "CREATE INDEX IF NOT EXISTS idx_ml_game_captured "
            "ON market_lines (game_id, captured_at_utc);",
            "CREATE INDEX IF NOT EXISTS idx_inj_game_report "
            "ON injuries_log (game_id, report_time_utc);",
        ]
        for sql in indexes:
            try:
                self.execute(sql)
            except Exception as e:
                LOG.debug("Índice ya existe o error: %s", e)

    # ------------------------------------------------------------------ core
    @contextmanager
    def cursor(self):
        with self._lock:
            cur = self._conn.cursor()
            try:
                yield cur
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            finally:
                cur.close()

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        with self.cursor() as cur:
            cur.execute(sql, params)
            return cur.lastrowid

    def executemany(self, sql: str, rows: Iterable[Sequence[Any]]) -> None:
        with self.cursor() as cur:
            cur.executemany(sql, rows)

    def batch_transaction(self, operations: List[Tuple[str, Sequence[Any]]]) -> None:
        """
        Ejecuta múltiples operaciones en una sola transacción.
        
        Args:
            operations: Lista de tuplas (sql, params) para ejecutar en orden.
        """
        with self.cursor() as cur:
            for sql, params in operations:
                cur.execute(sql, params)

    def query(self, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        with self._lock:
            cur = self._conn.cursor()
            try:
                cur.execute(sql, params)
                return [dict(r) for r in cur.fetchall()]
            finally:
                cur.close()

    def query_one(self, sql: str, params: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def _upsert(self, table: str, data: Dict[str, Any], conflict_cols: Sequence[str],
                update_cols: Optional[Sequence[str]] = None) -> None:
        cols = list(data.keys())
        placeholders = ",".join("?" for _ in cols)
        updates = update_cols or [c for c in cols if c not in conflict_cols]
        upd_sql = ",".join(f"{c}=excluded.{c}" for c in updates)
        sql = (
            f"INSERT INTO {table} ({','.join(cols)}) VALUES ({placeholders}) "
            f"ON CONFLICT({','.join(conflict_cols)}) DO UPDATE SET {upd_sql}"
        )
        self.execute(sql, [data[c] for c in cols])

    # ----------------------------------------------------------------- teams
    def save_teams(self, teams: Iterable[Dict[str, Any]]) -> None:
        for t in teams:
            abbr = normalize_abbr(t.get("abbreviation") or t.get("abbr") or "")
            if not abbr:
                continue
            data = {
                "team_id": int(t.get("team_id") or t.get("id") or 0) or None,
                "abbreviation": abbr,
                "full_name": t.get("full_name") or t.get("name"),
                "city": t.get("city"),
                "nickname": t.get("nickname"),
                "espn_id": str(t.get("espn_id") or "") or None,
                "conference": t.get("conference"),
                "division": t.get("division"),
                "updated_at": now_iso(),
            }
            if data["team_id"] is None:
                existing = self.query_one(
                    "SELECT team_id FROM teams WHERE abbreviation=?", (abbr,)
                )
                data["team_id"] = existing["team_id"] if existing else abs(hash(abbr)) % 2_000_000_000
            self._upsert("teams", data, ["abbreviation"])

    def get_teams(self) -> List[Dict[str, Any]]:
        return self.query("SELECT * FROM teams ORDER BY abbreviation")

    # ------------------------------------------------------------- team stats
    def save_team_stats(self, stats: Iterable[Dict[str, Any]]) -> int:
        count = 0
        for s in stats:
            abbr = normalize_abbr(s.get("team_abbr") or s.get("abbreviation") or "")
            if not abbr:
                continue
            row = {
                "team_abbr": abbr,
                "as_of_date": s.get("as_of_date") or date.today().isoformat(),
                "season": str(s.get("season") or ""),
            }
            numeric = [
                "gp", "wins", "losses", "pts_pg", "opp_pts_pg", "pace", "ortg", "drtg",
                "net_rtg", "efg_pct", "tov_pct", "orb_pct", "ft_rate",
                "opp_efg_pct", "opp_tov_pct", "opp_orb_pct", "opp_ft_rate",
                "home_gp", "home_wins", "home_pts_pg", "home_opp_pts_pg", "home_pace",
                "home_ortg", "home_drtg", "away_gp", "away_wins", "away_pts_pg",
                "away_opp_pts_pg", "away_pace", "away_ortg", "away_drtg",
                "l5_wins", "l5_losses", "l5_pts_pg", "l5_opp_pts_pg", "l5_margin",
                "l5_ortg", "l5_drtg", "l5_pace", "l10_wins", "l10_losses", "l10_pts_pg",
                "l10_opp_pts_pg", "l10_margin", "l10_ortg", "l10_drtg", "l10_pace",
                "rest_days", "b2b",
            ]
            for key in numeric:
                val = s.get(key)
                row[key] = float(val) if isinstance(val, (int, float)) else (0.0 if val == 0 else None)
            row["last_game_date"] = s.get("last_game_date")
            row["source"] = s.get("source")
            row["ff_opp_estimated"] = int(bool(s.get("ff_opp_estimated", 0)))
            row["updated_at"] = now_iso()
            self._upsert("team_stats", row, ["team_abbr", "as_of_date"])
            count += 1
        return count

    def get_team_stats(self, team_abbr: str, as_of_date: Optional[str] = None) -> Optional[Dict[str, Any]]:
        abbr = normalize_abbr(team_abbr)
        if as_of_date:
            rows = self.query(
                "SELECT * FROM team_stats WHERE team_abbr=? AND as_of_date<=? "
                "ORDER BY as_of_date DESC LIMIT 20",
                (abbr, as_of_date),
            )
        else:
            rows = self.query(
                "SELECT * FROM team_stats WHERE team_abbr=? "
                "ORDER BY as_of_date DESC LIMIT 20",
                (abbr,),
            )
        if not rows:
            return None
        # Las fuentes recientes a veces publican solo eficiencia ofensiva y
        # dejan en NULL defensa, forma reciente, local/visitante, etc. Sin este
        # merge el modelo caía al promedio de liga (drtg=114 para todos) y las
        # diferencias reales entre equipos quedaban anuladas. Preferimos el dato
        # más nuevo de cada columna y rellenamos solo los huecos con la última
        # fila completa disponible.
        merged = dict(rows[0])
        for row in rows[1:]:
            for key, value in row.items():
                if merged.get(key) is None and value is not None:
                    merged[key] = value
        return merged

    def get_all_team_stats(self, as_of_date: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
        if as_of_date:
            rows = self.query(
                "SELECT s.* FROM team_stats s JOIN ("
                "  SELECT team_abbr, MAX(as_of_date) md FROM team_stats WHERE as_of_date<=? "
                "  GROUP BY team_abbr) x ON s.team_abbr=x.team_abbr AND s.as_of_date=x.md",
                (as_of_date,),
            )
        else:
            rows = self.query(
                "SELECT s.* FROM team_stats s JOIN ("
                "  SELECT team_abbr, MAX(as_of_date) md FROM team_stats GROUP BY team_abbr) x "
                "  ON s.team_abbr=x.team_abbr AND s.as_of_date=x.md"
            )
        return {r["team_abbr"]: r for r in rows}

    def get_league_averages(self) -> Dict[str, float]:
        rows = self.query(
            "SELECT s.* FROM team_stats s JOIN ("
            "  SELECT team_abbr, MAX(as_of_date) md FROM team_stats GROUP BY team_abbr) x "
            "  ON s.team_abbr=x.team_abbr AND s.as_of_date=x.md"
        )
        out = dict(LEAGUE_DEFAULTS)
        if not rows:
            return out
        keys = ["pace", "ortg", "drtg", "efg_pct", "tov_pct", "orb_pct", "ft_rate",
                "opp_efg_pct", "opp_tov_pct", "opp_orb_pct", "opp_ft_rate"]
        for key in keys:
            vals = [float(r[key]) for r in rows if r.get(key) not in (None, 0)]
            if vals:
                out[key] = sum(vals) / len(vals)
        return out

    # ------------------------------------------------------------------ games
    def upsert_games(self, games: Iterable[Dict[str, Any]]) -> int:
        count = 0
        for g in games:
            game_id = str(g.get("game_id") or "").strip()
            home = normalize_abbr(g.get("home_abbr") or "")
            away = normalize_abbr(g.get("away_abbr") or "")
            if not game_id or not home or not away:
                continue
            # Evitar re-insertar duplicados sintéticos: si ya existe el partido
            # canónico (id numérico de ESPN) para el mismo cruce, omitir.
            if not game_id.isdigit():
                canon = self.query_one(
                    "SELECT game_id FROM games WHERE game_date=? AND home_abbr=? "
                    "AND away_abbr=? AND game_id NOT LIKE '%:%'",
                    (g.get("game_date") or date.today().isoformat(), home, away),
                )
                if canon:
                    continue
            existing = self.query_one("SELECT * FROM games WHERE game_id=?", (game_id,))
            status = g.get("status") or (existing or {}).get("status") or "Scheduled"
            
            # Máquina de estados unidireccional: programado -> live -> final
            # No se permite retroceder (live/final -> programado)
            locked_at = (existing or {}).get("locked_at")
            status_rank = {"scheduled": 0, "pre": 0, "in progress": 1, "final": 2}
            old_status = str(existing.get("status") or "").lower() if existing else "scheduled"
            new_status = str(status).lower()
            old_rank = status_rank.get(old_status, 0)
            new_rank = status_rank.get(new_status, 0)
            
            if new_rank < old_rank:
                # No permitir retroceder en el estado
                status = existing.get("status")
                new_status = old_status
                new_rank = old_rank
            elif new_rank > old_rank:
                # Avanzar estado: programado -> live -> final
                # Congelar en la primera transición a live o final
                if new_rank >= 1 and locked_at is None:
                    locked_at = now_iso()
            
            finalized_at = (existing or {}).get("finalized_at")
            if str(status).lower() == "final":
                finalized_at = finalized_at or now_iso()
            else:
                finalized_at = None
            
            home_score = g.get("home_score")
            away_score = g.get("away_score")
            if home_score in (None, "") and existing:
                home_score = existing.get("home_score")
            if away_score in (None, "") and existing:
                away_score = existing.get("away_score")
            home_score = int(home_score) if home_score not in (None, "") else None
            away_score = int(away_score) if away_score not in (None, "") else None
            score_corrected = bool(
                existing
                and str(existing.get("status") or "").lower() == "final"
                and str(status).lower() == "final"
                and existing.get("home_score") is not None
                and existing.get("away_score") is not None
                and home_score is not None
                and away_score is not None
                and (
                    int(existing["home_score"]) != home_score
                    or int(existing["away_score"]) != away_score
                )
            )
            if score_corrected:
                self._invalidate_settled_prediction(game_id)
                finalized_at = now_iso()
            period_scores = g.get("period_scores")
            if period_scores is None and existing:
                period_scores = _json_loads(existing.get("period_scores_json"), None)
            boxscore = g.get("boxscore")
            if boxscore is None and existing:
                boxscore = _json_loads(existing.get("boxscore_json"), None)
            lineups = g.get("lineups")
            if lineups is None and existing:
                lineups = _json_loads(existing.get("lineups_json"), None)
            live_plays = (
                g.get("live_plays") if "live_plays" in g
                else _json_loads((existing or {}).get("live_plays_json"), None)
            )
            row = {
                "game_id": game_id,
                "game_date": g.get("game_date") or date.today().isoformat(),
                "start_time": g.get("start_time") or (existing or {}).get("start_time"),
                "season": str(g.get("season") or ""),
                "season_type": g.get("season_type"),
                "home_abbr": home,
                "away_abbr": away,
                "home_team_id": g.get("home_team_id"),
                "away_team_id": g.get("away_team_id"),
                "status": status,
                "home_score": home_score,
                "away_score": away_score,
                "period": g.get("period", (existing or {}).get("period")),
                "clock": g.get("clock", (existing or {}).get("clock")),
                "finalized_at": finalized_at,
                "locked_at": locked_at,
                "status_detail": (
                    g.get("status_detail") if "status_detail" in g
                    else (existing or {}).get("status_detail")
                ),
                "live_summary": (
                    g.get("live_summary") if "live_summary" in g
                    else (existing or {}).get("live_summary")
                ),
                "live_plays_json": (
                    _json_dumps(live_plays) if live_plays is not None else None
                ),
                "period_scores_json": _json_dumps(period_scores) if period_scores is not None else None,
                "source_game_id": g.get("source_game_id") or (existing or {}).get("source_game_id"),
                "boxscore_json": _json_dumps(boxscore) if boxscore is not None else None,
                "lineups_json": _json_dumps(lineups) if lineups is not None else None,
                "venue": g.get("venue") or (existing or {}).get("venue"),
                "source": g.get("source") or (existing or {}).get("source"),
                "home_rest": g.get("home_rest", (existing or {}).get("home_rest")),
                "away_rest": g.get("away_rest", (existing or {}).get("away_rest")),
                "home_b2b": int(g.get("home_b2b", (existing or {}).get("home_b2b") or 0) or 0),
                "away_b2b": int(g.get("away_b2b", (existing or {}).get("away_b2b") or 0) or 0),
                "updated_at": now_iso(),
            }
            try:
                self._upsert("games", row, ["game_id"])
                count += 1
            except sqlite3.IntegrityError:
                # El índice único (game_date,home_abbr,away_abbr) ya existe con
                # otro game_id canónico: se omite el duplicado sin romper el sync.
                continue
        return count

    def get_games(self, game_date: Optional[str] = None, days: int = 1) -> List[Dict[str, Any]]:
        if game_date:
            if days > 1:
                end_date = (
                    datetime.strptime(game_date, "%Y-%m-%d").date()
                    + timedelta(days=days - 1)
                ).isoformat()
                rows = self.query(
                    "SELECT * FROM games WHERE game_id NOT LIKE '%:%' "
                    "AND game_date>=? AND game_date<=? "
                    "ORDER BY game_date, start_time, game_id",
                    (game_date, end_date),
                )
                return self._decode_game_rows(rows)
            rows = self.query(
                "SELECT * FROM games WHERE game_id NOT LIKE '%:%' AND game_date=? "
                "ORDER BY start_time, game_id", (game_date,)
            )
            return self._decode_game_rows(rows)
        return self._decode_game_rows(
            self.query("SELECT * FROM games ORDER BY game_date, start_time LIMIT 500")
        )

    def get_game(self, game_id: str) -> Optional[Dict[str, Any]]:
        row = self.query_one("SELECT * FROM games WHERE game_id=?", (game_id,))
        return self._decode_game_rows([row])[0] if row else None

    def save_game_lineups(self, game_id: str, lineups: Dict[str, Any]) -> None:
        self.execute(
            "UPDATE games SET lineups_json=?, updated_at=? WHERE game_id=?",
            (_json_dumps(lineups), now_iso(), game_id),
        )

    @staticmethod
    def _decode_game_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        for row in rows:
            row["period_scores"] = _json_loads(row.get("period_scores_json"), {})
            row["boxscore"] = _json_loads(row.get("boxscore_json"), {})
            row["live_plays"] = _json_loads(row.get("live_plays_json"), [])
            row["lineups"] = _json_loads(row.get("lineups_json"), {})
        return rows

    def update_game_result(self, game_id: str, home_score: int, away_score: int,
                           status: str = "Final") -> None:
        existing = self.query_one(
            "SELECT status, home_score, away_score, finalized_at "
            "FROM games WHERE game_id=?",
            (game_id,),
        )
        score_corrected = bool(
            existing
            and str(existing.get("status") or "").lower() == "final"
            and str(status).lower() == "final"
            and existing.get("home_score") is not None
            and existing.get("away_score") is not None
            and (
                int(existing["home_score"]) != int(home_score)
                or int(existing["away_score"]) != int(away_score)
            )
        )
        if score_corrected:
            self._invalidate_settled_prediction(game_id)
        finalized_at = (existing or {}).get("finalized_at")
        if str(status).lower() == "final":
            finalized_at = now_iso() if score_corrected else finalized_at or now_iso()
        self.execute(
            "UPDATE games SET home_score=?, away_score=?, status=?, "
            "finalized_at=CASE WHEN lower(?)='final' THEN ? ELSE finalized_at END, "
            "updated_at=? WHERE game_id=?",
            (
                int(home_score), int(away_score), status, status, finalized_at,
                now_iso(), game_id,
            ),
        )

    def _invalidate_settled_prediction(self, game_id: str) -> None:
        prediction = self.query_one(
            "SELECT settled FROM predictions WHERE game_id=?", (game_id,)
        )
        if not prediction or not int(prediction.get("settled") or 0):
            return
        self.execute(
            "UPDATE predictions SET settled=0, actual_home_score=NULL, "
            "actual_away_score=NULL, actual_margin=NULL, actual_total=NULL, "
            "res_ml=NULL, res_spread=NULL, res_total=NULL, res_home_tt=NULL, "
            "res_away_tt=NULL, brier_ml=NULL, err_margin=NULL, err_total=NULL, "
            "settled_at=NULL WHERE game_id=?",
            (game_id,),
        )
        self.execute("DELETE FROM training_samples WHERE game_id=?", (game_id,))

    def get_unsettled_games(self, before_date: Optional[str] = None) -> List[Dict[str, Any]]:
        before_date = before_date or date.today().isoformat()
        return self.query(
            "SELECT g.* FROM games g JOIN predictions p ON p.game_id=g.game_id "
            "WHERE p.settled=0 AND g.game_date<=? AND g.status!='Final' "
            "ORDER BY g.game_date",
            (before_date,),
        )

    def get_team_last_game_date(self, team_abbr: str, before_date: str) -> Optional[str]:
        """
        Última fecha de partido DISPUTADO por el equipo antes de `before_date`.
        Considera un partido como disputado si está Final o tiene marcador
        registrado (evita perder juegos aún no marcados 'Final' en la BD).
        """
        row = self.query_one(
            "SELECT MAX(game_date) d FROM games "
            "WHERE game_date<? AND (home_abbr=? OR away_abbr=?) "
            "AND (lower(status)='final' OR status LIKE '%Final%' "
            "     OR (home_score IS NOT NULL AND away_score IS NOT NULL))",
            (before_date, normalize_abbr(team_abbr), normalize_abbr(team_abbr)),
        )
        return row.get("d") if row else None

    def get_team_records(self, team_abbr: str,
                         as_of_date: Optional[str] = None) -> Dict[str, Any]:
        """
        Récords SU / ATS / O/U de un equipo a partir de partidos finalizados.
        Usa `predictions` (spread_line, total_line, res_spread, res_total) y,
        como respaldo, `market_lines`. Desglosa general y casa/fuera.
        """
        team = normalize_abbr(team_abbr)
        date_filter = " AND game_date<=?" if as_of_date else ""
        params: List[Any] = [team, team]
        if as_of_date:
            params.append(as_of_date)
        rows = self.query(
            "SELECT game_id, game_date, home_abbr, away_abbr, home_score, away_score, "
            "status FROM games WHERE (home_abbr=? OR away_abbr=?){df} "
            "AND (lower(status)='final' OR (home_score IS NOT NULL AND away_score IS NOT NULL)) "
            "ORDER BY game_date DESC".format(df=date_filter),
            tuple(params),
        )

        def _empty() -> Dict[str, int]:
            return {"w": 0, "l": 0, "p": 0}

        su = _empty(); ats = _empty(); ou = _empty()
        su_home = _empty(); ats_home = _empty(); ou_home = _empty()
        su_away = _empty(); ats_away = _empty(); ou_away = _empty()

        for g in rows:
            is_home = normalize_abbr(g["home_abbr"]) == team
            opp = g["away_abbr"] if is_home else g["home_abbr"]
            team_score = g["home_score"] if is_home else g["away_score"]
            opp_score = g["away_score"] if is_home else g["home_score"]
            if team_score is None or opp_score is None:
                continue
            margin = float(team_score) - float(opp_score)       # + = victoria
            total = float(team_score) + float(opp_score)

            # --- SU ---
            su["w" if margin > 0 else "l" if margin < 0 else "p"] += 1
            (su_home if is_home else su_away)["w" if margin > 0 else "l" if margin < 0 else "p"] += 1

            # Línea guardada: predictions primero, luego market_lines
            pred = self.query_one(
                "SELECT spread_line, total_line, res_spread, res_total "
                "FROM predictions WHERE game_id=?", (g["game_id"],)
            )
            spread_line = None
            total_line = None
            if pred:
                spread_line = pred.get("spread_line")
                total_line = pred.get("total_line")
            if spread_line is None or total_line is None:
                ml = {
                    (r["market"], r["selection"]): r.get("line")
                    for r in self.query(
                        "SELECT market, selection, line FROM market_lines WHERE game_id=?",
                        (g["game_id"],),
                    )
                }
                if spread_line is None:
                    spread_line = ml.get(("spread", "home" if is_home else "away"))
                    if spread_line is None:
                        alt = ml.get(("spread", "away" if is_home else "home"))
                        spread_line = (-alt) if alt is not None else None
                if total_line is None:
                    total_line = ml.get(("total", "over")) or ml.get(("total", "under"))

            # --- ATS (spread del equipo; margin + spread > 0 => cubre) ---
            if spread_line is not None:
                cover = margin + float(spread_line)
                ats["w" if cover > 0 else "l" if cover < 0 else "p"] += 1
                (ats_home if is_home else ats_away)["w" if cover > 0 else "l" if cover < 0 else "p"] += 1

            # --- O/U ---
            if total_line is not None:
                diff = total - float(total_line)
                ou["w" if diff > 0 else "l" if diff < 0 else "p"] += 1  # w=over, l=under
                (ou_home if is_home else ou_away)["w" if diff > 0 else "l" if diff < 0 else "p"] += 1

        def _fmt(d: Dict[str, int], order: str = "wl") -> Dict[str, Any]:
            return {
                "w": d["w"], "l": d["l"], "p": d["p"],
                "gp": d["w"] + d["l"] + d["p"],
                "text": "-".join(str(d[k]) for k in order),
            }

        return {
            "team": team,
            "su": _fmt(su),
            "ats": _fmt(ats),
            "ou": _fmt(ou, "wl"),   # over-under-push
            "home": {"su": _fmt(su_home), "ats": _fmt(ats_home), "ou": _fmt(ou_home)},
            "away": {"su": _fmt(su_away), "ats": _fmt(ats_away), "ou": _fmt(ou_away)},
        }

    def get_team_recent_games(self, team_abbr: str,
                              as_of_date: Optional[str] = None,
                              limit: int = 10) -> List[Dict[str, Any]]:
        """Últimos N partidos finalizados de un equipo (más reciente primero)."""
        team = normalize_abbr(team_abbr)
        date_filter = " AND game_date<=?" if as_of_date else ""
        params: List[Any] = [team, team]
        if as_of_date:
            params.append(as_of_date)
        params.append(limit)
        rows = self.query(
            "SELECT game_id, game_date, home_abbr, away_abbr, home_score, away_score "
            "FROM games WHERE (home_abbr=? OR away_abbr=?){df} "
            "AND (lower(status)='final' OR (home_score IS NOT NULL AND away_score IS NOT NULL)) "
            "ORDER BY game_date DESC LIMIT ?".format(df=date_filter),
            tuple(params),
        )
        out: List[Dict[str, Any]] = []
        for g in rows:
            is_home = normalize_abbr(g["home_abbr"]) == team
            team_score = g["home_score"] if is_home else g["away_score"]
            opp_score = g["away_score"] if is_home else g["home_score"]
            if team_score is None or opp_score is None:
                continue
            margin = float(team_score) - float(opp_score)
            total = float(team_score) + float(opp_score)
            pred = self.query_one(
                "SELECT spread_line, total_line FROM predictions WHERE game_id=?",
                (g["game_id"],),
            )
            spread_line = pred.get("spread_line") if pred else None
            total_line = pred.get("total_line") if pred else None
            ats_res = None
            ou_res = None
            if spread_line is not None:
                cover = margin + float(spread_line)
                ats_res = "W" if cover > 0 else "L" if cover < 0 else "P"
            if total_line is not None:
                diff = total - float(total_line)
                ou_res = "O" if diff > 0 else "U" if diff < 0 else "P"
            out.append({
                "game_date": g["game_date"],
                "opponent": g["away_abbr"] if is_home else g["home_abbr"],
                "home": is_home,
                "margin": round(margin, 1),
                "total": round(total, 1),
                "su": "W" if margin > 0 else "L" if margin < 0 else "P",
                "ats": ats_res,
                "ou": ou_res,
            })
        return out

    def get_h2h(self, team_a: str, team_b: str,
                before_date: Optional[str] = None,
                limit: int = 8) -> Dict[str, Any]:
        """
        Enfrentamientos directos entre dos franquicias (partidos finalizados).
        Devuelve récords SU/ATS/O/U de A vs B, últimos cruces y promedios.
        """
        a = normalize_abbr(team_a)
        b = normalize_abbr(team_b)
        date_filter = " AND game_date<?" if before_date else ""
        params: List[Any] = [a, b, b, a]
        if before_date:
            params.append(before_date)
        params.append(limit)
        rows = self.query(
            "SELECT game_id, game_date, home_abbr, away_abbr, home_score, away_score "
            "FROM games WHERE ((home_abbr=? AND away_abbr=?) OR (home_abbr=? AND away_abbr=?)) "
            "AND (lower(status)='final' OR (home_score IS NOT NULL AND away_score IS NOT NULL))"
            "{df} ORDER BY game_date DESC LIMIT ?".format(df=date_filter),
            tuple(params),
        )

        def _empty() -> Dict[str, int]:
            return {"w": 0, "l": 0, "p": 0}

        su_a = _empty(); ats_a = _empty(); ou_a = _empty()
        meetings: List[Dict[str, Any]] = []
        tot_a = 0.0; tot_b = 0.0; tot_all = 0.0; n = 0

        for g in rows:
            a_is_home = normalize_abbr(g["home_abbr"]) == a
            a_score = g["home_score"] if a_is_home else g["away_score"]
            b_score = g["away_score"] if a_is_home else g["home_score"]
            if a_score is None or b_score is None:
                continue
            a_margin = float(a_score) - float(b_score)
            total = float(a_score) + float(b_score)
            su_a["w" if a_margin > 0 else "l" if a_margin < 0 else "p"] += 1
            tot_a += float(a_score); tot_b += float(b_score); tot_all += total; n += 1

            pred = self.query_one(
                "SELECT spread_line, total_line FROM predictions WHERE game_id=?",
                (g["game_id"],),
            )
            spread_line = pred.get("spread_line") if pred else None
            total_line = pred.get("total_line") if pred else None
            if spread_line is not None:
                # spread_line es el hándicap del LOCAL; convertir al de A.
                a_line = spread_line if a_is_home else -spread_line
                cover = a_margin + float(a_line)
                ats_a["w" if cover > 0 else "l" if cover < 0 else "p"] += 1
            ou_res = None
            if total_line is not None:
                diff = total - float(total_line)
                ou_a["w" if diff > 0 else "l" if diff < 0 else "p"] += 1  # w=over
                ou_res = "O" if diff > 0 else "U" if diff < 0 else "P"
            meetings.append({
                "game_date": g["game_date"],
                "home": g["home_abbr"], "away": g["away_abbr"],
                "home_score": g["home_score"], "away_score": g["away_score"],
                "total": round(total, 1), "ou": ou_res,
            })

        def _fmt(d: Dict[str, int], order: str) -> Dict[str, Any]:
            return {"w": d["w"], "l": d["l"], "p": d["p"],
                    "gp": d["w"] + d["l"] + d["p"],
                    "text": "-".join(str(d[k]) for k in order)}

        return {
            "team_a": a, "team_b": b,
            "su": _fmt(su_a, "wl"),
            "ats": _fmt(ats_a, "wl"),
            "ou": _fmt(ou_a, "wl"),
            "meetings": meetings,
            "avg_a": round(tot_a / n, 1) if n else None,
            "avg_b": round(tot_b / n, 1) if n else None,
            "avg_total": round(tot_all / n, 1) if n else None,
            "gp": n,
        }

    # --------------------------------------------------------------- injuries
    def save_injury_snapshot(self, records: Iterable[Dict[str, Any]],
                             game_id: Optional[str] = None,
                             snapshot_date: Optional[str] = None,
                             source: str = "espn") -> List[Dict[str, Any]]:
        """
        Inserta una instantanea y compara con el ultimo estado registrado de cada
        jugador. Devuelve los registros enriquecidos (prev_status, is_change).
        """
        snapshot_date = snapshot_date or date.today().isoformat()
        # Usar UTC para evitar lookahead bias en evaluación histórica
        from datetime import timezone
        ts = datetime.now(timezone.utc).replace(microsecond=0).isoformat(sep=" ")
        enriched: List[Dict[str, Any]] = []
        with self.cursor() as cur:
            for rec in records:
                name = (rec.get("player_name") or "").strip()
                team = normalize_abbr(rec.get("team_abbr") or "")
                if not name or not team or _is_fixture_injury_name(name):
                    continue
                gid = rec.get("game_id") or game_id
                status = str(rec.get("status") or "available").strip().lower()
                cur.execute(
                    "SELECT status, snapshot_ts, snapshot_date, impact_pts, "
                    "off_impact_pts, def_impact_pts, player_context_json FROM injuries_log "
                    "WHERE player_name=? AND team_abbr=? "
                    "ORDER BY snapshot_ts DESC, id DESC LIMIT 1",
                    (name, team),
                )
                prev_row = cur.fetchone()
                prev_status = prev_row["status"] if prev_row else None
                # Evita duplicar la misma instantanea cada pocos minutos.
                if (
                    prev_row
                    and prev_status == status
                    and prev_row["snapshot_date"] == snapshot_date
                ):
                    try:
                        prev_ts = datetime.fromisoformat(str(prev_row["snapshot_ts"]))
                        same_profile = (
                            abs(
                                float(prev_row["impact_pts"] or 0)
                                - float(rec.get("impact_pts") or 0)
                            ) < 0.01
                            and abs(
                                float(prev_row["off_impact_pts"] or 0)
                                - float(rec.get("off_impact_pts") or 0)
                            ) < 0.01
                            and abs(
                                float(prev_row["def_impact_pts"] or 0)
                                - float(rec.get("def_impact_pts") or 0)
                            ) < 0.01
                            and _json_loads(prev_row["player_context_json"], {})
                            == (rec.get("player_context") or {})
                        )
                        if same_profile and (datetime.now() - prev_ts).total_seconds() < 20 * 60:
                            continue
                    except Exception:
                        pass
                from config import status_worsened

                changed = int(status_worsened(prev_status, status))
                impact = float(rec.get("impact_pts") or 0.0)
                cur.execute(
                    "INSERT INTO injuries_log (game_id, team_abbr, player_name, status, "
                    "prev_status, reason, is_change, is_key_player, impact_pts, "
                    "off_impact_pts, def_impact_pts, player_context_json, manual, "
                    "source, snapshot_date, snapshot_ts, report_time_utc) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        gid, team, name, status, prev_status,
                        rec.get("reason") or "", changed,
                        int(bool(rec.get("is_key_player"))), impact,
                        float(rec.get("off_impact_pts") or 0.0),
                        float(rec.get("def_impact_pts") or 0.0),
                        _json_dumps(rec.get("player_context") or {}),
                        int(bool(rec.get("manual"))), rec.get("source") or source,
                        snapshot_date, ts, _utc_now(),
                    ),
                )
                item = dict(rec)
                item.update({
                    "game_id": gid, "team_abbr": team, "player_name": name,
                    "status": status, "prev_status": prev_status,
                    "is_change": changed, "snapshot_ts": ts,
                    "snapshot_date": snapshot_date,
                })
                enriched.append(item)
        return enriched

    def get_latest_injuries(self, game_id: str) -> List[Dict[str, Any]]:
        rows = self.query(
            "SELECT * FROM ("
            " SELECT *, ROW_NUMBER() OVER (PARTITION BY player_name ORDER BY snapshot_ts DESC, id DESC) rn"
            " FROM injuries_log WHERE game_id=? AND snapshot_date>=?"
            ") WHERE rn=1 ORDER BY team_abbr, "
            "CASE status WHEN 'out' THEN 0 WHEN 'doubtful' THEN 1 WHEN 'questionable' THEN 2 ELSE 3 END,"
            " impact_pts DESC",
            (game_id, (date.today() - timedelta(days=7)).isoformat()),
        )
        return [
            row for row in self._decode_injury_rows(rows)
            if not _is_fixture_injury_name(row.get("player_name"))
        ]

    def get_team_injuries_latest(self, team_abbr: str) -> List[Dict[str, Any]]:
        rows = self.query(
            "SELECT * FROM ("
            " SELECT *, ROW_NUMBER() OVER (PARTITION BY player_name ORDER BY snapshot_ts DESC, id DESC) rn"
            " FROM injuries_log WHERE team_abbr=?"
            ") WHERE rn=1 ORDER BY impact_pts DESC",
            (normalize_abbr(team_abbr),),
        )
        return [
            row for row in self._decode_injury_rows(rows)
            if not _is_fixture_injury_name(row.get("player_name"))
        ]

    @staticmethod
    def _decode_injury_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        for row in rows:
            row["player_context"] = _json_loads(
                row.get("player_context_json"), {}
            )
        return rows

    def get_injury_history(self, game_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        rows = self.query(
            "SELECT * FROM injuries_log WHERE game_id=? ORDER BY snapshot_ts DESC, id DESC LIMIT ?",
            (game_id, limit),
        )
        return self._decode_injury_rows(rows)

    def recent_injury_changes(self, game_date: Optional[str] = None) -> List[Dict[str, Any]]:
        game_date = game_date or date.today().isoformat()
        return self.query(
            "SELECT * FROM injuries_log WHERE snapshot_date=? AND is_change=1 "
            "ORDER BY snapshot_ts DESC",
            (game_date,),
        )

    # ------------------------------------------------------------- predictions
    def upsert_prediction(self, pred: Dict[str, Any]) -> None:
        game_id = str(pred.get("game_id") or "")
        if not game_id:
            return
        existing = self.query_one(
            "SELECT id, created_at, settled FROM predictions WHERE game_id=?", (game_id,)
        )
        if existing and int(existing.get("settled") or 0) == 1:
            return
        
        # Verificar estado del juego: no sobrescribir si ya está live/final
        game = self.query_one("SELECT status, locked_at FROM games WHERE game_id=?", (game_id,))
        if game:
            status = str(game.get("status") or "").lower()
            if status in ("in progress", "final", "post") and existing:
                # Juego en vivo o final: solo permitir insert si no existe, no update
                if existing:
                    return
        
        row: Dict[str, Any] = {
            "game_id": game_id,
            "created_at": (existing or {}).get("created_at") or pred.get("created_at") or now_iso(),
            "updated_at": now_iso(),
            "model_version": pred.get("model_version"),
            "features_json": _json_dumps(pred.get("features") or pred.get("features_json") or {}),
            "home_poss": pred.get("home_poss"),
            "away_poss": pred.get("away_poss"),
            "home_pts": pred.get("home_pts"),
            "away_pts": pred.get("away_pts"),
            "exp_margin": pred.get("exp_margin"),
            "exp_total": pred.get("exp_total"),
            "prob_home_ml": pred.get("prob_home_ml"),
            "prob_away_ml": pred.get("prob_away_ml"),
            "prob_home_spread": pred.get("prob_home_spread"),
            "prob_away_spread": pred.get("prob_away_spread"),
            "prob_over": pred.get("prob_over"),
            "prob_under": pred.get("prob_under"),
            "prob_home_tt_over": pred.get("prob_home_tt_over"),
            "prob_home_tt_under": pred.get("prob_home_tt_under"),
            "prob_away_tt_over": pred.get("prob_away_tt_over"),
            "prob_away_tt_under": pred.get("prob_away_tt_under"),
            "spread_line": pred.get("spread_line"),
            "total_line": pred.get("total_line"),
            "home_tt_line": pred.get("home_tt_line"),
            "away_tt_line": pred.get("away_tt_line"),
            "odds_json": _json_dumps(pred.get("odds") or {}),
            "ev_json": _json_dumps(pred.get("ev") or {}),
            "settled": int(pred.get("settled") or 0),
            "notes": pred.get("notes"),
            # Línea de cierre = último snapshot pre-partido (el upsert solo corre
            # en pre-game; al pasar a live/final se congela y no se sobrescribe).
            "closing_spread": pred.get("spread_line"),
            "closing_total": pred.get("total_line"),
            "closing_ml_home": (pred.get("odds") or {}).get("ml:home", {}).get("odds")
                if isinstance(pred.get("odds"), dict) else None,
            "closing_ml_away": (pred.get("odds") or {}).get("ml:away", {}).get("odds")
                if isinstance(pred.get("odds"), dict) else None,
        }
        # No sobrescribir resultados ya liquidados
        if existing:
            self._upsert(
                "predictions", row, ["game_id"],
                update_cols=[c for c in row.keys() if c not in ("game_id", "created_at")],
            )
        else:
            self.execute(
                "INSERT INTO predictions (" + ",".join(row.keys()) + ") VALUES ("
                + ",".join("?" for _ in row) + ")",
                [row[c] for c in row.keys()],
            )

    def get_prediction(self, game_id: str) -> Optional[Dict[str, Any]]:
        row = self.query_one("SELECT * FROM predictions WHERE game_id=?", (game_id,))
        if row:
            row["features"] = _json_loads(row.get("features_json"), {})
            row["odds"] = _json_loads(row.get("odds_json"), {})
            row["ev"] = _json_loads(row.get("ev_json"), {})
        return row

    def capture_closing_for_scheduled(self) -> Dict[str, Any]:
        """
        Registra/actualiza la línea de cierre (closing_spread/total/ml) de los
        partidos aún PROGRAMADOS (scheduled/pre) a partir de sus market_lines
        actuales. NO toca partidos live/final (congelados) ni modifica picks,
        probabilidades ni cuotas; solo la marca de cierre pre-tip-off.
        """
        games = self.query(
            "SELECT game_id FROM games WHERE lower(status) IN "
            "('scheduled','pre','pregame','postponed','')"
        )
        updated = 0
        for g in games:
            gid = g["game_id"]
            lines = self.get_market_lines(gid)
            spread = None
            total = None
            ml_home = None
            ml_away = None
            sp = lines.get("spread:home") or lines.get("spread:away")
            if sp:
                spread = sp.get("line")
                if sp.get("selection") == "away" and spread is not None:
                    spread = -spread
            tot = lines.get("total:over") or lines.get("total:under")
            if tot:
                total = tot.get("line")
            mh = lines.get("ml:home")
            ma = lines.get("ml:away")
            if mh:
                ml_home = mh.get("odds")
            if ma:
                ml_away = ma.get("odds")
            if spread is None and total is None and ml_home is None and ml_away is None:
                continue
            pred = self.query_one("SELECT game_id FROM predictions WHERE game_id=?", (gid,))
            if pred:
                self.execute(
                    "UPDATE predictions SET closing_spread=?, closing_total=?, "
                    "closing_ml_home=?, closing_ml_away=?, updated_at=? WHERE game_id=?",
                    (spread, total, ml_home, ml_away, now_iso(), gid),
                )
            else:
                self.execute(
                    "INSERT INTO predictions (game_id, created_at, updated_at, "
                    "closing_spread, closing_total, closing_ml_home, closing_ml_away) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (gid, now_iso(), now_iso(), spread, total, ml_home, ml_away),
                )
            # Congelar líneas de cierre (is_locked/frozen) solo pre-tipoff.
            self.execute(
                "UPDATE market_lines SET frozen=1, frozen_at=? "
                "WHERE game_id=? AND frozen=0",
                (_utc_now(), gid),
            )
            updated += 1
        return {"ok": True, "updated": updated, "scanned": len(games)}

    def get_market_lines_asof(self, game_id: str,
                              cutoff_utc: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
        """
        Líneas de mercado con filtro as-of: solo capturas con
        captured_at_utc <= cutoff_utc (sin lookahead). Si ninguna fila tiene
        captured_at_utc (datos legacy), se devuelven todas como respaldo.
        """
        if cutoff_utc:
            rows = self.query(
                "SELECT market, selection, line, odds, odds_input, captured_at_utc "
                "FROM market_lines WHERE game_id=? AND captured_at_utc IS NOT NULL "
                "AND captured_at_utc<=?",
                (game_id, cutoff_utc),
            )
            if not rows:
                rows = self.query(
                    "SELECT market, selection, line, odds, odds_input, captured_at_utc "
                    "FROM market_lines WHERE game_id=?",
                    (game_id,),
                )
        else:
            rows = self.query(
                "SELECT market, selection, line, odds, odds_input, captured_at_utc "
                "FROM market_lines WHERE game_id=?",
                (game_id,),
            )
        out: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            out[f"{r['market']}:{r['selection']}"] = {
                "line": r["line"], "odds": r["odds"],
                "odds_input": r["odds_input"], "captured_at_utc": r["captured_at_utc"],
            }
        return out

    def get_predictions_for_date(self, game_date: str) -> List[Dict[str, Any]]:
        rows = self.query(
            "SELECT p.* FROM predictions p JOIN games g ON g.game_id=p.game_id "
            "WHERE g.game_date=? ORDER BY g.start_time",
            (game_date,),
        )
        for row in rows:
            row["features"] = _json_loads(row.get("features_json"), {})
            row["odds"] = _json_loads(row.get("odds_json"), {})
            row["ev"] = _json_loads(row.get("ev_json"), {})
        return rows

    def get_unsettled_predictions(self) -> List[Dict[str, Any]]:
        rows = self.query(
            "SELECT p.*, g.game_date, g.home_abbr, g.away_abbr, g.home_score, g.away_score, "
            "g.status FROM predictions p JOIN games g ON g.game_id=p.game_id "
            "WHERE p.settled=0 ORDER BY g.game_date"
        )
        for row in rows:
            row["features"] = _json_loads(row.get("features_json"), {})
        return rows

    def mark_prediction_settled(self, game_id: str, results: Dict[str, Any]) -> None:
        self.execute(
            "UPDATE predictions SET settled=1, actual_home_score=?, actual_away_score=?, "
            "actual_margin=?, actual_total=?, res_ml=?, res_spread=?, res_total=?, "
            "res_home_tt=?, res_away_tt=?, brier_ml=?, log_loss=?, err_margin=?, err_total=?, "
            "clv_spread=?, clv_total=?, clv_ml=?, settled_at=? WHERE game_id=?",
            (
                results.get("actual_home_score"), results.get("actual_away_score"),
                results.get("actual_margin"), results.get("actual_total"),
                results.get("res_ml"), results.get("res_spread"), results.get("res_total"),
                results.get("res_home_tt"), results.get("res_away_tt"),
                results.get("brier_ml"), results.get("log_loss"),
                results.get("err_margin"), results.get("err_total"),
                results.get("clv_spread"), results.get("clv_total"), results.get("clv_ml"),
                now_iso(), game_id,
            ),
        )

    def get_settled_predictions(self, limit: int = 500) -> List[Dict[str, Any]]:
        rows = self.query(
            "SELECT p.*, g.game_date FROM predictions p JOIN games g ON g.game_id=p.game_id "
            "WHERE p.settled=1 ORDER BY g.game_date DESC LIMIT ?",
            (limit,),
        )
        for row in rows:
            row["features"] = _json_loads(row.get("features_json"), {})
        return rows

    def get_settled_predictions_for_date(self, game_date: str) -> List[Dict[str, Any]]:
        """Get settled predictions for a specific date."""
        rows = self.query(
            "SELECT p.*, g.game_date FROM predictions p JOIN games g ON g.game_id=p.game_id "
            "WHERE p.settled=1 AND g.game_date=? ORDER BY g.game_date DESC",
            (game_date,),
        )
        for row in rows:
            row["features"] = _json_loads(row.get("features_json"), {})
        return rows

    def get_prediction_history(self, limit: int = 100) -> List[Dict[str, Any]]:
        return self.query(
            "SELECT p.*, g.game_date, g.home_abbr, g.away_abbr FROM predictions p "
            "JOIN games g ON g.game_id=p.game_id ORDER BY g.game_date DESC LIMIT ?",
            (limit,),
        )

    # ------------------------------------------------------------ market lines
    def save_market_line(self, game_id: str, market: str, selection: str,
                          line: Optional[float], odds: Optional[float],
                          odds_input: Optional[str] = None,
                          source: str = "manual",
                          respect_manual: bool = False,
                          respect_frozen: bool = True,
                          bookmaker: Optional[str] = None) -> bool:
        # Las líneas automáticas solo se aceptan antes del inicio. Una vez el
        # partido está en curso o finalizado, la última línea pre-partido queda
        # congelada y no se deja entrar el movimiento en vivo.
        if source != "manual":
            game = self.get_game(game_id)
            if game and str(game.get("status") or "").strip().lower() not in (
                "", "scheduled", "pre", "pregame", "postponed",
            ):
                return False
        if respect_frozen:
            existing = self.query_one(
                "SELECT frozen FROM market_lines WHERE game_id=? AND market=? AND selection=?",
                (game_id, market, selection),
            )
            if existing and int(existing.get("frozen") or 0):
                return False
        if respect_manual:
            existing = self.query_one(
                "SELECT is_manual FROM market_lines WHERE game_id=? AND market=? AND selection=?",
                (game_id, market, selection),
            )
            if existing and int(existing.get("is_manual") or 0):
                return False
        self._upsert(
            "market_lines",
            {
                "game_id": game_id, "market": market, "selection": selection,
                "line": line, "odds": odds, "odds_input": odds_input,
                "source": source, "bookmaker": bookmaker,
                "is_manual": int(source == "manual"),
                "updated_at": now_iso(),
                "captured_at_utc": _utc_now(),
            },
            ["game_id", "market", "selection"],
        )
        # Save to history for line movement tracking
        if line is not None or odds is not None:
            self.execute(
                "INSERT INTO market_lines_history (game_id, market, selection, line, odds, odds_input, "
                "source, bookmaker, is_manual, snapshot_ts, snapshot_date) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    game_id, market, selection, line, odds, odds_input,
                    source, bookmaker, int(source == "manual"),
                    now_iso(), date.today().isoformat()
                )
            )
        return True

    def freeze_market_lines(self, game_id: str) -> None:
        """Freeze all market lines for a game (pre-game snapshot)."""
        self.execute(
            "UPDATE market_lines SET frozen=1, frozen_at=? WHERE game_id=? AND frozen=0",
            (now_iso(), game_id),
        )

    def get_frozen_market_lines(self, game_id: str) -> Dict[str, Dict[str, Any]]:
        """Get frozen (pre-game) market lines for a game."""
        rows = self.query("SELECT * FROM market_lines WHERE game_id=? AND frozen=1", (game_id,))
        return {f"{r['market']}:{r['selection']}": r for r in rows}

    def get_market_lines(self, game_id: str) -> Dict[str, Dict[str, Any]]:
        rows = self.query("SELECT * FROM market_lines WHERE game_id=?", (game_id,))
        return {f"{r['market']}:{r['selection']}": r for r in rows}

    def get_market_lines_history(self, game_id: str) -> List[Dict[str, Any]]:
        """Get line movement history for a game."""
        return self.query(
            "SELECT * FROM market_lines_history WHERE game_id=? ORDER BY snapshot_ts",
            (game_id,)
        )

    def get_market_consensus(self, game_id: str) -> Dict[str, Dict[str, Any]]:
        """Calculate consensus lines across bookmakers."""
        rows = self.query(
            "SELECT market, selection, line, odds, bookmaker FROM market_lines "
            "WHERE game_id=? AND source!='manual'",
            (game_id,)
        )
        consensus: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            key = f"{row['market']}:{row['selection']}"
            if key not in consensus:
                consensus[key] = {"lines": [], "odds": [], "bookmakers": []}
            if row["line"] is not None:
                consensus[key]["lines"].append(float(row["line"]))
            if row["odds"] is not None:
                consensus[key]["odds"].append(float(row["odds"]))
            if row["bookmaker"]:
                consensus[key]["bookmakers"].append(row["bookmaker"])
        
        # Calculate averages
        result = {}
        for key, data in consensus.items():
            if data["lines"]:
                result[key] = {
                    "consensus_line": round(sum(data["lines"]) / len(data["lines"]), 2),
                    "line_count": len(data["lines"]),
                    "line_range": [min(data["lines"]), max(data["lines"])],
                    "consensus_odds": round(sum(data["odds"]) / len(data["odds"]), 3) if data["odds"] else None,
                    "bookmakers": list(set(data["bookmakers"])),
                }
            elif data["odds"]:
                result[key] = {
                    "consensus_line": None,
                    "line_count": 0,
                    "line_range": None,
                    "consensus_odds": round(sum(data["odds"]) / len(data["odds"]), 3),
                    "bookmakers": list(set(data["bookmakers"])),
                }
        return result

    def save_market_lines_bulk(self, game_id: str, lines: Dict[str, Dict[str, Any]]) -> None:
        for key, val in lines.items():
            market, _, selection = key.partition(":")
            self.save_market_line(
                game_id, market, selection, val.get("line"), val.get("odds"),
                val.get("odds_input"),
            )

    # ----------------------------------------------------------- model weights
    def next_weight_version(self) -> int:
        row = self.query_one("SELECT MAX(version) v FROM model_weights")
        return int((row or {}).get("v") or 0) + 1

    def save_model_weights(self, weights: Dict[str, Any], metrics: Optional[Dict[str, Any]] = None,
                           notes: str = "", activate: bool = True) -> int:
        metrics = metrics or {}
        version = int(weights.get("version") or self.next_weight_version())
        if activate:
            self.execute("UPDATE model_weights SET is_active=0")
        data = {
            "version": version,
            "created_at": now_iso(),
            "season_weight": weights.get("season_weight"),
            "l10_weight": weights.get("l10_weight"),
            "home_court": weights.get("home_court"),
            "b2b_penalty": weights.get("b2b_penalty"),
            "rest_bonus": weights.get("rest_bonus"),
            "injury_factor": weights.get("injury_factor"),
            "pace_blend": weights.get("pace_blend"),
            "rating_shrink": weights.get("rating_shrink"),
            "margin_sd": weights.get("margin_sd"),
            "total_sd": weights.get("total_sd"),
            "team_total_sd": weights.get("team_total_sd"),
            "ff_weight": weights.get("ff_weight"),
            "mae_margin": metrics.get("mae_margin"),
            "mae_total": metrics.get("mae_total"),
            "brier_ml": metrics.get("brier_ml"),
            "acc_ml": metrics.get("acc_ml"),
            "acc_spread": metrics.get("acc_spread"),
            "acc_total": metrics.get("acc_total"),
            "acc_tt": metrics.get("acc_tt"),
            "n_games": metrics.get("n_games", metrics.get("n")),
            "is_active": int(bool(activate)),
            "notes": notes,
        }
        cols = list(data.keys())
        self.execute(
            "INSERT INTO model_weights (" + ",".join(cols) + ") VALUES ("
            + ",".join("?" for _ in cols) + ")",
            [data[c] for c in cols],
        )
        return version

    def get_active_weights(self) -> Dict[str, Any]:
        row = self.query_one("SELECT * FROM model_weights WHERE is_active=1 ORDER BY version DESC LIMIT 1")
        weights = dict(DEFAULT_WEIGHTS)
        if row:
            for key in DEFAULT_WEIGHTS:
                if row.get(key) is not None:
                    weights[key] = float(row[key])
            weights["version"] = int(row["version"])
        else:
            weights["version"] = 0
        return weights

    def get_weight_history(self, limit: int = 50) -> List[Dict[str, Any]]:
        return self.query("SELECT * FROM model_weights ORDER BY version DESC LIMIT ?", (limit,))

    def activate_weight(self, version: int) -> None:
        self.execute("UPDATE model_weights SET is_active=0")
        self.execute("UPDATE model_weights SET is_active=1 WHERE version=?", (int(version),))

    # --------------------------------------------------------- training samples
    def save_training_sample(self, sample: Dict[str, Any]) -> None:
        self._upsert(
            "training_samples",
            {
                "game_id": str(sample.get("game_id")),
                "game_date": sample.get("game_date"),
                "features_json": _json_dumps(sample.get("features") or {}),
                "actual_margin": sample.get("actual_margin"),
                "actual_total": sample.get("actual_total"),
                "actual_home_score": sample.get("actual_home_score"),
                "actual_away_score": sample.get("actual_away_score"),
                "source": sample.get("source") or "settled",
                "created_at": now_iso(),
            },
            ["game_id"],
        )

    def get_training_samples(self, limit: int = 2000) -> List[Dict[str, Any]]:
        rows = self.query(
            "SELECT * FROM training_samples WHERE actual_margin IS NOT NULL "
            "ORDER BY game_date ASC LIMIT ?",
            (limit,),
        )
        for row in rows:
            row["features"] = _json_loads(row.get("features_json"), {})
        return rows

    def count_training_samples(self) -> int:
        row = self.query_one("SELECT COUNT(*) c FROM training_samples WHERE actual_margin IS NOT NULL")
        return int((row or {}).get("c") or 0)

    # ----------------------------------------------------------------- parlays
    def save_parlay(self, legs: List[Dict[str, Any]], odds: float, prob: float,
                    ev: float, stake: float, notes: str = "") -> int:
        return self.execute(
            "INSERT INTO parlays (created_at, legs_json, odds, prob, ev, stake, status, notes) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (now_iso(), _json_dumps(legs), odds, prob, ev, stake, "open", notes),
        )

    def get_parlays(self, limit: int = 50) -> List[Dict[str, Any]]:
        rows = self.query("SELECT * FROM parlays ORDER BY id DESC LIMIT ?", (limit,))
        for row in rows:
            row["legs"] = _json_loads(row.get("legs_json"), [])
        return rows

    # ------------------------------------------------------------ meta/settings
    def set_meta(self, key: str, value: Any) -> None:
        self._upsert("settings_meta", {"key": key, "value": _json_dumps(value)}, ["key"])

    def get_meta(self, key: str, default: Any = None) -> Any:
        row = self.query_one("SELECT value FROM settings_meta WHERE key=?", (key,))
        return _json_loads(row["value"], default) if row else default

    # ------------------------------------------------------------- performance
    def get_performance_summary(self) -> Dict[str, Any]:
        row = self.query_one(
            "SELECT COUNT(*) n, AVG(ABS(err_margin)) mae_margin, AVG(ABS(err_total)) mae_total, "
            "AVG(brier_ml) brier_ml, AVG(CASE WHEN res_ml IS NOT NULL AND res_ml>=0 THEN res_ml END) acc_ml, "
            "AVG(CASE WHEN spread_line IS NOT NULL AND res_spread IS NOT NULL AND res_spread>=0 "
            "THEN res_spread END) acc_spread, "
            "AVG(CASE WHEN total_line IS NOT NULL AND res_total IS NOT NULL AND res_total>=0 "
            "THEN res_total END) acc_total, "
            "1.0 * (SUM(CASE WHEN home_tt_line IS NOT NULL AND res_home_tt IS NOT NULL "
            "AND res_home_tt>=0 THEN res_home_tt ELSE 0 END) + "
            " SUM(CASE WHEN away_tt_line IS NOT NULL AND res_away_tt IS NOT NULL "
            "AND res_away_tt>=0 THEN res_away_tt ELSE 0 END)) / "
            "NULLIF(SUM(CASE WHEN home_tt_line IS NOT NULL AND res_home_tt IS NOT NULL "
            "AND res_home_tt>=0 THEN 1 ELSE 0 END) + "
            " SUM(CASE WHEN away_tt_line IS NOT NULL AND res_away_tt IS NOT NULL "
            "AND res_away_tt>=0 THEN 1 ELSE 0 END), 0) acc_tt "
            "FROM predictions WHERE settled=1"
        ) or {}
        out = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in row.items()}
        out["n_games"] = int(out.get("n") or 0)
        return out

    def get_market_performance(self, days: Optional[int] = None) -> List[Dict[str, Any]]:
        date_filter = ""
        params: Sequence[Any] = ()
        if days is not None:
            cutoff = (date.today() - timedelta(days=max(1, days) - 1)).isoformat()
            date_filter = " AND g.game_date>=?"
            params = (cutoff,)
        return self.query(
            "SELECT g.game_id, g.game_date, g.start_time, g.home_abbr, g.away_abbr, "
            "g.home_score, g.away_score, p.settled_at, "
            "p.home_pts, p.away_pts, p.exp_margin, p.exp_total, "
            "p.actual_margin, p.actual_total, p.res_ml, "
            "CASE WHEN p.spread_line IS NOT NULL THEN p.res_spread END res_spread, "
            "CASE WHEN p.total_line IS NOT NULL THEN p.res_total END res_total, "
            "CASE WHEN p.home_tt_line IS NOT NULL THEN p.res_home_tt END res_home_tt, "
            "CASE WHEN p.away_tt_line IS NOT NULL THEN p.res_away_tt END res_away_tt, "
            "p.brier_ml, p.err_margin, p.err_total, "
            "p.model_version, p.prob_home_ml, p.prob_away_ml, "
            "p.prob_home_spread, p.prob_away_spread, p.prob_over, p.prob_under, "
            "p.prob_home_tt_over, p.prob_home_tt_under, "
            "p.prob_away_tt_over, p.prob_away_tt_under, "
            "p.spread_line, p.total_line, p.home_tt_line, p.away_tt_line, "
            "p.odds_json, p.ev_json "
            "FROM predictions p JOIN games g ON g.game_id=p.game_id "
            "WHERE p.settled=1" + date_filter
            + " ORDER BY g.game_date DESC, g.start_time DESC LIMIT 500",
            params,
        )

    # ----------------------------------------------------------------- AI explanations cache
    def get_ai_explanation_cache(self, game_id: str) -> Optional[Dict[str, Any]]:
        row = self.query_one(
            "SELECT game_id, cache_key, explanation, model, created_at, updated_at "
            "FROM ai_explanations_cache WHERE game_id=?",
            (game_id,)
        )
        return row

    def save_ai_explanation_cache(
        self, game_id: str, cache_key: str, explanation: str, model: str
    ) -> None:
        now = now_iso()
        self._upsert(
            "ai_explanations_cache",
            {
                "game_id": game_id,
                "cache_key": cache_key,
                "explanation": explanation,
                "model": model,
                "created_at": now,
                "updated_at": now,
            },
            ["game_id"],
            ["cache_key", "explanation", "model", "updated_at"],
        )

    def _table_counts(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        tabs = [
            r["name"] for r in self.query(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%'"
            )
        ]
        for t in tabs:
            try:
                out[t] = int(self.query_one("SELECT COUNT(*) c FROM %s" % t)["c"])
            except Exception:
                out[t] = -1
        return out

    def backup_live(self, dest_path: Optional[Path] = None,
                    pages_per_step: int = 100) -> str:
        """
        Respaldo seguro en vivo de la BD WAL usando sqlite3.Connection.backup()
        por lotes pequeños (con breve pausa), validando integridad, claves foráneas
        y conteo de filas de tablas clave antes de promover con reemplazo atómico.
        """
        import os
        import time

        dest = Path(dest_path) if dest_path else self.path.with_name(
            self.path.name + ".bak_live"
        )
        tmp = dest.with_name(dest.name + ".tmp")
        src_counts = self._table_counts()

        dst = sqlite3.connect(str(tmp))
        try:
            # Copia por lotes (pages) con pausa breve entre pasos.
            self._conn.backup(dst, pages=max(1, int(pages_per_step)), sleep=0.05)
            dst.commit()

            ic = dst.execute("PRAGMA integrity_check").fetchone()[0]
            fk = dst.execute("PRAGMA foreign_key_check").fetchall()
            if str(ic).lower() != "ok":
                raise RuntimeError("integrity_check falló: %s" % ic)
            if fk:
                raise RuntimeError("foreign_key_check encontró %d violaciones" % len(fk))

            dst_counts: Dict[str, int] = {}
            for t in src_counts:
                try:
                    dst_counts[t] = int(
                        dst.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0]
                    )
                except Exception:
                    dst_counts[t] = -1
            key_tables = ["games", "predictions", "market_lines"]
            for t in key_tables:
                if src_counts.get(t) != dst_counts.get(t):
                    raise RuntimeError(
                        "conteo distinto en %s (%s vs %s)"
                        % (t, src_counts.get(t), dst_counts.get(t))
                    )
        finally:
            try:
                dst.close()
            except Exception:
                pass

        os.replace(str(tmp), str(dest))  # reemplazo atómico en disco local
        return str(dest)

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass


_DB: Optional[Database] = None
_DB_LOCK = threading.Lock()


def get_db() -> Database:
    global _DB
    with _DB_LOCK:
        if _DB is None:
            _DB = Database()
        return _DB


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "backup":
        db = get_db()
        out = db.backup_live()
        print("Respaldo WAL validado ->", out)
        db.close()
    elif len(sys.argv) > 1 and sys.argv[1] == "closing":
        db = get_db()
        res = db.capture_closing_for_scheduled()
        print("Cierre registrado:", res)
        db.close()
    else:
        db = get_db()
        print("Base de datos creada en", db.path)
        print("Pesos activos:", db.get_active_weights())
        print("Resumen:", db.get_performance_summary())
