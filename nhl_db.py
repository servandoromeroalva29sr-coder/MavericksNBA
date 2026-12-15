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
    goals_for_pg REAL,
    goals_against_pg REAL,
    save_pct REAL,
    shots_for_pg REAL,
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
    features_json TEXT
);
CREATE TABLE IF NOT EXISTS nhl_goalies (
    game_id TEXT NOT NULL,
    team_abbr TEXT NOT NULL,
    player_name TEXT DEFAULT '',
    confirmed INTEGER DEFAULT 0,
    save_pct REAL,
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
            " home_score, away_score, period, clock, venue, source, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(game_id) DO UPDATE SET game_date=excluded.game_date,"
            " start_time=excluded.start_time, home_abbr=excluded.home_abbr,"
            " away_abbr=excluded.away_abbr, home_team_id=excluded.home_team_id,"
            " away_team_id=excluded.away_team_id, home_name=excluded.home_name,"
            " away_name=excluded.away_name, status=excluded.status,"
            " status_detail=excluded.status_detail, home_score=COALESCE(excluded.home_score, nhl_games.home_score),"
            " away_score=COALESCE(excluded.away_score, nhl_games.away_score),"
            " period=excluded.period, clock=excluded.clock, venue=excluded.venue,"
            " source=excluded.source, updated_at=excluded.updated_at",
            (
                str(g["game_id"]), "NHL", str(g.get("game_date") or ""), g.get("start_time"),
                str(g.get("home_abbr") or ""), str(g.get("away_abbr") or ""),
                str(g.get("home_team_id") or "") or None, str(g.get("away_team_id") or "") or None,
                str(g.get("home_name") or ""), str(g.get("away_name") or ""),
                str(g.get("status") or "Scheduled"), str(g.get("status_detail") or ""),
                g.get("home_score"), g.get("away_score"), g.get("period"), g.get("clock"),
                str(g.get("venue") or ""), str(g.get("source") or "espn-nhl"), now,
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
            "INSERT INTO nhl_team_stats(team_abbr, as_of_date, season, gp, wins, losses,"
            " goals_for_pg, goals_against_pg, save_pct, shots_for_pg, source, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(team_abbr, as_of_date) DO UPDATE SET season=excluded.season,"
            " gp=excluded.gp, wins=excluded.wins, losses=excluded.losses,"
            " goals_for_pg=excluded.goals_for_pg, goals_against_pg=excluded.goals_against_pg,"
            " save_pct=excluded.save_pct, shots_for_pg=excluded.shots_for_pg,"
            " source=excluded.source, updated_at=excluded.updated_at",
            (
                str(s["team_abbr"]), str(s.get("as_of_date") or ""), str(s.get("season") or ""),
                s.get("gp"), s.get("wins"), s.get("losses"), s.get("goals_for_pg"),
                s.get("goals_against_pg"), s.get("save_pct"), s.get("shots_for_pg"),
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
        " prob_away_puck, prob_over, prob_under, spread_line, total_line, odds_json, features_json)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(game_id) DO UPDATE SET updated_at=excluded.updated_at,"
        " exp_home_goals=excluded.exp_home_goals, exp_away_goals=excluded.exp_away_goals,"
        " exp_total=excluded.exp_total, exp_diff=excluded.exp_diff,"
        " prob_home_ml=excluded.prob_home_ml, prob_away_ml=excluded.prob_away_ml,"
        " prob_home_puck=excluded.prob_home_puck, prob_away_puck=excluded.prob_away_puck,"
        " prob_over=excluded.prob_over, prob_under=excluded.prob_under,"
        " spread_line=excluded.spread_line, total_line=excluded.total_line,"
        " odds_json=excluded.odds_json, features_json=excluded.features_json",
        (
            str(pred["game_id"]), "NHL", now, now, pred.get("exp_home_goals"),
            pred.get("exp_away_goals"), pred.get("exp_total"), pred.get("exp_diff"),
            pred.get("prob_home_ml"), pred.get("prob_away_ml"), pred.get("prob_home_puck"),
            pred.get("prob_away_puck"), pred.get("prob_over"), pred.get("prob_under"),
            pred.get("spread_line"), pred.get("total_line"),
            _json.dumps(pred.get("odds") or {}),
            _json.dumps(pred.get("features") or {}),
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
        "INSERT INTO nhl_goalies(game_id, team_abbr, player_name, confirmed, save_pct, updated_at)"
        " VALUES (?,?,?,?,?,?)"
        " ON CONFLICT(game_id, team_abbr) DO UPDATE SET player_name=excluded.player_name,"
        " confirmed=excluded.confirmed, save_pct=excluded.save_pct, updated_at=excluded.updated_at",
        (
            str(game_id), str(team_abbr or "").upper(), str(goalie.get("name") or ""),
            1 if goalie.get("confirmed") else 0, goalie.get("save_pct"), _now_iso(),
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
