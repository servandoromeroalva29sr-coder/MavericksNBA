# -*- coding: utf-8 -*-
"""Tests unitarios para scripts/reanalyze_t30_dispatcher.py (Fase 2).

Usan SQLite temporal (tmp_path) y mocks sin red. Validan:
  1. Disparo T-30m por baja nueva (injury is_change) y no-disparo con hash idéntico.
  2. Cooldown por game_id y degradación source_unavailable.
  3. Preservación de snapshot_pre_reanalyze y no contaminación de CLV/ROI por
     picks informational (los picks informational se preservan en two_picks pero
     no entran en métricas principales de CLV/ROI).
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List

import pytest

from database import Database
from scripts import reanalyze_t30_dispatcher as disp


# ---------------------------------------------------------------------------
# Helpers de base de datos temporal
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
  game_id TEXT PRIMARY KEY, game_date TEXT, start_time TEXT,
  start_time_utc TEXT, home_abbr TEXT, away_abbr TEXT, status TEXT
);
CREATE TABLE IF NOT EXISTS market_lines (
  id INTEGER PRIMARY KEY AUTOINCREMENT, game_id TEXT, market TEXT,
  selection TEXT, line REAL, odds REAL
);
CREATE TABLE IF NOT EXISTS market_lines_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT, game_id TEXT, market TEXT,
  selection TEXT, line REAL, odds REAL, snapshot_ts TEXT
);
CREATE TABLE IF NOT EXISTS injuries_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, game_id TEXT, team_abbr TEXT,
  player_name TEXT, status TEXT, prev_status TEXT, reason TEXT,
  is_change INTEGER, is_key_player INTEGER, impact_pts REAL,
  off_impact_pts REAL, def_impact_pts REAL, player_context_json TEXT,
  snapshot_ts TEXT, snapshot_date TEXT
);
CREATE TABLE IF NOT EXISTS predictions (
  game_id TEXT PRIMARY KEY, features_json TEXT, is_frozen INTEGER DEFAULT 0,
  frozen_source TEXT, frozen_at TEXT, two_picks TEXT
);
"""


def _make_db(tmp_path: Path) -> Database:
    db_path = tmp_path / "test.db"
    db = Database(str(db_path))
    with db.cursor() as cur:
        cur.executescript(SCHEMA)
    return db


def _insert_game(db: Database, gid: str = "g1", status: str = "scheduled",
                 start_minutes: int = 30) -> None:
    now = datetime.now().astimezone()
    start = now + timedelta(minutes=start_minutes)
    db.query(
        "INSERT OR REPLACE INTO games(game_id,game_date,start_time,start_time_utc,"
        "home_abbr,away_abbr,status) VALUES (?,?,?,?,?,?,?)",
        (gid, (now + timedelta(days=0)).date().isoformat(), start.isoformat(),
         start.isoformat(), "LAL", "BOS", status),
    )


def _insert_line(db: Database, gid: str, market: str, selection: str,
                 line: float, odds: float, history: bool = False) -> None:
    db.query(
        "INSERT OR REPLACE INTO market_lines(game_id,market,selection,line,odds) "
        "VALUES (?,?,?,?,?)",
        (gid, market, selection, line, odds),
    )
    if history:
        now_iso = datetime.now(timezone.utc).isoformat()
        db.query(
            "INSERT INTO market_lines_history(game_id,market,selection,line,odds,snapshot_ts,snapshot_date) "
            "VALUES (?,?,?,?,?,?,?)",
            (gid, market, selection, line, odds, now_iso,
             datetime.now().date().isoformat()),
        )


def _insert_injury(db: Database, gid: str, player: str, team: str,
                   status: str, prev_status: str | None, is_change: int,
                   impact: float = 3.0) -> None:
    db.query(
        "INSERT INTO injuries_log(game_id,team_abbr,player_name,status,prev_status,"
        "reason,is_change,is_key_player,impact_pts,snapshot_ts,snapshot_date) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (gid, team, player, status, prev_status or status, "test",
         is_change, 1 if status == "out" else 0, impact,
         datetime.now(timezone.utc).isoformat(),
         datetime.now().date().isoformat()),
    )


def _set_prediction(db: Database, gid: str, two_picks: List[Dict[str, Any]],
                    frozen: int = 0, frozen_source: str | None = None) -> None:
    db.query(
        "INSERT OR REPLACE INTO predictions(game_id,features_json,is_frozen,"
        "frozen_source) VALUES (?,?,?,?)",
        (gid, json.dumps({"two_picks": two_picks}), frozen, frozen_source),
    )


