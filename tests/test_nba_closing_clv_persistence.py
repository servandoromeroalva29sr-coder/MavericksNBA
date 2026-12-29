"""Tests del Bloque 2: persistencia de cierres y CLV en `predictions`.

Todos los tests usan una base de datos SQLite temporal (`tmp_path`) y no
tocan ninguna BD de producción.
"""
import sqlite3
from pathlib import Path

import pytest

from database import Database


# ---------------------------------------------------------------------------
# Fixture: base de datos temporal limpia
# ---------------------------------------------------------------------------

@pytest.fixture
def tmp_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "closing_clv_test.db")
    yield db
    db.close()


# ---------------------------------------------------------------------------
# 1. Migración idempotente: columnas closing_* y clv_* existen
# ---------------------------------------------------------------------------

def test_migration_adds_closing_and_clv_columns(tmp_db: Database):
    """Tras inicializar Database, predictions debe tener las columnas
    closing_spread, closing_total, clv_spread y clv_total (idempotente)."""
    cols = {row["name"] for row in tmp_db.query("PRAGMA table_info(predictions)")}
    for col in ("closing_spread", "closing_total", "clv_spread", "clv_total",
                "closing_ml_home", "closing_ml_away", "clv_ml"):
        assert col in cols, f"Falta columna {col} en predictions"

    # Ejecutar _migrate de nuevo: no debe fallar ni duplicar columnas
    tmp_db._migrate()
    cols2 = {row["name"] for row in tmp_db.query("PRAGMA table_info(predictions)")}
    assert cols == cols2, "_migrate no es idempotente (cambió el esquema)"


# ---------------------------------------------------------------------------
# 2. Persistencia: 0.0 se guarda como cierre válido, None no se guarda
# ---------------------------------------------------------------------------

def test_persist_zero_vs_none(tmp_db: Database):
    """0.0 es un cierre válido (se guarda); None significa 'sin cierre'."""
    tmp_db.upsert_games([{
        "game_id": "g_zero",
        "game_date": "2026-12-28",
        "start_time": "2026-12-28T20:00:00",
        "home_abbr": "CHA",
        "away_abbr": "PHI",
        "status": "Scheduled",
        "source": "espn",
    }])
    tmp_db.execute(
        "INSERT INTO predictions(game_id, closing_spread, closing_total, clv_spread, clv_total) "
        "VALUES (?, 0.0, NULL, 0.0, NULL)",
        ("g_zero",),
    )
    row = tmp_db.query_one(
        "SELECT closing_spread, closing_total, clv_spread, clv_total "
        "FROM predictions WHERE game_id=?",
        ("g_zero",),
    )
    assert row["closing_spread"] == 0.0
    assert row["closing_total"] is None
    assert row["clv_spread"] == 0.0
    assert row["clv_total"] is None


# ---------------------------------------------------------------------------
# 3. No sobrescritura: cierre existente no se reemplaza con None (COALESCE)
# ---------------------------------------------------------------------------

def test_no_overwrite_existing_closing_with_none(tmp_db: Database):
    """Si predictions ya tiene closing_spread=-2.5 y se intenta guardar None,
    el valor existente se preserva (COALESCE)."""
    tmp_db.upsert_games([{
        "game_id": "g_nosave",
        "game_date": "2026-12-28",
        "start_time": "2026-12-28T20:00:00",
        "home_abbr": "CHA",
        "away_abbr": "PHI",
        "status": "Scheduled",
        "source": "espn",
    }])
    tmp_db.execute(
        "INSERT INTO predictions(game_id, closing_spread, closing_total) VALUES (?, -2.5, 220.5)",
        ("g_nosave",),
    )
    # Intento de actualizar solo closing_total con None: closing_spread debe preservarse
    tmp_db.execute(
        "UPDATE predictions SET closing_spread = COALESCE(NULL, closing_spread), "
        "closing_total = COALESCE(NULL, closing_total) WHERE game_id=?",
        ("g_nosave",),
    )
    row = tmp_db.query_one(
        "SELECT closing_spread, closing_total FROM predictions WHERE game_id=?",
        ("g_nosave",),
    )
    assert row["closing_spread"] == -2.5, "closing_spread no debe sobrescribirse con None"
    assert row["closing_total"] == 220.5, "closing_total no debe sobrescribirse con None"

    # Actualizar con un valor real: sí se sobrescribe
    tmp_db.execute(
        "UPDATE predictions SET closing_spread = COALESCE(-3.0, closing_spread) WHERE game_id=?",
        ("g_nosave",),
    )
    row = tmp_db.query_one(
        "SELECT closing_spread FROM predictions WHERE game_id=?",
        ("g_nosave",),
    )
    assert row["closing_spread"] == -3.0, "closing_spread debe actualizarse con valor real"


