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
    _build_nba_payload,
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


def test_stale_source_marks_static_picks_sin_base(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "nba_slim.db"
    _create_mini_nba_db(db_path)
    monkeypatch.setattr(
        "scripts.export_static_state._source_freshness",
        lambda _path, _now: {
            "age_hours": 7.0,
            "stale_sources": ["odds"],
            "source_timestamps": {"odds": "2026-12-27T18:00:00Z"},
        },
    )

    out_path = export_static_state(
        root=tmp_path,
        target_date="2026-12-27",
        sync_assets=False,
    )
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    game = payload["nba"]["games"][0]

    assert game["data_complete"] is False
    assert "data_age_over_6h" in game["missing_fields"]
    assert "stale_source:odds" in game["missing_fields"]
    assert all(pick["ev_pct"] is None for pick in game["two_picks"])
    assert all(pick["pick_status"].startswith("Sin base") for pick in game["two_picks"])


def test_export_keeps_requested_date_when_it_has_no_games(tmp_path: Path) -> None:
    db_path = tmp_path / "nba_slim.db"
    _create_mini_nba_db(db_path)

    out_path = export_static_state(root=tmp_path, target_date="2026-12-28", sync_assets=False)
    data = json.loads(out_path.read_text(encoding="utf-8"))

    assert data["date"] == "2026-12-28"
    assert data["nba"]["games"] == []


def test_export_rejects_games_without_exportable_picks(tmp_path: Path) -> None:
    db_path = tmp_path / "nba_slim.db"
    _create_mini_nba_db(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM predictions")

    try:
        export_static_state(root=tmp_path, target_date="2026-12-27", sync_assets=False)
    except ValueError as exc:
        assert "no hay picks exportables" in str(exc)
    else:
        raise AssertionError("El export no debe producir juegos con picks vacíos.")


def test_export_mobile_snapshot_to_custom_path_without_size_limit(
    tmp_path: Path, monkeypatch: Any
) -> None:
    db_path = tmp_path / "nba_slim.db"
    _create_mini_nba_db(db_path)
    before_hash = hashlib.sha256(db_path.read_bytes()).hexdigest()
    mobile_path = tmp_path / "web" / "assets" / "mobile-snapshot.json"
    monkeypatch.setattr("scripts.export_static_state.MAX_STATE_BYTES", 1)

    out_path = export_static_state(
        root=tmp_path,
        target_date="2026-12-27",
        sync_assets=False,
        output_path=mobile_path,
    )

    assert out_path == mobile_path
    assert out_path.exists()
    assert not (tmp_path / "docs" / "data" / "state.json").exists()
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == before_hash


def test_export_state_has_sport_health_normalized(tmp_path: Path) -> None:
    """sport_health debe estar presente con claves normalizadas para nba, nhl y football."""
    db_path = tmp_path / "nba_slim.db"
    _create_mini_nba_db(db_path)
    out_path = export_static_state(root=tmp_path, target_date="2026-12-27", sync_assets=False)
    data = json.loads(out_path.read_text(encoding="utf-8"))

    sh = data.get("sport_health")
    assert sh is not None, "sport_health debe estar presente"
    for sport in ("nba", "nhl", "football"):
        assert sport in sh, f"sport_health debe tener bloque '{sport}'"
        block = sh[sport]
        assert "available" in block
        assert "games" in block
        assert "predictions" in block
        assert "source" in block


def test_export_state_retrocompatibility_counts_preserved(tmp_path: Path) -> None:
    """Las claves existentes (nba.counts, nhl.games, football.games) deben conservarse."""
    db_path = tmp_path / "nba_slim.db"
    _create_mini_nba_db(db_path)
    out_path = export_static_state(root=tmp_path, target_date="2026-12-27", sync_assets=False)
    data = json.loads(out_path.read_text(encoding="utf-8"))

    # NBA conserva counts anidado
    assert "counts" in data["nba"]
    assert data["nba"]["counts"]["games"] >= 1

    # NHL y football conservan claves en raíz
    assert "games" in data["nhl"]
    assert "games" in data["football"]

    # mode y generated_at presentes para el indicador de frescura UI
    assert data["mode"] == "static_slim"
    assert isinstance(data.get("generated_at"), str)
    assert data["generated_at"].endswith("Z")
    assert data.get("age_hours") is None or isinstance(data["age_hours"], float)
    assert isinstance(data.get("stale_sources"), list)


def test_nba_export_filters_yesterday_and_duplicate_oddsapi_rows(tmp_path: Path) -> None:
    db_path = tmp_path / "nba_slim.db"
    _create_mini_nba_db(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.executemany(
            "INSERT INTO games VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    "oddsapi_duplicate", "2026-12-27", "2026-12-27T20:00:00",
                    None, "LAL", "BOS", "scheduled", "", None, None,
                ),
                (
                    "401910123", "2026-12-27", "2026-12-27T20:00:00",
                    None, "BOS", "LAL", "scheduled", "", None, None,
                ),
                (
                    "401910124", "2026-12-27", "2026-12-27T20:00:00",
                    "2026-12-27T02:00:00Z", "MIA", "NYK", "scheduled", "", None, None,
                ),
            ],
        )

    payload = _build_nba_payload(db_path, "2026-12-27")

    assert [game["game_id"] for game in payload["games"]] == ["401910123"]
    assert payload["counts"]["today_games"] == 1


def test_export_health_consumes_sport_health_block() -> None:
    """_check_export_health debe consumir sport_health normalizado."""
    payload = {
        "schema_version": "3.0-static",
        "mode": "static_slim",
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "date": "2026-12-28",
        "sport_health": {
            "nba": {"available": True, "games": 4, "predictions": 4, "source": "nba_slim.db"},
            "nhl": {"available": True, "games": 7, "predictions": 7, "source": "nhl_slim.db"},
            "football": {"available": False, "games": 0, "predictions": 0, "source": "football_slim.db"},
        },
    }
    warnings = _check_export_health(payload, datetime.now(timezone.utc), root=ROOT)
    assert any("football" in w and "caída de fuente" in w for w in warnings), warnings
    assert not any("nba" in w and "0 juegos" in w for w in warnings)
    assert not any("nhl" in w and "0 juegos" in w for w in warnings)


def test_export_health_sport_health_fallback_to_raw() -> None:
    """Si no hay sport_health, debe hacer fallback a la estructura raw de cada deporte."""
    payload = {
        "schema_version": "3.0-static",
        "mode": "static_slim",
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "date": "2026-12-28",
        "nba": {"counts": {"games": 0, "predictions": 0}, "games": []},
        "nhl": {"games": 18, "predictions": 18},
        "football": {"games": 494, "predictions": 19},
    }
    warnings = _check_export_health(payload, datetime.now(timezone.utc), root=ROOT)
    # NBA con 0 juegos y available=True -> INFO (no warning)
    assert not any("nba" in w and "0 juegos" in w for w in warnings)
    assert not any("nhl" in w for w in warnings)
    assert not any("football" in w for w in warnings)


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
    now = datetime.now(timezone.utc)
    old = now - timedelta(hours=FRESHNESS_THRESHOLD_HOURS)
    payload["generated_at"] = old.isoformat().replace("+00:00", "Z")
    warnings = _check_export_health(payload, now, root=ROOT)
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


# ============================================================================
# Pruebas de auditoría de state.json (scripts/audit_mavericks.py)
# ============================================================================

def test_audit_state_json_valid(tmp_path: Path) -> None:
    """state.json válido con todos los campos requeridos pasa la auditoría."""
    from scripts.audit_mavericks import check_state_json
    state_path = tmp_path / "docs" / "data" / "state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps({
            "schema_version": "3.0-static",
            "mode": "static_slim",
            "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "date": "2026-12-28",
            "sport_health": {
                "nba": {"available": True, "games": 10, "predictions": 10, "source": "nba_slim.db"},
                "nhl": {"available": True, "games": 7, "predictions": 7, "source": "nhl_slim.db"},
                "football": {"available": True, "games": 5, "predictions": 5, "source": "football_slim.db"},
            },
        }),
        encoding="utf-8",
    )
    # Temporarily redirect BASE
    import scripts.audit_mavericks as am
    orig_base = am.BASE
    am.BASE = tmp_path
    try:
        checks = check_state_json()
    finally:
        am.BASE = orig_base
    names = [c["name"] for c in checks]
    assert "generated_at presente" in names
    assert "mode presente" in names
    assert "sport_health.nba" in names
    assert "sport_health.nhl" in names
    assert "sport_health.football" in names
    assert "sin NaN/Infinity" in names
    assert all(c["status"] == "PASS" for c in checks), [c for c in checks if c["status"] != "PASS"]


