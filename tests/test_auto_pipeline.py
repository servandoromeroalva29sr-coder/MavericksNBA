"""Tests del pipeline automático de picks (freeze / watch / settle).

Cubren:
  * freeze guarda is_frozen=1 y no pisa congelados existentes
  * watch reanálisis solo de partidos pre afectados, registra auditoría
  • settle liquida partidos post sin modificar picks
  * get_games_for_date / get_nhl_state nunca devuelven vacío si hay datos mínimos
  * Etiqueta correcta: frozen / live_reanalyze / informativo
"""
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import pytest  # noqa: E402
import web_app  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers para crear BD NBA de prueba
# ---------------------------------------------------------------------------

def _make_nba_db(tmp_path):
    """Crea una BD NBA mínima con tablas necesarias."""
    from database import Database
    db_path = tmp_path / "test_nba.db"
    db = Database(db_path)
    try:
        db.execute(
            "INSERT OR IGNORE INTO teams(team_id, abbreviation, full_name, city) "
            "VALUES (1, 'CLE', 'Cleveland Cavaliers', 'Cleveland'), "
            "(2, 'SAS', 'San Antonio Spurs', 'San Antonio'), "
            "(3, 'LAL', 'Los Angeles Lakers', 'Los Angeles'), "
            "(4, 'BOS', 'Boston Celtics', 'Boston')"
        )
        db.upsert_games([
            {
                "game_id": "nba-frozen-1", "game_date": "2026-12-17",
                "start_time": "2026-12-18T00:00:00Z", "home_abbr": "CLE",
                "away_abbr": "SAS", "status": "Scheduled",
                "home_team_id": "1", "away_team_id": "2", "source": "espn",
            },
            {
                "game_id": "nba-live-1", "game_date": "2026-12-17",
                "start_time": "2026-12-17T23:00:00Z", "home_abbr": "LAL",
                "away_abbr": "BOS", "status": "In Progress",
                "home_team_id": "3", "away_team_id": "4", "source": "espn",
                "home_score": 98, "away_score": 95,
            },
        ])
        db.save_market_line("nba-frozen-1", "spread", "home", -3.5, -110)
        db.save_market_line("nba-frozen-1", "spread", "away", 3.5, -110)
        db.save_market_line("nba-frozen-1", "total", "over", 220.5, -110)
        db.save_market_line("nba-frozen-1", "total", "under", 220.5, -110)
        db.save_market_line("nba-live-1", "spread", "home", -5.5, -110)
        db.save_market_line("nba-live-1", "total", "over", 215.5, -110)
        db.save_team_stats([
            {"team_abbr": "CLE", "as_of_date": "2026-12-16", "gp": 30,
             "wins": 18, "losses": 12, "ortg": 112.0, "drtg": 108.0, "pace": 98.0},
            {"team_abbr": "SAS", "as_of_date": "2026-12-16", "gp": 30,
             "wins": 14, "losses": 16, "ortg": 108.0, "drtg": 112.0, "pace": 98.0},
        ])
    finally:
        db.close()
    return db_path


# ---------------------------------------------------------------------------
# Test: freeze no pisa congelados existentes
# ---------------------------------------------------------------------------

class TestFreeze:
    def test_freeze_guards_existing_frozen(self, tmp_path, monkeypatch):
        from analytics_service import analyze_game
        from run_engine import run_reanalyze_nba

        db_path = _make_nba_db(tmp_path)
        monkeypatch.setenv("MAVERICKS_NBA_DB", str(db_path))

        from database import Database
        db = Database(db_path)
        try:
            # Congelar partido manualmente con is_frozen=1
            db.upsert_prediction({
                "game_id": "nba-frozen-1",
                "model_version": 1,
                "features": {},
                "home_pts": 110, "away_pts": 105,
                "exp_margin": 5.0, "exp_total": 215.0,
                "prob_home_ml": 0.65, "prob_away_ml": 0.35,
                "prob_home_spread": 0.60, "prob_away_spread": 0.40,
                "prob_over": 0.55, "prob_under": 0.45,
                "spread_line": -3.5, "total_line": 220.5,
                "odds": {},
                "ev": {},
                "is_frozen": 1,
                "frozen_source": "bake",
                "frozen_at": "2026-12-17T10:00:00-04:00",
            })
            stored_before = db.get_prediction("nba-frozen-1")
            assert stored_before["is_frozen"] == 1
            assert stored_before["frozen_source"] == "bake"

            # Ejecutar freeze_only: no debe sobrescribir
            run_reanalyze_nba(
                "2026-12-17", include_live=False, reason="test_freeze",
                export_slim=False, freeze_only=True, watch_only=False,
            )
            stored_after = db.get_prediction("nba-frozen-1")
            assert stored_after["is_frozen"] == 1
            assert stored_after["frozen_source"] == "bake"
            assert stored_after["frozen_at"] == "2026-12-17T10:00:00-04:00"
        finally:
            db.close()


