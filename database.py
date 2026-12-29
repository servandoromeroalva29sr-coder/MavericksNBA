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
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence
from urllib.parse import urljoin

try:
    import requests
    _REQUESTS_AVAILABLE = True
except Exception:
    _REQUESTS_AVAILABLE = False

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
    threep_ar        REAL,
    opp_threep_ar    REAL,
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
    start_time_utc TEXT,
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
CREATE INDEX IF NOT EXISTS idx_games_date_status ON games(game_date, status);
CREATE INDEX IF NOT EXISTS idx_games_date_home_away ON games(game_date, home_abbr, away_abbr);
CREATE INDEX IF NOT EXISTS idx_games_status_date ON games(status, game_date);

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
    snapshot_ts  TEXT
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
    closing_spread     REAL,
    closing_total      REAL,
    closing_ml_home    REAL,
    closing_ml_away    REAL,
    clv_spread         REAL,
    clv_total          REAL,
    clv_ml             REAL,
    clv_spread_pct     REAL,
    clv_total_pct      REAL,
    clv_ml_pct         REAL,
    clv_spread_fair_prob REAL,
    clv_total_fair_prob REAL,
    clv_ml_fair_prob   REAL,
    clv_spread_beat    INTEGER,
    clv_total_beat     INTEGER,
    clv_ml_beat        INTEGER,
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
    log_loss           REAL,
    err_margin         REAL,
    err_total          REAL,
    settled_at         TEXT,
    notes              TEXT
);
CREATE INDEX IF NOT EXISTS idx_pred_settled ON predictions(settled);
CREATE INDEX IF NOT EXISTS idx_predictions_game_id ON predictions(game_id);
CREATE INDEX IF NOT EXISTS idx_predictions_game_settled ON predictions(game_id, settled);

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
    updated_at TEXT,
    is_opening INTEGER DEFAULT 0,
    is_closing INTEGER DEFAULT 0,
    is_frozen INTEGER DEFAULT 0,
    frozen INTEGER DEFAULT 0,
    frozen_at TEXT,
    PRIMARY KEY(game_id, market, selection)
);
CREATE INDEX IF NOT EXISTS idx_market_lines_game_market ON market_lines(game_id, market);
CREATE INDEX IF NOT EXISTS idx_market_lines_game_selection ON market_lines(game_id, market, selection);

CREATE TABLE IF NOT EXISTS market_lines_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id TEXT NOT NULL,
    market TEXT NOT NULL,
    selection TEXT NOT NULL,
    line REAL,
    odds REAL,
    odds_input TEXT,
    source TEXT,
    bookmaker TEXT,
    is_manual INTEGER DEFAULT 0,
    snapshot_ts TEXT NOT NULL,
    snapshot_date TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_market_lines_history_game
    ON market_lines_history(game_id, snapshot_ts);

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

CREATE TABLE IF NOT EXISTS daily_top3 (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    game_date   TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    picks_json  TEXT NOT NULL,
    UNIQUE(game_date)
);

CREATE TABLE IF NOT EXISTS daily_parlay (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    game_date   TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    parley_3_json  TEXT NOT NULL,
    parley_6_json  TEXT NOT NULL,
    UNIQUE(game_date)
);

CREATE TABLE IF NOT EXISTS settings_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS ruleset_versions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    version      INTEGER NOT NULL,
    created_at   TEXT NOT NULL,
    is_active    INTEGER DEFAULT 0,
    config_json  TEXT NOT NULL,
    notes        TEXT,
    UNIQUE(version)
);