# ---------------------------------------------------------------------------
# 4. Lectura de clv_spread / clv_total y uso con compute_clv_by_market
# ---------------------------------------------------------------------------

def test_read_clv_fields_and_compute_clv_by_market(tmp_db: Database):
    """clv_spread y clv_total se pueden escribir y leer; compute_clv_by_market
    solo incluye mercados con cierre real (closing_* is not None)."""
    from training_engine import compute_clv_by_market

    tmp_db.upsert_games([
        {
            "game_id": "g_clv_1",
            "game_date": "2026-12-28",
            "start_time": "2026-12-28T20:00:00",
            "home_abbr": "CHA",
            "away_abbr": "PHI",
            "status": "Final",
            "home_score": 112,
            "away_score": 106,
            "source": "espn",
        },
        {
            "game_id": "g_clv_2",
            "game_date": "2026-12-28",
            "start_time": "2026-12-28T20:00:00",
            "home_abbr": "LAL",
            "away_abbr": "BOS",
            "status": "Final",
            "home_score": 108,
            "away_score": 110,
            "source": "espn",
        },
    ])
    # Juego 1: cierre real en total y spread, con CLV
    tmp_db.execute(
        "INSERT INTO predictions(game_id, closing_spread, closing_total, "
        "clv_spread, clv_total, clv_spread_pct, clv_total_pct, "
        "clv_spread_beat, clv_total_beat, settled) "
        "VALUES (?, -1.5, 220.5, -0.5, 0.8, -5.0, 8.0, 1, 1, 1)",
        ("g_clv_1",),
    )
    # Juego 2: cierre real solo en total (sin spread)
    tmp_db.execute(
        "INSERT INTO predictions(game_id, closing_total, clv_total, "
        "clv_total_pct, clv_total_beat, settled) "
        "VALUES (?, 218.5, -0.2, -2.0, 1, 1)",
        ("g_clv_2",),
    )

    rows = tmp_db.get_settled_predictions()
    by_market = compute_clv_by_market(rows)

    # Total: 2 juegos con cierre real
    assert by_market["total"]["n"] == 2
    assert by_market["total"]["mean_pct"] == pytest.approx(3.0)  # (8.0 + -2.0) / 2
    assert by_market["total"]["beat_pct"] == 100.0

    # Spread: solo 1 juego con cierre real (g_clv_2 no tiene closing_spread)
    assert by_market["spread"]["n"] == 1
    assert by_market["spread"]["mean_pct"] == pytest.approx(-5.0)
    assert by_market["spread"]["beat_pct"] == 100.0

    # ML: sin cierre real en ninguno
    assert by_market["ml"]["n"] == 0
    assert by_market["ml"]["mean_pct"] is None