# ---------------------------------------------------------------------------
# Test: web_app nunca devuelve vacío si hay datos mínimos
# ---------------------------------------------------------------------------

class TestPickVisibility:
    def test_get_games_for_date_never_empty_with_data(self, tmp_path, monkeypatch):
        import web_app
        from database import Database

        db_path = _make_nba_db(tmp_path)
        monkeypatch.setenv("MAVERICKS_NBA_DB", str(db_path))
        # get_games_for_date usa el global DB_PATH, no el parámetro db
        monkeypatch.setattr(web_app, "DB_PATH", db_path)

        db = Database(db_path)
        try:
            games = web_app.get_games_for_date(db, "2026-12-17")
            assert len(games) == 2
            for g in games:
                # Cada juego debe tener two_picks (aunque sea live_model informativo)
                tp = g.get("two_picks", [])
                assert len(tp) >= 1, f"{g['game_id']}: two_picks vacío"
                # frozen_missing solo True si realmente no hay picks
                if g["status"] == "Scheduled":
                    assert g.get("frozen_missing") is False
        finally:
            db.close()

    def test_nhl_state_never_empty_with_data(self, tmp_path, monkeypatch):
        import web_app
        import nhl_db

        db_path = tmp_path / "test_nhl.db"
        conn = nhl_db.connect(path=db_path, readonly=False)
        try:
            nhl_db.upsert_games(conn, [{
                "game_id": "nhl-test-1", "game_date": "2026-12-17",
                "start_time": "2026-12-18T00:00:00Z", "start_time_utc": "2026-12-18T00:00:00Z",
                "home_abbr": "BOS", "away_abbr": "TOR", "status": "Scheduled",
                "source": "espn-nhl",
            }])
            nhl_db.save_team_stats(conn, [
                {"team_abbr": "BOS", "as_of_date": "2026-12-16", "gp": 30,
                 "goals_for_pg": 3.4, "goals_against_pg": 2.9, "save_pct": 0.91},
                {"team_abbr": "TOR", "as_of_date": "2026-12-16", "gp": 30,
                 "goals_for_pg": 3.1, "goals_against_pg": 3.0, "save_pct": 0.905},
            ])
            nhl_db.save_market_line(conn, "nhl-test-1", "ml", "home", None, 2.3)
            nhl_db.save_market_line(conn, "nhl-test-1", "ml", "away", None, 1.6)
            nhl_db.save_market_line(conn, "nhl-test-1", "total", "over", 6.5, 1.91)
            nhl_db.save_market_line(conn, "nhl-test-1", "total", "under", 6.5, 1.91)
        finally:
            conn.close()

        monkeypatch.setenv("MAVERICKS_NHL_DB", str(db_path))
        monkeypatch.setattr(web_app, "READ_ONLY", True)
        monkeypatch.setattr(web_app, "_NHL_STATE_CACHE", {})
        state = web_app.get_nhl_state({"date": ["2026-12-17"]})
        assert state["sport"] == "NHL"
        games = state.get("games", [])
        assert len(games) == 1
        g = games[0]
        # two_picks no debe estar vacío
        assert len(g.get("two_picks", [])) >= 1, "two_picks vacío en NHL"
        # frozen_missing False si hay picks
        assert g.get("frozen_missing") is False


# ---------------------------------------------------------------------------
# Test: etiquetas frozen / live_reanalyze / informativo
# ---------------------------------------------------------------------------