CREATE TABLE IF NOT EXISTS shadow_runs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at   TEXT NOT NULL,
    game_id      TEXT NOT NULL,
    game_date    TEXT,
    ruleset_version INTEGER,
    mode         TEXT DEFAULT 'shadow',
    current_json TEXT,
    shadow_json  TEXT,
    diff_json    TEXT,
    lines_json   TEXT,
    notes        TEXT
);
CREATE INDEX IF NOT EXISTS idx_shadow_date ON shadow_runs(game_date);
CREATE INDEX IF NOT EXISTS idx_shadow_game ON shadow_runs(game_id);
"""


def _json_dumps(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return "{}"


def _json_loads(value: Any, default: Any = None) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except Exception:
        return default


class Database:
    def __init__(self, path: Path = DB_PATH):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()
        self._migrate()

    def _migrate(self) -> None:
        """Migraciones ligeras para bases de datos creadas por versiones previas."""
        migrations = {
            "predictions": {
                "log_loss": "REAL",
                "closing_spread": "REAL", "closing_total": "REAL",
                "closing_ml_home": "REAL", "closing_ml_away": "REAL",
                "clv_spread": "REAL", "clv_total": "REAL", "clv_ml": "REAL",
                "clv_spread_pct": "REAL", "clv_total_pct": "REAL", "clv_ml_pct": "REAL",
                "clv_spread_fair_prob": "REAL", "clv_total_fair_prob": "REAL",
                "clv_ml_fair_prob": "REAL",
                "clv_spread_beat": "INTEGER", "clv_total_beat": "INTEGER",
                "clv_ml_beat": "INTEGER",
                "kelly_spread_stake": "REAL", "kelly_spread_ev": "REAL",
                "kelly_total_stake": "REAL", "kelly_total_ev": "REAL",
                "kelly_ml_stake": "REAL", "kelly_ml_ev": "REAL",
                "is_frozen": "INTEGER DEFAULT 0",
                "frozen_source": "TEXT",
                "frozen_at": "TEXT",
            },
            "team_stats": {"threep_ar": "REAL", "opp_threep_ar": "REAL"},
            "model_weights": {"rating_shrink": "REAL"},
            "games": {
                "period": "INTEGER",
                "clock": "TEXT",
                "finalized_at": "TEXT",
                "status_detail": "TEXT",
                "live_summary": "TEXT",
                "live_plays_json": "TEXT",
                "period_scores_json": "TEXT",
                "source_game_id": "TEXT",
                "start_time_utc": "TEXT",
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
                "is_opening": "INTEGER DEFAULT 0",
                "is_closing": "INTEGER DEFAULT 0",
                "is_frozen": "INTEGER DEFAULT 0",
                "frozen": "INTEGER DEFAULT 0",
                "frozen_at": "TEXT",
            },
        }
        for table, columns in migrations.items():
            existing = {row["name"] for row in self.query(f"PRAGMA table_info({table})")}
            for name, declaration in columns.items():
                if name not in existing:
                    self.execute(
                        f"ALTER TABLE {table} ADD COLUMN {name} {declaration}"
                    )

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
                "threep_ar", "opp_threep_ar",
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
            row = self.query_one(
                "SELECT * FROM team_stats WHERE team_abbr=? AND as_of_date<=? "
                "ORDER BY as_of_date DESC LIMIT 1",
                (abbr, as_of_date),
            )
        else:
            row = self.query_one(
                "SELECT * FROM team_stats WHERE team_abbr=? ORDER BY as_of_date DESC LIMIT 1",
                (abbr,),
            )
        return row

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
            existing = self.query_one("SELECT * FROM games WHERE game_id=?", (game_id,))
            status = g.get("status") or (existing or {}).get("status") or "Scheduled"
            if existing:
                status_rank = {"scheduled": 0, "pre": 0, "in progress": 1, "final": 2}
                old_rank = status_rank.get(str(existing.get("status") or "").lower(), 0)
                new_rank = status_rank.get(str(status).lower(), 0)
                if new_rank < old_rank:
                    status = existing.get("status")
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
                "start_time_utc": g.get("start_time_utc") or (existing or {}).get("start_time_utc"),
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
            self._upsert("games", row, ["game_id"])
            count += 1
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

    def save_game_boxscore(self, game_id: str, boxscore: Dict[str, Any]) -> None:
        """Guarda el boxscore de equipo (forma cruda ESPN teams/statistics)
        en la columna existente boxscore_json. Sin migracion nueva."""
        self.execute(
            "UPDATE games SET boxscore_json=?, updated_at=? WHERE game_id=?",
            (_json_dumps(boxscore), now_iso(), str(game_id)),
        )

    def get_team_game_history(self, team_abbr: str, before_date: Optional[str] = None,
                              limit: int = 82) -> List[Dict[str, Any]]:
        """Partidos finalizados previos a una fecha (mas recientes primero),
        con boxscore/periodos decodificados. Base de splits reales as-of."""
        abbr = normalize_abbr(team_abbr)
        if before_date:
            rows = self.query(
                "SELECT * FROM games WHERE (home_abbr=? OR away_abbr=?) "
                "AND lower(status)='final' AND game_date<? "
                "ORDER BY game_date DESC, start_time DESC LIMIT ?",
                (abbr, abbr, str(before_date), int(limit)),
            )
        else:
            rows = self.query(
                "SELECT * FROM games WHERE (home_abbr=? OR away_abbr=?) "
                "AND lower(status)='final' "
                "ORDER BY game_date DESC, start_time DESC LIMIT ?",
                (abbr, abbr, int(limit)),
            )
        return self._decode_game_rows(rows)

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
        row = self.query_one(
            "SELECT MAX(game_date) d FROM games WHERE game_date<? AND status='Final' "
            "AND (home_abbr=? OR away_abbr=?)",
            (before_date, normalize_abbr(team_abbr), normalize_abbr(team_abbr)),
        )
        return row.get("d") if row else None

    def get_h2h(self, team_a: str, team_b: str, before_date: str) -> Dict[str, Any]:
        from config import normalize_abbr
        a = normalize_abbr(team_a)
        b = normalize_abbr(team_b)
        
        rows = self.query(
            "SELECT * FROM games WHERE game_date<? AND status='Final' "
            "AND ((home_abbr=? AND away_abbr=?) OR (home_abbr=? AND away_abbr=?)) "
            "ORDER BY game_date DESC LIMIT 10",
            (before_date, a, b, b, a),
        )
        return {"games": rows}

    def get_team_recent_games(self, team_abbr: str, before_date: str, limit: int = 10) -> List[Dict[str, Any]]:
        from config import normalize_abbr
        abbr = normalize_abbr(team_abbr)
        rows = self.query(
            "SELECT * FROM games WHERE game_date<? AND status='Final' "
            "AND (home_abbr=? OR away_abbr=?) "
            "ORDER BY game_date DESC LIMIT ?",
            (before_date, abbr, abbr, limit),
        )
        return rows

    def get_team_records(self, team_abbr: str, before_date: str) -> Dict[str, Any]:
        from config import normalize_abbr
        abbr = normalize_abbr(team_abbr)
        rows = self.query(
            "SELECT home_abbr, away_abbr, home_score, away_score FROM games "
            "WHERE game_date<? AND status='Final' AND (home_abbr=? OR away_abbr=?)",
            (before_date, abbr, abbr),
        )
        wins = losses = 0
        for r in rows:
            if r["home_abbr"] == abbr:
                if r["home_score"] is not None and r["away_score"] is not None:
                    if r["home_score"] > r["away_score"]:
                        wins += 1
                    else:
                        losses += 1
            else:
                if r["home_score"] is not None and r["away_score"] is not None:
                    if r["away_score"] > r["home_score"]:
                        wins += 1
                    else:
                        losses += 1
        return {"wins": wins, "losses": losses, "games": wins + losses}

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
        ts = now_iso()
        enriched: List[Dict[str, Any]] = []
        with self.cursor() as cur:
            for rec in records:
                name = (rec.get("player_name") or "").strip()
                team = normalize_abbr(rec.get("team_abbr") or "")
                if not name or not team:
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
                    "source, snapshot_date, snapshot_ts) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        gid, team, name, status, prev_status,
                        rec.get("reason") or "", changed,
                        int(bool(rec.get("is_key_player"))), impact,
                        float(rec.get("off_impact_pts") or 0.0),
                        float(rec.get("def_impact_pts") or 0.0),
                        _json_dumps(rec.get("player_context") or {}),
                        int(bool(rec.get("manual"))), rec.get("source") or source,
                        snapshot_date, ts,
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
            " FROM injuries_log WHERE game_id=?"
            ") WHERE rn=1 ORDER BY team_abbr, "
            "CASE status WHEN 'out' THEN 0 WHEN 'doubtful' THEN 1 WHEN 'questionable' THEN 2 ELSE 3 END,"
            " impact_pts DESC",
            (game_id,),
        )
        return self._decode_injury_rows(rows)

    def get_team_injuries_latest(self, team_abbr: str) -> List[Dict[str, Any]]:
        rows = self.query(
            "SELECT * FROM ("
            " SELECT *, ROW_NUMBER() OVER (PARTITION BY player_name ORDER BY snapshot_ts DESC, id DESC) rn"
            " FROM injuries_log WHERE team_abbr=?"
            ") WHERE rn=1 ORDER BY impact_pts DESC",
            (normalize_abbr(team_abbr),),
        )
        return self._decode_injury_rows(rows)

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
            "is_frozen": int(pred.get("is_frozen") or 0),
            "frozen_source": pred.get("frozen_source"),
            "frozen_at": pred.get("frozen_at"),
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
            row["is_frozen"] = int(row.get("is_frozen") or 0)
        return row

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
            row["odds"] = _json_loads(row.get("odds_json"), {})
            row["ev"] = _json_loads(row.get("ev_json"), {})
        return rows

    def mark_prediction_settled(self, game_id: str, results: Dict[str, Any]) -> None:
        self.execute(
            "UPDATE predictions SET settled=1, actual_home_score=?, actual_away_score=?, "
            "actual_margin=?, actual_total=?, res_ml=?, res_spread=?, res_total=?, "
            "res_home_tt=?, res_away_tt=?, brier_ml=?, err_margin=?, err_total=?, "
            "clv_spread=?, clv_total=?, clv_ml=?, clv_spread_pct=?, clv_total_pct=?, clv_ml_pct=?, "
            "clv_spread_fair_prob=?, clv_total_fair_prob=?, clv_ml_fair_prob=?, "
            "clv_spread_beat=?, clv_total_beat=?, clv_ml_beat=?, "
            "kelly_spread_stake=?, kelly_spread_ev=?, kelly_total_stake=?, kelly_total_ev=?, "
            "kelly_ml_stake=?, kelly_ml_ev=?, settled_at=? WHERE game_id=?",
            (
                results.get("actual_home_score"), results.get("actual_away_score"),
                results.get("actual_margin"), results.get("actual_total"),
                results.get("res_ml"), results.get("res_spread"), results.get("res_total"),
                results.get("res_home_tt"), results.get("res_away_tt"),
                results.get("brier_ml"), results.get("err_margin"), results.get("err_total"),
                results.get("clv_spread"), results.get("clv_total"), results.get("clv_ml"),
                results.get("clv_spread_pct"), results.get("clv_total_pct"), results.get("clv_ml_pct"),
                results.get("clv_spread_fair_prob"), results.get("clv_total_fair_prob"), results.get("clv_ml_fair_prob"),
                results.get("clv_spread_beat"), results.get("clv_total_beat"), results.get("clv_ml_beat"),
                results.get("kelly_spread_stake"), results.get("kelly_spread_ev"),
                results.get("kelly_total_stake"), results.get("kelly_total_ev"),
                results.get("kelly_ml_stake"), results.get("kelly_ml_ev"),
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
        rows = self.query(
            "SELECT p.*, g.game_date, g.home_abbr, g.away_abbr FROM predictions p JOIN games g ON g.game_id=p.game_id "
            "WHERE p.settled=1 AND g.game_date=? ORDER BY g.start_time",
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
                         respect_frozen: bool = False,
                         bookmaker: Optional[str] = None,
                         is_opening: bool = False,
                         is_closing: bool = False,
                         is_frozen: bool = False) -> bool:
        if respect_manual or respect_frozen:
            existing = self.query_one(
                "SELECT is_manual, frozen FROM market_lines WHERE game_id=? AND market=? AND selection=?",
                (game_id, market, selection),
            )
            if existing:
                if respect_manual and int(existing.get("is_manual") or 0):
                    return False
                if respect_frozen and int(existing.get("frozen") or 0):
                    return False
        now = now_iso()
        self._upsert(
            "market_lines",
            {
                "game_id": game_id, "market": market, "selection": selection,
                "line": line, "odds": odds, "odds_input": odds_input,
                "source": source, "bookmaker": bookmaker,
                "is_manual": int(source == "manual"),
                "is_opening": int(is_opening),
                "is_closing": int(is_closing),
                "is_frozen": int(is_frozen),
                "frozen": int(is_frozen),
                "frozen_at": now if is_frozen else None,
                "updated_at": now,
            },
            ["game_id", "market", "selection"],
        )
        return True

    def get_market_lines(self, game_id: str) -> Dict[str, Dict[str, Any]]:
        rows = self.query("SELECT * FROM market_lines WHERE game_id=?", (game_id,))
        return {f"{r['market']}:{r['selection']}": r for r in rows}

    def get_market_lines_history(self, game_id: str) -> List[Dict[str, Any]]:
        return self.query(
            "SELECT * FROM market_lines_history WHERE game_id=? ORDER BY snapshot_ts",
            (game_id,),
        )

    def get_market_consensus(self, game_id: str) -> Dict[str, Any]:
        rows = self.query(
            "SELECT market, selection, line, odds, COUNT(*) as count "
            "FROM market_lines_history WHERE game_id=? "
            "GROUP BY market, selection, line, odds "
            "HAVING count > 1",
            (game_id,),
        )
        return {f"{r['market']}:{r['selection']}": dict(r) for r in rows}

    def save_market_lines_bulk(self, game_id: str, lines: Dict[str, Dict[str, Any]]) -> None:
        for key, val in lines.items():
            market, _, selection = key.partition(":")
            self.save_market_line(
                game_id, market, selection, val.get("line"), val.get("odds"),
                val.get("odds_input"),
            )

    def capture_closing_for_scheduled(self) -> int:
        """Capture current lines as closing lines for scheduled games about to start.

        Guarda copias con seleccion *_closing (mismo patron que ESPN Core)
        y rellena predictions.closing_*: la version anterior guardaba la
        misma seleccion y buscaba sufijos *_closing sobre la linea
        original, por lo que nunca poblaba predictions.closing_*.
        Fuente marcada con sufijo +closing_capture (verificado en el
        instante de captura, ventana [tip_off - 30 min, tip_off] solo para
        partidos en estado previo, sin tocar is_frozen=1 ni odds_json/ev_json).
        """
        from datetime import datetime, timedelta, time as dtime
        from config import local_now
        now = local_now()
        soon = now + timedelta(minutes=30)
        past = now

        def _start_datetime(game_date: Any, start_time: Any):
            """Combina game_date + start_time en aware local; None si no parsea.

            start_time real en BD puede ser ISO completo ('2026-12-14T22:00')
            o solo-hora ('22:00', formato ESPN del scoreboard): en el segundo
            caso se combina con game_date (fallback: fecha local de hoy) y
            la zona de local_now(). Sin hora legible devuelve None y el
            partido queda fuera de la ventana (no se inventa tip-off).
            """
            raw = str(start_time or "").strip()
            if not raw or raw.upper() in ("TBD", "TBA", "NONE"):
                return None
            if "T" in raw or (len(raw) > 10 and raw[4:5] == "-"):
                try:
                    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                except ValueError:
                    return None
                return parsed if parsed.tzinfo else parsed.replace(tzinfo=now.tzinfo)
            # Solo-hora HH:MM[:SS]
            bits = raw.split(":")
            try:
                hh, mm = int(bits[0]), int(bits[1][:2])
                ss = int(bits[2][:2]) if len(bits) > 2 else 0
                d = datetime.fromisoformat(str(game_date or "")[:10]).date()
            except (TypeError, ValueError, IndexError):
                try:
                    d = now.date()
                except Exception:
                    return None
            try:
                return datetime.combine(d, dtime(hh, mm, ss), tzinfo=now.tzinfo)
            except ValueError:
                return None

        day_min = (now - timedelta(days=1)).date().isoformat()
        day_max = (now + timedelta(days=1)).date().isoformat()
        candidates = self.query(
            "SELECT game_id, game_date, start_time FROM games "
            "WHERE status IN ('Scheduled','Pre','Pregame') "
            "AND game_date BETWEEN ? AND ?",
            (day_min, day_max),
        )
        games = [
            g for g in candidates
            if (s := _start_datetime(g.get("game_date"), g.get("start_time"))) is not None
            and past <= s <= soon
        ]
        captured = 0
        for g in games:
            game_id = g["game_id"]
            lines = self.get_market_lines(game_id)

            closing_spread = None
            closing_total = None
            closing_ml_home = None
            closing_ml_away = None

            for key, line in list(lines.items()):
                if line.get("is_closing"):
                    continue  # Already captured
                market, _, selection = key.partition(":")
                if selection.endswith("_closing"):
                    continue
                closing_key = f"{market}:{selection}_closing"
                if closing_key in lines:
                    continue  # Ya existe copia de cierre para esta seleccion
                self.save_market_line(
                    game_id, market, f"{selection}_closing",
                    line.get("line"), line.get("odds"),
                    line.get("odds_input"),
                    source=f"{line.get('source') or 'espn_core'}+closing_capture",
                    bookmaker=line.get("bookmaker"),
                    is_closing=True,
                    respect_frozen=True,
                )
                captured += 1

                # Valores de cierre para predictions (selecciones planas)
                if market == "spread" and selection == "home":
                    closing_spread = line.get("line")
                elif market == "total" and selection in ("over", "under"):
                    closing_total = line.get("line")
                elif market == "ml" and selection == "home":
                    closing_ml_home = line.get("odds")
                elif market == "ml" and selection == "away":
                    closing_ml_away = line.get("odds")
            
            # Update prediction with closing lines (COALESCE: nunca sobrescribe
            # un cierre ya guardado con None; 0.0 se considera cierre válido).
            if any(v is not None for v in [closing_spread, closing_total, closing_ml_home, closing_ml_away]):
                self.execute(
                    "UPDATE predictions SET "
                    "closing_spread = COALESCE(?, closing_spread), "
                    "closing_total = COALESCE(?, closing_total), "
                    "closing_ml_home = COALESCE(?, closing_ml_home), "
                    "closing_ml_away = COALESCE(?, closing_ml_away) "
                    "WHERE game_id=?",
                    (closing_spread, closing_total, closing_ml_home, closing_ml_away, game_id),
                )
        return captured

    def freeze_market_lines(self, game_id: str) -> int:
        """Mark all market lines for a game as frozen (pre-game lock)."""
        lines = self.get_market_lines(game_id)
        frozen = 0
        for key, line in lines.items():
            if line.get("frozen"):
                continue  # Already frozen
            market, _, selection = key.partition(":")
            self.save_market_line(
                game_id, market, selection,
                line.get("line"), line.get("odds"),
                line.get("odds_input"),
                source=line.get("source", "espn_core"),
                bookmaker=line.get("bookmaker"),
                respect_frozen=True,
                is_frozen=True,
            )
            frozen += 1
        return frozen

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

    def get_parlays_by_date(self, game_date: str) -> List[Dict[str, Any]]:
        """Get parlays created on a specific date (or for games on that date)."""
        rows = self.query(
            "SELECT * FROM parlays WHERE date(created_at)=? ORDER BY id DESC",
            (game_date,),
        )
        for row in rows:
            row["legs"] = _json_loads(row.get("legs_json"), [])
        return rows

    def save_daily_top3(self, game_date: str, picks: List[Dict[str, Any]]) -> bool:
        """Save or update the daily Top 3 snapshot for a specific date."""
        try:
            self.execute(
                "INSERT OR REPLACE INTO daily_top3 (game_date, created_at, picks_json) "
                "VALUES (?, ?, ?)",
                (game_date, now_iso(), _json_dumps(picks)),
            )
            return True
        except Exception:
            return False

    def get_daily_top3(self, game_date: str) -> Optional[List[Dict[str, Any]]]:
        """Get the saved Top 3 snapshot for a specific date."""
        row = self.query_one(
            "SELECT picks_json FROM daily_top3 WHERE game_date=?",
            (game_date,),
        )
        if row:
            return _json_loads(row.get("picks_json"), [])
        return None

    def get_all_daily_top3(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Get all daily Top 3 snapshots, most recent first."""
        rows = self.query(
            "SELECT game_date, created_at, picks_json FROM daily_top3 ORDER BY game_date DESC LIMIT ?",
            (limit,),
        )
        for row in rows:
            row["picks"] = _json_loads(row.get("picks_json"), [])
        return rows

    def save_daily_parlay(self, game_date: str, parley_3: List[Dict[str, Any]], parley_6: List[Dict[str, Any]]) -> bool:
        """Save or update the daily Parley snapshot for a specific date."""
        try:
            self.execute(
                "INSERT OR REPLACE INTO daily_parlay (game_date, created_at, parley_3_json, parley_6_json) "
                "VALUES (?, ?, ?, ?)",
                (game_date, now_iso(), _json_dumps(parley_3), _json_dumps(parley_6)),
            )
            return True
        except Exception:
            return False

    def get_daily_parlay(self, game_date: str) -> Optional[Dict[str, Any]]:
        """Get the saved daily Parley snapshot for a specific date."""
        row = self.query_one(
            "SELECT parley_3_json, parley_6_json FROM daily_parlay WHERE game_date=?",
            (game_date,),
        )
        if row:
            return {
                "parley_3": _json_loads(row.get("parley_3_json"), []),
                "parley_6": _json_loads(row.get("parley_6_json"), []),
            }
        return None

    def get_all_daily_parlays(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Get all daily Parley snapshots, most recent first."""
        rows = self.query(
            "SELECT game_date, created_at, parley_3_json, parley_6_json FROM daily_parlay ORDER BY game_date DESC LIMIT ?",
            (limit,),
        )
        for row in rows:
            row["parley_3"] = _json_loads(row.get("parley_3_json"), [])
            row["parley_6"] = _json_loads(row.get("parley_6_json"), [])
        return rows

    def evaluate_parlay_legs(self, parlay_id: int) -> Dict[str, Any]:
        """Evaluate a parlay's legs against settled game results."""
        row = self.query_one("SELECT * FROM parlays WHERE id=?", (parlay_id,))
        if not row:
            return {"error": "Parlay not found"}
        
        legs = _json_loads(row.get("legs_json"), [])
        if not legs:
            return {"error": "No legs in parlay"}
        
        # Get game results for each leg's game
        game_ids = [str(leg.get("game_id")) for leg in legs if leg.get("game_id")]
        if not game_ids:
            return {"error": "No game_ids in legs"}
        
        placeholders = ",".join("?" * len(game_ids))
        games = self.query(
            f"SELECT game_id, home_abbr, away_abbr, home_score, away_score, status "
            f"FROM games WHERE game_id IN ({placeholders})",
            tuple(game_ids),
        )
        game_map = {str(g["game_id"]): g for g in games}
        
        # Evaluate each leg
        evaluated_legs = []
        hits = 0
        misses = 0
        pending = 0
        
        for leg in legs:
            game_id = str(leg.get("game_id"))
            game = game_map.get(game_id)
            market = leg.get("market")
            selection = leg.get("selection")
            label = leg.get("label")
            
            leg_result = {
                "game_id": game_id,
                "market": market,
                "selection": selection,
                "label": label,
                "prob": leg.get("prob"),
                "odds": leg.get("odds"),
                "result": "pending",
                "result_text": "PENDIENTE",
            }
            
            if game and game.get("status") == "Final":
                # Get the prediction result for this game and market
                pred = self.query_one(
                    "SELECT res_ml, res_spread, res_total, res_home_tt, res_away_tt "
                    "FROM predictions WHERE game_id=? AND settled=1",
                    (game_id,),
                )
                
                if pred:
                    leg_hit = False
                    if market == "ml":
                        sel = str(selection or "").lower()
                        if (sel == "home" and pred.get("res_ml") == 1) or \
                           (sel == "away" and pred.get("res_ml") == 0):
                            leg_hit = True
                    elif market == "spread":
                        sel = str(selection or "").lower()
                        if (sel == "home" and pred.get("res_spread") == 1) or \
                           (sel == "away" and pred.get("res_spread") == 0):
                            leg_hit = True
                    elif market == "total":
                        sel = str(selection or "").lower()
                        if (sel == "over" and pred.get("res_total") == 1) or \
                           (sel == "under" and pred.get("res_total") == 0):
                            leg_hit = True
                    elif market == "tt_home":
                        sel = str(selection or "").lower()
                        if (sel == "over" and pred.get("res_home_tt") == 1) or \
                           (sel == "under" and pred.get("res_home_tt") == 0):
                            leg_hit = True
                    elif market == "tt_away":
                        sel = str(selection or "").lower()
                        if (sel == "over" and pred.get("res_away_tt") == 1) or \
                           (sel == "under" and pred.get("res_away_tt") == 0):
                            leg_hit = True
                    
                    if leg_hit:
                        leg_result["result"] = "hit"
                        leg_result["result_text"] = "ACIERTO"
                        hits += 1
                    else:
                        leg_result["result"] = "miss"
                        leg_result["result_text"] = "FALLO"
                        misses += 1
                else:
                    leg_result["result"] = "no_prediction"
                    leg_result["result_text"] = "SIN PREDICCIÓN"
                    pending += 1
            else:
                leg_result["result"] = "pending"
                leg_result["result_text"] = "PENDIENTE"
                pending += 1
            
            evaluated_legs.append(leg_result)
        
        # Determine overall parlay result
        if pending > 0:
            overall_result = "pending"
            overall_text = "PENDIENTE"
        elif misses == 0:
            overall_result = "hit"
            overall_text = "ACIERTO (Parley completo)"
        else:
            overall_result = "miss"
            overall_text = "FALLO"
        
        return {
            "parlay_id": parlay_id,
            "created_at": row.get("created_at"),
            "odds": row.get("odds"),
            "prob": row.get("prob"),
            "ev": row.get("ev"),
            "stake": row.get("stake"),
            "payout": row.get("payout"),
            "overall_result": overall_result,
            "overall_text": overall_text,
            "legs": evaluated_legs,
            "summary": {
                "total_legs": len(evaluated_legs),
                "hits": hits,
                "misses": misses,
                "pending": pending,
            },
        }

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
            "AVG(CASE WHEN res_spread IS NOT NULL AND res_spread>=0 THEN res_spread END) acc_spread, "
            "AVG(CASE WHEN res_total IS NOT NULL AND res_total>=0 THEN res_total END) acc_total, "
            "1.0 * (SUM(CASE WHEN res_home_tt IS NOT NULL AND res_home_tt>=0 THEN res_home_tt ELSE 0 END) + "
            " SUM(CASE WHEN res_away_tt IS NOT NULL AND res_away_tt>=0 THEN res_away_tt ELSE 0 END)) / "
            "NULLIF(SUM(CASE WHEN res_home_tt IS NOT NULL AND res_home_tt>=0 THEN 1 ELSE 0 END) + "
            " SUM(CASE WHEN res_away_tt IS NOT NULL AND res_away_tt>=0 THEN 1 ELSE 0 END), 0) acc_tt "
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
            "SELECT p.*, g.game_date, g.home_abbr, g.away_abbr, g.home_score, g.away_score "
            "FROM predictions p JOIN games g ON g.game_id=p.game_id "
            "WHERE p.settled=1" + date_filter
            + " ORDER BY g.game_date DESC, g.start_time DESC LIMIT 500",
            params,
        )

    def save_ruleset(self, config: Dict[str, Any], notes: Optional[str] = None) -> int:
        """Guarda una versión de reglas/caps y la marca como activa (versionada)."""
        version = int(config.get("version") or 1)
        with self._lock:
            self._conn.execute("UPDATE ruleset_versions SET is_active=0")
            self._conn.execute(
                "INSERT INTO ruleset_versions (version, created_at, is_active, config_json, notes) "
                "VALUES (?,?,1,?,?) "
                "ON CONFLICT(version) DO UPDATE SET created_at=excluded.created_at, "
                "is_active=1, config_json=excluded.config_json, notes=excluded.notes",
                (
                    version,
                    datetime.now(timezone.utc).isoformat(),
                    _json_dumps(config),
                    notes,
                ),
            )
            self._conn.commit()
        return version

    def get_ruleset(self, version: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Devuelve la configuración de reglas activa o una versión concreta."""
        if version is None:
            row = self.query_one(
                "SELECT * FROM ruleset_versions WHERE is_active=1 ORDER BY version DESC LIMIT 1"
            )
        else:
            row = self.query_one(
                "SELECT * FROM ruleset_versions WHERE version=? ORDER BY version DESC LIMIT 1",
                (int(version),),
            )
        if not row:
            return None
        config = _json_loads(row.get("config_json"), {})
        if isinstance(config, dict):
            config.setdefault("version", row.get("version"))
        return config

    def log_shadow_run(self, record: Dict[str, Any]) -> int:
        """Registra una corrida en modo sombra (no altera picks FROZEN)."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO shadow_runs (created_at, game_id, game_date, ruleset_version, mode, "
                "current_json, shadow_json, diff_json, lines_json, notes) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    record.get("created_at") or datetime.now(timezone.utc).isoformat(),
                    str(record.get("game_id") or ""),
                    record.get("game_date"),
                    record.get("ruleset_version"),
                    record.get("mode") or "shadow",
                    _json_dumps(record.get("current")),
                    _json_dumps(record.get("shadow")),
                    _json_dumps(record.get("diff")),
                    _json_dumps(record.get("lines")),
                    record.get("notes"),
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_shadow_runs(
        self, game_date: Optional[str] = None, limit: int = 50
    ) -> List[Dict[str, Any]]:
        rows = self.query(
            "SELECT * FROM shadow_runs "
            + ("WHERE game_date=? " if game_date else "")
            + "ORDER BY id DESC LIMIT ?",
            (game_date, int(limit)) if game_date else (int(limit),),
        )
        for row in rows:
            row["current"] = _json_loads(row.get("current_json"), {})
            row["shadow"] = _json_loads(row.get("shadow_json"), {})
            row["diff"] = _json_loads(row.get("diff_json"), {})
            row["lines"] = _json_loads(row.get("lines_json"), {})
        return rows

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    @classmethod
    def readonly_adapter(cls, path: Path) -> "_ROAdapter":
        return _ROAdapter(path)


class _ROAdapter:
    """Adaptador de SOLO LECTURA (mode=ro + PRAGMA query_only = ON)
    para endpoints GET del servidor HTTP.
    Usa una conexión estática thread-safe con mode=ro + query_only=ON."""

    def __init__(self, path: Path):
        self._conn = sqlite3.connect(
            str(path),
            uri=True,
            timeout=30,
            check_same_thread=False,
            isolation_level=None,
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA query_only = ON;")
        self._conn.execute("PRAGMA busy_timeout = 5000;")
        # Huella de memoria baja para planes pequenos (Render Free 512 MB):
        # cache de paginas ~2 MB, sin mmap, temporales en disco.
        self._conn.execute("PRAGMA cache_size = -2000;")
        self._conn.execute("PRAGMA mmap_size = 0;")
        self._conn.execute("PRAGMA temp_store = FILE;")
        self._lock = threading.RLock()

    def query_one(self, sql: str, args=()) -> Optional[Dict[str, Any]]:
        with self._lock:
            cur = self._conn.cursor()
            try:
                cur.execute(sql, args)
                row = cur.fetchone()
                return dict(row) if row else None
            finally:
                cur.close()

    def query(self, sql: str, args=()) -> List[Dict[str, Any]]:
        with self._lock:
            cur = self._conn.cursor()
            try:
                cur.execute(sql, args)
                return [dict(r) for r in cur.fetchall()]
            finally:
                cur.close()

    def get_meta(self, key: str, default: Any = None):
        r = self.query_one("SELECT value FROM settings_meta WHERE key=?", (key,))
        return r["value"] if r else default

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

    def get_team_stats(self, team_abbr: str, as_of_date: Optional[str] = None) -> Optional[Dict[str, Any]]:
        from config import normalize_abbr
        abbr = normalize_abbr(team_abbr)
        if as_of_date:
            row = self.query_one(
                "SELECT * FROM team_stats WHERE team_abbr=? AND as_of_date<=? "
                "ORDER BY as_of_date DESC LIMIT 1",
                (abbr, as_of_date),
            )
        else:
            row = self.query_one(
                "SELECT * FROM team_stats WHERE team_abbr=? ORDER BY as_of_date DESC LIMIT 1",
                (abbr,),
            )
        return row

    def get_latest_injuries(self, game_id: str) -> List[Dict[str, Any]]:
        rows = self.query(
            "SELECT * FROM ("
            " SELECT *, ROW_NUMBER() OVER (PARTITION BY player_name ORDER BY snapshot_ts DESC, id DESC) rn"
            " FROM injuries_log WHERE game_id=?"
            ") WHERE rn=1 ORDER BY team_abbr, "
            "CASE status WHEN 'out' THEN 0 WHEN 'doubtful' THEN 1 WHEN 'questionable' THEN 2 ELSE 3 END,"
            " impact_pts DESC",
            (game_id,),
        )
        for row in rows:
            row["player_context"] = _json_loads(
                row.get("player_context_json"), {}
            )
        return rows

    def get_market_consensus(self, game_id: str) -> Dict[str, Any]:
        rows = self.query(
            "SELECT market, selection, line, odds, COUNT(*) as count "
            "FROM market_lines_history WHERE game_id=? "
            "GROUP BY market, selection, line, odds "
            "HAVING count > 1",
            (game_id,),
        )
        return {f"{r['market']}:{r['selection']}": dict(r) for r in rows}

    def get_market_lines_history(self, game_id: str) -> List[Dict[str, Any]]:
        return self.query(
            "SELECT * FROM market_lines_history WHERE game_id=? ORDER BY snapshot_ts",
            (game_id,),
        )

    def get_team_last_game_date(self, team_abbr: str, before_date: str) -> Optional[str]:
        from config import normalize_abbr
        row = self.query_one(
            "SELECT MAX(game_date) d FROM games WHERE game_date<? AND status='Final' "
            "AND (home_abbr=? OR away_abbr=?)",
            (before_date, normalize_abbr(team_abbr), normalize_abbr(team_abbr)),
        )
        return row.get("d") if row else None

    def get_h2h(self, team_a: str, team_b: str, before_date: str) -> Dict[str, Any]:
        from config import normalize_abbr
        a = normalize_abbr(team_a)
        b = normalize_abbr(team_b)
        rows = self.query(
            "SELECT * FROM games WHERE game_date<? AND status='Final' "
            "AND ((home_abbr=? AND away_abbr=?) OR (home_abbr=? AND away_abbr=?)) "
            "ORDER BY game_date DESC LIMIT 10",
            (before_date, a, b, b, a),
        )
        return {"games": rows}

    def get_team_recent_games(self, team_abbr: str, before_date: str, limit: int = 10) -> List[Dict[str, Any]]:
        from config import normalize_abbr
        abbr = normalize_abbr(team_abbr)
        return self.query(
            "SELECT * FROM games WHERE game_date<? AND status='Final' "
            "AND (home_abbr=? OR away_abbr=?) "
            "ORDER BY game_date DESC LIMIT ?",
            (before_date, abbr, abbr, limit),
        )

    def get_team_records(self, team_abbr: str, before_date: str) -> Dict[str, Any]:
        from config import normalize_abbr
        abbr = normalize_abbr(team_abbr)
        rows = self.query(
            "SELECT home_abbr, away_abbr, home_score, away_score FROM games "
            "WHERE game_date<? AND status='Final' AND (home_abbr=? OR away_abbr=?)",
            (before_date, abbr, abbr),
        )
        wins = losses = 0
        for r in rows:
            if r["home_abbr"] == abbr:
                if r["home_score"] is not None and r["away_score"] is not None:
                    if r["home_score"] > r["away_score"]:
                        wins += 1
                    else:
                        losses += 1
            else:
                if r["home_score"] is not None and r["away_score"] is not None:
                    if r["away_score"] > r["home_score"]:
                        wins += 1
                    else:
                        losses += 1
        return {"wins": wins, "losses": losses, "games": wins + losses}

    def upsert_prediction(self, pred: Dict[str, Any]) -> None:
        """No-op in read-only mode."""
        pass

    def get_market_lines(self, game_id: str) -> Dict[str, Dict[str, Any]]:
        return {
            f"{r['market']}:{r['selection']}": dict(r)
            for r in self.query(
                "SELECT market,selection,line,odds,odds_input,source,bookmaker,frozen,frozen_at,is_opening,is_closing,is_frozen FROM market_lines WHERE game_id=?",
                (game_id,),
            )
        }

    def get_prediction(self, game_id: str) -> Optional[Dict[str, Any]]:
        row = self.query_one("SELECT * FROM predictions WHERE game_id=?", (game_id,))
        if row:
            row["features"] = _json_loads(row.get("features_json"), {})
            row["odds"] = _json_loads(row.get("odds_json"), {})
            row["ev"] = _json_loads(row.get("ev_json"), {})
            row["is_frozen"] = int(row.get("is_frozen") or 0)
        return row

    def get_game(self, game_id: str) -> Optional[Dict[str, Any]]:
        row = self.query_one("SELECT * FROM games WHERE game_id=?", (game_id,))
        if row:
            row["period_scores"] = _json_loads(row.get("period_scores_json"), {})
            row["boxscore"] = _json_loads(row.get("boxscore_json"), {})
            row["live_plays"] = _json_loads(row.get("live_plays_json"), [])
            row["lineups"] = _json_loads(row.get("lineups_json"), {})
        return row

    def get_games(
        self,
        game_date: Optional[str] = None,
        days: int = 1,
    ) -> List[Dict[str, Any]]:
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
                "ORDER BY start_time, game_id",
                (game_date,),
            )
            return self._decode_game_rows(rows)
        return self._decode_game_rows(
            self.query("SELECT * FROM games ORDER BY game_date, start_time LIMIT 500")
        )

    @staticmethod
    def _decode_game_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        for row in rows:
            row["period_scores"] = _json_loads(row.get("period_scores_json"), {})
            row["boxscore"] = _json_loads(row.get("boxscore_json"), {})
            row["live_plays"] = _json_loads(row.get("live_plays_json"), [])
            row["lineups"] = _json_loads(row.get("lineups_json"), {})
        return rows

    def get_team_game_history(self, team_abbr: str, before_date: Optional[str] = None,
                              limit: int = 82) -> List[Dict[str, Any]]:
        abbr = normalize_abbr(team_abbr)
        if before_date:
            rows = self.query(
                "SELECT * FROM games WHERE (home_abbr=? OR away_abbr=?) "
                "AND lower(status)='final' AND game_date<? "
                "ORDER BY game_date DESC, start_time DESC LIMIT ?",
                (abbr, abbr, str(before_date), int(limit)),
            )
        else:
            rows = self.query(
                "SELECT * FROM games WHERE (home_abbr=? OR away_abbr=?) "
                "AND lower(status)='final' "
                "ORDER BY game_date DESC, start_time DESC LIMIT ?",
                (abbr, abbr, int(limit)),
            )
        return self._decode_game_rows(rows)

    def get_settled_predictions_for_date(self, game_date: str) -> List[Dict[str, Any]]:
        rows = self.query(
            "SELECT p.*, g.game_date, g.home_abbr, g.away_abbr FROM predictions p JOIN games g ON g.game_id=p.game_id "
            "WHERE p.settled=1 AND g.game_date=? ORDER BY g.start_time",
            (game_date,),
        )
        for row in rows:
            row["features"] = _json_loads(row.get("features_json"), {})
        return rows

    def close(self):
        try:
            self._conn.close()
        except Exception:
            pass


class TursoDatabase:
    """
    Turso database adapter with HTTP API.
    Provides the same interface as Database class but uses Turso's HTTP API.
    """
    def __init__(self):
        self.url = os.environ.get("TURSO_DATABASE_URL")
        self.token = os.environ.get("TURSO_AUTH_TOKEN")
        if not self.url or not self.token:
            raise ValueError("TURSO_DATABASE_URL and TURSO_AUTH_TOKEN must be set")
        
        # Convert libsql:// to https:// for HTTP API
        if self.url.startswith("libsql://"):
            self.url = "https://" + self.url[9:]
        
        # Ensure URL ends with /v2/pipeline for batch queries
        self.api_url = urljoin(self.url.rstrip("/") + "/", "v2/pipeline")
        self.headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json"
        }
        self._lock = threading.RLock()
        # Initialize schema
        self._init_schema()

    def _execute_batch(self, requests: List[Dict]) -> List[Dict]:
        """Execute a batch of requests to Turso API."""
        payload = {"requests": requests}
        response = requests.post(self.api_url, headers=self.headers, json=payload, timeout=30)
        response.raise_for_status()
        return response.json().get("results", [])

    def _init_schema(self):
        """Initialize database schema via Turso API."""
        schema_requests = [
            {"type": "execute", "stmt": {"sql": stmt}}
            for stmt in SCHEMA.strip().split(";")
            if stmt.strip()
        ]
        if schema_requests:
            self._execute_batch(schema_requests)

    @contextmanager
    def cursor(self):
        """Compatibility context manager - yields a mock cursor."""
        yield MockCursor(self)

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        with self._lock:
            # Replace ? with actual values for Turso
            sql_with_params = sql
            for param in params:
                if isinstance(param, str):
                    param_str = f"'{param}'"
                elif param is None:
                    param_str = "NULL"
                else:
                    param_str = str(param)
                sql_with_params = sql_with_params.replace("?", param_str, 1)
            
            result = self._execute_batch([
                {"type": "execute", "stmt": {"sql": sql_with_params}}
            ])
            # For INSERT, return lastrowid (not directly available, return 1 for success)
            return 1

    def executemany(self, sql: str, rows: Iterable[Sequence[Any]]) -> None:
        with self._lock:
            requests = []
            for params in rows:
                sql_with_params = sql
                for param in params:
                    if isinstance(param, str):
                        param_str = f"'{param}'"
                    elif param is None:
                        param_str = "NULL"
                    else:
                        param_str = str(param)
                    sql_with_params = sql_with_params.replace("?", param_str, 1)
                requests.append({"type": "execute", "stmt": {"sql": sql_with_params}})
            self._execute_batch(requests)

    def query(self, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        with self._lock:
            sql_with_params = sql
            for param in params:
                if isinstance(param, str):
                    param_str = f"'{param}'"
                elif param is None:
                    param_str = "NULL"
                else:
                    param_str = str(param)
                sql_with_params = sql_with_params.replace("?", param_str, 1)
            
            result = self._execute_batch([
                {"type": "execute", "stmt": {"sql": sql_with_params}}
            ])
            if result and "rows" in result[0]:
                rows = result[0]["rows"]
                # Convert to list of dicts (assuming column names from first row if available)
                if "cols" in result[0]:
                    cols = result[0]["cols"]
                    return [dict(zip(cols, row)) for row in rows]
                return rows
            return []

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

    def close(self):
        pass  # No persistent connection for HTTP API


class MockCursor:
    """Mock cursor for compatibility with context manager."""
    def __init__(self, db: 'TursoDatabase'):
        self.db = db

    def execute(self, sql: str, params: Sequence[Any] = ()) -> 'MockCursor':
        self.db.execute(sql, params)
        return self

    def executemany(self, sql: str, rows: Iterable[Sequence[Any]]) -> 'MockCursor':
        self.db.executemany(sql, rows)
        return self

    def fetchall(self) -> List[Dict[str, Any]]:
        return []

    def fetchone(self) -> Optional[Dict[str, Any]]:
        return None

    def close(self):
        pass


_DB: Optional[Database] = None
_TURSO_DB: Optional[TursoDatabase] = None
_DB_LOCK = threading.Lock()


def get_db() -> Database:
    global _DB, _TURSO_DB
    use_turso = bool(os.environ.get("TURSO_DATABASE_URL") and os.environ.get("TURSO_AUTH_TOKEN"))
    
    if use_turso:
        with _DB_LOCK:
            if _TURSO_DB is None:
                _TURSO_DB = TursoDatabase()
            return _TURSO_DB
    
    with _DB_LOCK:
        if _DB is None:
            _DB = Database()
        return _DB


if __name__ == "__main__":
    db = get_db()
    print("Base de datos creada en", db.path)
    print("Pesos activos:", db.get_active_weights())
    print("Resumen:", db.get_performance_summary())