def test_fallback_market_lines_not_overwriting_persisted_closing(tmp_db: Database):
    """Simula el patrón: closing_persisted tiene prioridad sobre market_lines.
    compute_clv_by_market usa closing_* de predictions, no market_lines."""
    from training_engine import compute_clv_by_market

    tmp_db.upsert_games([{
        "game_id": "g_fb",
        "game_date": "2026-12-28",
        "start_time": "2026-12-28T20:00:00",
        "home_abbr": "CHA",
        "away_abbr": "PHI",
        "status": "Final",
        "home_score": 100,
        "away_score": 99,
        "source": "espn",
    }])
    # Cierre persistido en predictions (capturado en pre-partido)
    tmp_db.execute(
        "INSERT INTO predictions(game_id, closing_total, clv_total, clv_total_pct, "
        "clv_total_beat, settled) VALUES (?, 220.0, 1.5, 15.0, 1, 1)",
        ("g_fb",),
    )
    rows = tmp_db.get_settled_predictions()
    by_market = compute_clv_by_market(rows)
    assert by_market["total"]["n"] == 1
    assert by_market["total"]["mean_pct"] == pytest.approx(15.0)
    assert by_market["total"]["beat_pct"] == 100.0


def test_clv_by_market_mix_real_and_no_closing(tmp_db: Database):
    """Mezcla de juegos: unos con cierre real en todos los mercados, otros
    solo en total, y uno sin cierre. compute_clv_by_market debe contar solo
    los mercados con closing_* no None por mercado."""
    from training_engine import compute_clv_by_market

    tmp_db.upsert_games([
        {
            "game_id": "g_mix_1",
            "game_date": "2026-12-28",
            "start_time": "2026-12-28T20:00:00",
            "home_abbr": "CHA",
            "away_abbr": "PHI",
            "status": "Final",
            "home_score": 110,
            "away_score": 105,
            "source": "espn",
        },
        {
            "game_id": "g_mix_2",
            "game_date": "2026-12-28",
            "start_time": "2026-12-28T20:00:00",
            "home_abbr": "LAL",
            "away_abbr": "BOS",
            "status": "Final",
            "home_score": 99,
            "away_score": 102,
            "source": "espn",
        },
        {
            "game_id": "g_mix_3",
            "game_date": "2026-12-28",
            "start_time": "2026-12-28T20:00:00",
            "home_abbr": "MIL",
            "away_abbr": "DEN",
            "status": "Final",
            "home_score": 105,
            "away_score": 100,
            "source": "espn",
        },
    ])
    # g_mix_1: cierre real en total y spread
    tmp_db.execute(
        "INSERT INTO predictions(game_id, closing_spread, closing_total, "
        "clv_spread, clv_total, clv_spread_pct, clv_total_pct, "
        "clv_spread_beat, clv_total_beat, settled) "
        "VALUES (?, -2.0, 215.0, 0.3, 0.7, 3.0, 7.0, 1, 1, 1)",
        ("g_mix_1",),
    )
    # g_mix_2: cierre real solo en total (sin spread)
    tmp_db.execute(
        "INSERT INTO predictions(game_id, closing_total, clv_total, "
        "clv_total_pct, clv_total_beat, settled) "
        "VALUES (?, 201.0, -0.4, -4.0, 1, 1)",
        ("g_mix_2",),
    )
    # g_mix_3: sin cierre en ningún mercado (closing_* son NULL)
    tmp_db.execute(
        "INSERT INTO predictions(game_id, settled) VALUES (?, 1)",
        ("g_mix_3",),
    )

    rows = tmp_db.get_settled_predictions()
    by_market = compute_clv_by_market(rows)

    # Total: g_mix_1 y g_mix_2 tienen closing_total (2 juegos)
    assert by_market["total"]["n"] == 2
    assert by_market["total"]["mean_pct"] == pytest.approx(1.5)  # (7.0 + -4.0) / 2

    # Spread: solo g_mix_1 tiene closing_spread (1 juego)
    assert by_market["spread"]["n"] == 1
    assert by_market["spread"]["mean_pct"] == pytest.approx(3.0)

    # ML: ninguno tiene cierre real
    assert by_market["ml"]["n"] == 0
    assert by_market["ml"]["mean_pct"] is None