class TestPickLabels:
    def test_nba_frozen_pick_label(self, tmp_path, monkeypatch):
        import web_app
        from database import Database

        db_path = _make_nba_db(tmp_path)
        monkeypatch.setenv("MAVERICKS_NBA_DB", str(db_path))

        db = Database(db_path)
        try:
            # Congelar partido manualmente
            db.upsert_prediction({
                "game_id": "nba-frozen-1",
                "model_version": 1,
                "features": {},
                "home_pts": 110, "away_pts": 105,
                "exp_margin": 5.0, "exp_total": 215.0,
                "prob_home_ml": 0.65, "prob_away_ml": 0.35,
                "prob_home_spread": 0.60, "prob_away_spread": 0.40,
                "prob_over": 0.55, "prob_under": 0.45,
                "spread_line": -3.5, "total_line": 220.5,
                "odds": {},
                "ev": {},
                "is_frozen": 1,
                "frozen_source": "bake",
                "frozen_at": "2026-12-17T10:00:00-04:00",
            })
            monkeypatch.setattr(web_app, "DB_PATH", db_path)
            games = web_app.get_games_for_date(db, "2026-12-17")
            g = next(g for g in games if g["game_id"] == "nba-frozen-1")
            for p in g.get("two_picks", []):
                assert p.get("frozen") is True
                assert p.get("frozen_source") == "bake"
        finally:
            db.close()

    def test_nhl_live_reanalyze_label(self, tmp_path, monkeypatch):
        import web_app
        import nhl_db

        db_path = tmp_path / "test_nhl_labels.db"
        conn = nhl_db.connect(path=db_path, readonly=False)
        try:
            nhl_db.upsert_games(conn, [{
                "game_id": "nhl-live-1", "game_date": "2026-12-17",
                "start_time": "2026-12-17T23:00:00Z", "start_time_utc": "2026-12-18T03:00:00Z",
                "home_abbr": "BOS", "away_abbr": "TOR", "status": "In Progress",
                "home_score": 3, "away_score": 2,
                "source": "espn-nhl",
            }])
            nhl_db.save_team_stats(conn, [
                {"team_abbr": "BOS", "as_of_date": "2026-12-16", "gp": 30,
                 "goals_for_pg": 3.4, "goals_against_pg": 2.9, "save_pct": 0.91},
                {"team_abbr": "TOR", "as_of_date": "2026-12-16", "gp": 30,
                 "goals_for_pg": 3.1, "goals_against_pg": 3.0, "save_pct": 0.905},
            ])
            nhl_db.save_prediction(conn, {
                "game_id": "nhl-live-1",
                "features": {"two_picks": [
                    {"market": "total", "selection": "under", "label": "Under 6.5",
                     "line": 6.5, "prob": 0.55, "odds": 1.91, "ev_pct": 5.0},
                    {"market": "ml", "selection": "home", "label": "BOS Moneyline",
                     "line": None, "prob": 0.60, "odds": 1.80, "ev_pct": 8.0},
                ]},
                "is_frozen": 0,
                "frozen_source": "live_reanalyze",
            })
        finally:
            conn.close()

        monkeypatch.setenv("MAVERICKS_NHL_DB", str(db_path))
        monkeypatch.setattr(web_app, "READ_ONLY", True)
        monkeypatch.setattr(web_app, "_NHL_STATE_CACHE", {})
        state = web_app.get_nhl_state({"date": ["2026-12-17"]})
        g = state["games"][0]
        for p in g.get("two_picks", []):
            assert p.get("frozen") is False
            assert p.get("frozen_source") == "live_reanalyze"
            assert p.get("informational") is True


# ---------------------------------------------------------------------------
# Test: cobertura de los 3 deportes en el pipeline
# ---------------------------------------------------------------------------

class TestPipelineCoverage:
    def test_pipeline_covers_nba_nhl_football(self):
        """El pipeline incluye steps para NBA, NHL y Fútbol."""
        from scripts.auto_pipeline import freeze, watch, settle
        import inspect
        src = inspect.getsource(freeze) + inspect.getsource(watch) + inspect.getsource(settle)
        assert "NBA" in src, "freeze/watch/settle debe incluir NBA"
        assert "NHL" in src, "freeze/watch/settle debe incluir NHL"
        assert "FÚTBOL" in src or "Fútbol" in src or "futbol" in src.lower(), \
            "freeze/watch/settle debe incluir Fútbol"

    def test_football_slim_export_exists(self):
        """export_football_slim está disponible en run_engine."""
        from run_engine import export_football_slim
        assert callable(export_football_slim)

    def test_slim_size_under_threshold(self):
        """Ningún slim supera 60 MB."""
        import os
        from pathlib import Path
        limit_mb = 60
        for fname in ("nba_slim.db", "nhl_slim.db", "football_slim.db"):
            p = Path(fname)
            if not p.exists():
                continue
            size_mb = p.stat().st_size / (1024 * 1024)
            assert size_mb <= limit_mb, f"{fname}={size_mb:.1f} MB supera {limit_mb} MB"

    def test_nba_freeze_and_watch_use_reanalyze_modes(self, monkeypatch):
        from scripts import auto_pipeline

        commands = []
        monkeypatch.setattr(
            auto_pipeline,
            "_run",
            lambda cmd, description: commands.append(cmd) or 0,
        )
        monkeypatch.setattr(auto_pipeline, "_run_inline", lambda code, description: 0)
        dates = {"hoy": "2027-01-01", "manana": "2027-01-02", "ayer": "2026-12-31"}

        auto_pipeline.freeze("all", dates, {})
        auto_pipeline.watch(dates, {})

        nba_commands = [
            cmd for cmd in commands
            if len(cmd) > 1 and Path(cmd[1]).name == "run_engine.py" and "nhl" not in cmd
        ]
        assert len(nba_commands) == 5
        assert all("--reanalyze" in cmd for cmd in nba_commands)

