# -*- coding: utf-8 -*-
"""Tests unitarios para scripts/export_static_state.py."""

import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timezone, timedelta
from typing import Any, Dict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.export_static_state import (
    ALLOWED_MARKETS,
    _check_export_health,
    export_static_state,
    FRESHNESS_THRESHOLD_HOURS,
)


def _create_mini_nba_db(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE games (
            game_id TEXT PRIMARY KEY,
            game_date TEXT,
            start_time TEXT,
            start_time_utc TEXT,
            home_abbr TEXT,
            away_abbr TEXT,
            status TEXT,
            status_detail TEXT,
            home_score INTEGER,
            away_score INTEGER
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE predictions (
            game_id TEXT PRIMARY KEY,
            home_pts REAL,
            away_pts REAL,
            exp_margin REAL,
            exp_total REAL,
            prob_home_ml REAL,
            prob_away_ml REAL,
            prob_home_spread REAL,
            prob_away_spread REAL,
            prob_over REAL,
            prob_under REAL,
            spread_line REAL,
            total_line REAL,
            closing_spread REAL,
            closing_total REAL,
            odds_json TEXT,
            ev_json TEXT,
            features_json TEXT,
            is_frozen INTEGER,
            created_at TEXT
        )
        """
    )
    conn.execute(
        """
        INSERT INTO games VALUES (
            'G1', '2026-12-27', '20:00', '2026-12-28T00:00:00Z',
            'LAL', 'BOS', 'final', 'Final', 110, 108
        )
        """
    )
    features = {
        "home": {"out_count": 4, "injuries": []},
        "away": {"out_count": 2, "injuries": []},
    }
    conn.execute(
        """
        INSERT INTO predictions VALUES (
            'G1', 112.0, 109.0, 3.0, 221.0,
            0.58, 0.42, 0.52, 0.48, 0.55, 0.45,
            -2.5, 220.5, -3.0, 221.0,
            '{}', '{}', ?, 1, '2026-12-27T18:00:00Z'
        )
        """,
        (json.dumps(features),),
    )
    conn.commit()
    conn.close()


def test_export_static_state_read_only_and_rules(tmp_path: Path) -> None:
    db_path = tmp_path / "nba_slim.db"
    _create_mini_nba_db(db_path)
    before_hash = hashlib.sha256(db_path.read_bytes()).hexdigest()

    out_path = export_static_state(root=tmp_path, target_date="2026-12-27", sync_assets=False)
    after_hash = hashlib.sha256(db_path.read_bytes()).hexdigest()

    # Nunca escribe SQLite
    assert after_hash == before_hash
    assert out_path.exists()

    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert data["mode"] == "static_slim"
    assert data["date"] == "2026-12-27"
    games = data["nba"]["games"]
    assert len(games) == 1

    g = games[0]
    assert g["is_frozen"] == 1
    assert g["injury_audit"]["high_injury_uncertainty"] is True
    assert g["clv"]["closing_spread"] == -3.0
    assert g["clv"]["clv_spread"] == -0.5

    picks = g["two_picks"]
    assert len(picks) <= 2
    for p in picks:
        assert p["market"] in ALLOWED_MARKETS
        if p["odds"] is None:
            assert p["ev_pct"] is None


def _healthy_payload() -> Dict[str, Any]:
    """Payload base saludable para tests de _check_export_health."""
    now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    return {
        "schema_version": "3.0-static",
        "mode": "static_slim",
        "generated_at": now_iso,
        "date": "2026-12-28",
        "nba": {"counts": {"games": 4, "predictions": 4}, "games": []},
        "nhl": {"games": 7, "predictions": 7},
        "football": {"games": 10, "predictions": 10},
    }


def test_export_health_healthy_payload_zero_warnings() -> None:
    """Payload sano: _check_export_health no retorna warnings."""
    payload = _healthy_payload()
    warnings = _check_export_health(payload, datetime.now(timezone.utc), root=ROOT)
    assert warnings == [], f"Esperaba 0 warnings, obtuve: {warnings}"


def test_export_health_stale_generated_at_warning() -> None:
    """generated_at desfasado más de 12h: warning de frescura."""
    payload = _healthy_payload()
    old = datetime.now(timezone.utc) - timedelta(hours=FRESHNESS_THRESHOLD_HOURS + 1)
    payload["generated_at"] = old.isoformat().replace("+00:00", "Z")
    warnings = _check_export_health(payload, datetime.now(timezone.utc), root=ROOT)
    assert any("generated_at" in w and "desfasado" in w for w in warnings), warnings


def test_export_health_freshness_boundary_not_warning() -> None:
    """generated_at exactamente en el umbral (12h): no debe ser warning."""
    payload = _healthy_payload()
    old = datetime.now(timezone.utc) - timedelta(hours=FRESHNESS_THRESHOLD_HOURS)
    payload["generated_at"] = old.isoformat().replace("+00:00", "Z")
    warnings = _check_export_health(payload, datetime.now(timezone.utc), root=ROOT)
    assert not any("desfasado" in w for w in warnings), warnings


def test_export_health_zero_games_available_is_info_not_warning() -> None:
    """0 juegos con available=True es día sin calendario (INFO), no WARN."""
    payload = _healthy_payload()
    payload["nba"] = {"available": True, "counts": {"games": 0, "predictions": 0}, "games": []}
    warnings = _check_export_health(payload, datetime.now(timezone.utc), root=ROOT)
    # No debe haber warning de "0 juegos" para available=True
    assert not any("0 juegos" in w for w in warnings), warnings


def test_export_health_available_false_source_failure() -> None:
    """available=False: posible caída de fuente, debe ser WARN."""
    payload = _healthy_payload()
    payload["nhl"] = {"available": False, "games": 0, "predictions": 0}
    warnings = _check_export_health(payload, datetime.now(timezone.utc), root=ROOT)
    assert any("nhl" in w and "caída de fuente" in w for w in warnings), warnings


def test_export_health_nhl_games_no_predictions_warning() -> None:
    """NHL con juegos pero 0 predicciones: warning de cobertura."""
    payload = _healthy_payload()
    payload["nhl"] = {"available": True, "games": 7, "predictions": 0}
    warnings = _check_export_health(payload, datetime.now(timezone.utc), root=ROOT)
    assert any("nhl" in w and "0 predicciones" in w for w in warnings), warnings


def test_export_health_missing_generated_at_warning() -> None:
    """generated_at ausente: warning de frescura."""
    payload = _healthy_payload()
    payload.pop("generated_at", None)
    warnings = _check_export_health(payload, datetime.now(timezone.utc), root=ROOT)
    assert any("generated_at" in w for w in warnings), warnings