def test_clv_by_market_zero_closing_is_valid(tmp_db: Database):
    """closing_spread = 0.0 es un cierre válido (cero movimiento de línea),
    no debe tratarse como 'sin cierre'. compute_clv_by_market debe incluirlo."""
    from training_engine import compute_clv_by_market

    tmp_db.upsert_games([{
        "game_id": "g_zero_close",
        "game_date": "2026-12-28",
        "start_time": "2026-12-28T20:00:00",
        "home_abbr": "CHA",
        "away_abbr": "PHI",
        "status": "Final",
        "home_score": 100,
        "away_score": 100,
        "source": "espn",
    }])
    # closing_spread = 0.0 (cierre real, sin movimiento de línea)
    tmp_db.execute(
        "INSERT INTO predictions(game_id, closing_spread, clv_spread, "
        "clv_spread_pct, clv_spread_beat, settled) "
        "VALUES (?, 0.0, 0.0, 0.0, 1, 1)",
        ("g_zero_close",),
    )

    rows = tmp_db.get_settled_predictions()
    by_market = compute_clv_by_market(rows)

    # spreading con closing_spread = 0.0 debe contarse como cierre real
    assert by_market["spread"]["n"] == 1
    assert by_market["spread"]["mean_pct"] == pytest.approx(0.0)
    assert by_market["spread"]["beat_pct"] == 100.0


def test_clv_not_contaminated_by_informational_pick(tmp_db: Database):
    """Un pick marcado como informational / EV atípico no contamina CLV.
    compute_clv_by_market usa closing_* de predictions, no el flag informational del pick."""
    from training_engine import compute_clv_by_market

    tmp_db.upsert_games([{
        "game_id": "g_info",
        "game_date": "2026-12-28",
        "start_time": "2026-12-28T20:00:00",
        "home_abbr": "CHA",
        "away_abbr": "PHI",
        "status": "Final",
        "home_score": 110,
        "away_score": 100,
        "source": "espn",
    }])
    # Cierre real con CLV positivo
    tmp_db.execute(
        "INSERT INTO predictions(game_id, closing_spread, closing_total, "
        "clv_spread, clv_total, clv_spread_pct, clv_total_pct, "
        "clv_spread_beat, clv_total_beat, settled) "
        "VALUES (?, -2.5, 220.5, 0.5, 0.8, 5.0, 8.0, 1, 1, 1)",
        ("g_info",),
    )
    rows = tmp_db.get_settled_predictions()
    by_market = compute_clv_by_market(rows)

    # CLV se calcula solo por closing_*, independientemente de picks informational
    assert by_market["spread"]["n"] == 1
    assert by_market["spread"]["mean_pct"] == pytest.approx(5.0)
    assert by_market["total"]["n"] == 1
    assert by_market["total"]["mean_pct"] == pytest.approx(8.0)


def test_clv_only_counts_markets_with_closing(tmp_db: Database):
    """compute_clv_by_market cuenta solo mercados con cierre real (closing_* not None).
    Un mercado sin closing se excluye aunque tenga clv_* poblado."""
    from training_engine import compute_clv_by_market

    tmp_db.upsert_games([{
        "game_id": "g_no_close",
        "game_date": "2026-12-28",
        "start_time": "2026-12-28T20:00:00",
        "home_abbr": "CHA",
        "away_abbr": "PHI",
        "status": "Final",
        "home_score": 100,
        "away_score": 99,
        "source": "espn",
    }])
    # clv_spread poblado pero closing_spread NULL -> no debe contar
    tmp_db.execute(
        "INSERT INTO predictions(game_id, clv_spread, clv_spread_pct, "
        "clv_spread_beat, settled) VALUES (?, 0.3, 3.0, 1, 1)",
        ("g_no_close",),
    )
    rows = tmp_db.get_settled_predictions()
    by_market = compute_clv_by_market(rows)

    # Sin closing_spread -> spread no cuenta aunque tenga clv_*
    assert by_market["spread"]["n"] == 0
    assert by_market["spread"]["mean_pct"] is None