def test_audit_state_json_missing_generated_at(tmp_path: Path) -> None:
    """generated_at ausente: la auditoría falla."""
    from scripts.audit_mavericks import check_state_json
    state_path = tmp_path / "docs" / "data" / "state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps({"mode": "static_slim", "sport_health": {}}),
        encoding="utf-8",
    )
    import scripts.audit_mavericks as am
    orig_base = am.BASE
    am.BASE = tmp_path
    try:
        checks = check_state_json()
    finally:
        am.BASE = orig_base
    gen_check = next(c for c in checks if c["name"] == "generated_at presente")
    assert gen_check["status"] == "FAIL"


def test_audit_state_json_missing_sport_health(tmp_path: Path) -> None:
    """sport_health ausente: la auditoría falla para los deportes."""
    from scripts.audit_mavericks import check_state_json
    state_path = tmp_path / "docs" / "data" / "state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps({
            "mode": "static_slim",
            "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }),
        encoding="utf-8",
    )
    import scripts.audit_mavericks as am
    orig_base = am.BASE
    am.BASE = tmp_path
    try:
        checks = check_state_json()
    finally:
        am.BASE = orig_base
    for sport in ("nba", "nhl", "football"):
        chk = next(c for c in checks if c["name"] == f"sport_health.{sport}")
        assert chk["status"] == "FAIL", f"{sport} debería fallar: {chk}"


def test_audit_state_json_with_nan(tmp_path: Path) -> None:
    """state.json con NaN literal: la auditoría detecta el problema."""
    from scripts.audit_mavericks import check_state_json
    state_path = tmp_path / "docs" / "data" / "state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        '{"mode": "static_slim", "generated_at": "2026-12-28T00:00:00Z", "value": NaN}',
        encoding="utf-8",
    )
    import scripts.audit_mavericks as am
    orig_base = am.BASE
    am.BASE = tmp_path
    try:
        checks = check_state_json()
    finally:
        am.BASE = orig_base
    nan_check = next(c for c in checks if c["name"] == "sin NaN/Infinity")
    assert nan_check["status"] == "FAIL"