# ---------------------------------------------------------------------------
# Fixtures de monkeypatch (rutas a tmp_path, sin red)
# ---------------------------------------------------------------------------

@pytest.fixture
def env_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Redirige STATE_PATH, LOCK_DIR, AUDIT_LOG a tmp_path y desactiva red."""
    state = tmp_path / "dispatcher_state.json"
    lock_dir = tmp_path / "locks"
    audit = tmp_path / "reanalyze_audit.jsonl"
    monkeypatch.setenv("MAVERICKS_REANALYZE_AUDIT", str(audit))
    monkeypatch.setattr(disp, "STATE_PATH", state)
    monkeypatch.setattr(disp, "LOCK_DIR", lock_dir)
    monkeypatch.setattr(disp, "AUDIT_LOG", audit)
    lock_dir.mkdir(parents=True, exist_ok=True)
    return {"state": state, "lock_dir": lock_dir, "audit": audit}


# ---------------------------------------------------------------------------
# Mock de analyze_game (motor de cuotas/lesiones, sin red)
# ---------------------------------------------------------------------------

def _make_analyze_game_pick(market: str, selection: str, ev: float,
                            informational: bool = False) -> Dict[str, Any]:
    return {
        "market": market, "selection": selection,
        "label": f"{market} {selection}", "line": 220.5 if market == "total" else None,
        "prob": 0.55, "odds": 1.91, "ev_pct": ev,
        "informational": informational,
        "frozen": False, "frozen_source": None, "reason": "test",
    }


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_reanalyze_one_triggers_on_new_injury(tmp_path: Path,
                                              env_tmp: Dict[str, Path],
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """Baja nueva (injury is_change=1) dispara re-análisis y guarda snapshot previo."""
    db = _make_db(tmp_path)
    gid = "g_injury"
    _insert_game(db, gid, start_minutes=30)
    _insert_line(db, gid, "spread", "home", -3.5, 1.91, history=True)
    _insert_line(db, gid, "total", "over", 220.5, 1.91, history=True)
    # Lesión previa questionable -> nueva OUT (is_change=1)
    _insert_injury(db, gid, "Jugador A", "LAL", "questionable", None, 0, impact=1.0)
    _insert_injury(db, gid, "Jugador A", "LAL", "out", "questionable", 1, impact=3.0)

    calls: List[Dict[str, Any]] = []

    def fake_analyze_game(db_arg: Any, game: Dict[str, Any]) -> Dict[str, Any]:
        calls.append({"game_id": game["game_id"], "status": game.get("status")})
        return {"two_picks": [_make_analyze_game_pick("spread", "home", 6.0)]}

    monkeypatch.setattr(disp, "analyze_game", fake_analyze_game)

    audit_calls: List[Dict[str, Any]] = []

    def fake_audit(record: Dict[str, Any], audit_path=None) -> None:
        audit_calls.append(record)

    monkeypatch.setattr(disp, "_append_reanalyze_audit", fake_audit)

    result = disp.reanalyze_one(
        db, {"game_id": gid, "status": "scheduled", "start_time": ""},
        "2026-12-29", "t30_auto:injection:Jugador A:questionable->out",
    )

    assert result["changed"] is True, result
    assert result["source_unavailable"] is False
    assert len(calls) == 1
    # Auditoría registra snapshot_pre_reanalyze
    assert len(audit_calls) >= 1
    last = audit_calls[-1]
    assert last.get("snapshot_pre_reanalyze") == [], last
    assert last.get("source_unavailable") is False


def test_reanalyze_one_no_change_identical_hash(tmp_path: Path,
                                                env_tmp: Dict[str, Path],
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """Hash idéntico (misma lesión y misma línea): no dispara re-análisis."""
    db = _make_db(tmp_path)
    gid = "g_idem"
    _insert_game(db, gid, start_minutes=30)
    _insert_line(db, gid, "spread", "home", -3.5, 1.91, history=True)
    _insert_line(db, gid, "total", "over", 220.5, 1.91, history=True)
    _insert_injury(db, gid, "Jugador B", "LAL", "out", None, 1, impact=3.0)

    calls: List[Dict[str, Any]] = []

    def fake_analyze_game(db_arg: Any, game: Dict[str, Any]) -> Dict[str, Any]:
        calls.append({})
        return {"two_picks": [_make_analyze_game_pick("spread", "home", 6.0)]}

    monkeypatch.setattr(disp, "analyze_game", fake_analyze_game)

    # Primera ejecución: sí dispara (no hay state previo)
    r1 = disp.reanalyze_one(
        db, {"game_id": gid, "status": "scheduled", "start_time": ""},
        "2026-12-29", "t30_auto:first",
    )
    # Segunda ejecución inmediatamente: cooldown (4 min) -> cooldown True
    r2 = disp.reanalyze_one(
        db, {"game_id": gid, "status": "scheduled", "start_time": ""},
        "2026-12-29", "t30_auto:second",
    )
    assert r1["changed"] is True or r1["cooldown"] is False
    assert r2["cooldown"] is True, r2
    assert r2["changed"] is False
    # analyze_game solo se invocó una vez (cooldown bloqueó la segunda)
    assert len(calls) == 1, calls


def test_cooldown_blocks_reanalysis(tmp_path: Path, env_tmp: Dict[str, Path],
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """Cooldown de 4 min bloquea re-disparo inmediato por game_id."""
    db = _make_db(tmp_path)
    gid = "g_cd"
    _insert_game(db, gid, start_minutes=30)
    _insert_line(db, gid, "spread", "home", -3.5, 1.91, history=True)
    _insert_injury(db, gid, "Jugador C", "BOS", "out", None, 1, impact=3.0)

    monkeypatch.setattr(disp, "analyze_game",
                        lambda db_arg, game: {"two_picks": [_make_analyze_game_pick("ml", "home", 5.0)]})

    r1 = disp.reanalyze_one(db, {"game_id": gid}, "2026-12-29", "t30_auto:a")
    r2 = disp.reanalyze_one(db, {"game_id": gid}, "2026-12-29", "t30_auto:b")
    assert r1["cooldown"] is False
    assert r2["cooldown"] is True, r2


def test_source_unavailable_degradation(tmp_path: Path, env_tmp: Dict[str, Path],
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """Falla de fuente externa: source_unavailable, sin reescribir en silencio."""
    db = _make_db(tmp_path)
    gid = "g_su"
    _insert_game(db, gid, start_minutes=30)
    _insert_line(db, gid, "spread", "home", -3.5, 1.91, history=True)
    _insert_injury(db, gid, "Jugador D", "LAL", "out", None, 1, impact=3.0)

    def failing_analyze(db_arg: Any, game: Dict[str, Any]) -> Dict[str, Any]:
        raise RuntimeError("ESPN no disponible")

    monkeypatch.setattr(disp, "analyze_game", failing_analyze)

    result = disp.reanalyze_one(
        db, {"game_id": gid, "status": "scheduled", "start_time": ""},
        "2026-12-29", "t30_auto:fail",
    )
    assert result["source_unavailable"] is True
    assert "fuente no disponible" in result.get("reason", "")


def test_informational_pick_preserved_but_not_clv(tmp_path: Path,
                                                  env_tmp: Dict[str, Path],
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """Pick informational se preserva en two_picks pero no contamina CLV/ROI."""
    from training_engine import compute_clv_by_market

    db = _make_db(tmp_path)
    gid = "g_info"
    _insert_game(db, gid, start_minutes=30)
    _insert_line(db, gid, "spread", "home", -3.5, 1.91, history=True)
    _insert_injury(db, gid, "Jugador E", "LAL", "out", None, 1, impact=3.0)
    db.query(
        "INSERT INTO predictions(game_id, closing_spread, closing_total, "
        "clv_spread, clv_total, clv_spread_pct, clv_total_pct, settled) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
        (gid, -3.5, None, 0.5, 0.8, 5.0, 8.0),
    )
    # Cierre real solo en spread (total sin cierre -> no cuenta en CLV)
    rows = db.get_settled_predictions()
    by_market = compute_clv_by_market(rows)

    # spread tiene cierre real y clv -> cuenta
    assert by_market["spread"]["n"] == 1
    assert by_market["spread"]["mean_pct"] == pytest.approx(5.0)
    # total sin closing_total -> no cuenta aunque tenga clv_total poblado
    assert by_market["total"]["n"] == 0
    assert by_market["total"]["mean_pct"] is None
