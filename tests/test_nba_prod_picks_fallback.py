"""Tests producción (Render/slim): picks sin predicción persistida.

Reproduce el arranque de Render con nba_slim.db sin filas en
predictions para la fecha: la portada debe servir picks desde el
análisis read-only en memoria (con o sin market_lines del día) sin
escribir en la BD, y /api/state no debe explotar si el pick primario
tiene ev_pct None.
"""
import sys
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import web_app  # noqa: E402
from database import Database  # noqa: E402
from web_app import _game_card, get_games_for_date  # noqa: E402

GAME_DATE = "2026-12-15"
GAME_ID = "401910115"


def _seed(db, with_lines=False):
    # La slim/analytics reales traen esta tabla; el SCHEMA mínimo no la crea.
    db.execute(
        "CREATE TABLE IF NOT EXISTS market_lines_history "
        "(game_id TEXT, market TEXT, selection TEXT, line REAL, odds REAL, snapshot_ts TEXT)"
    )
    db.execute(
        "INSERT OR IGNORE INTO teams(team_id, abbreviation, full_name, city) "
        "VALUES (1, 'CLE', 'Cleveland Cavaliers', 'Cleveland'), "
        "(2, 'SAS', 'San Antonio Spurs', 'San Antonio')"
    )
    db.save_team_stats([
        {"team_abbr": "CLE", "as_of_date": "2026-12-14", "season": "2026-27",
         "gp": 25, "wins": 10, "losses": 15, "pts_pg": 112.0, "pace": 101.0,
         "ortg": 112.0, "drtg": 114.0, "efg_pct": 52.0, "tov_pct": 14.0,
         "source": "espn-public", "l5_wins": 2, "l5_losses": 3},
        {"team_abbr": "SAS", "as_of_date": "2026-12-14", "season": "2026-27",
         "gp": 26, "wins": 21, "losses": 5, "pts_pg": 116.0, "pace": 101.0,
         "ortg": 116.0, "drtg": 110.0, "efg_pct": 54.0, "tov_pct": 13.0,
         "source": "espn-public", "l5_wins": 4, "l5_losses": 1},
    ])
    db.upsert_games([{
        "game_id": GAME_ID, "game_date": GAME_DATE,
        "start_time": f"{GAME_DATE}T21:00:00",
        "home_abbr": "CLE", "away_abbr": "SAS", "status": "Scheduled",
        "source": "espn",
    }])
    if with_lines:
        for market, selection, line, odds in (
            ("spread", "home", 4.5, 1.95), ("spread", "away", -4.5, 1.87),
            ("total", "over", 225.5, 1.91), ("total", "under", 225.5, 1.91),
            ("ml", "home", None, 2.62), ("ml", "away", None, 1.52),
        ):
            db.save_market_line(GAME_ID, market, selection, line, odds, source="espn")


def _mini_db(tmp_path, monkeypatch, with_lines=False):
    path = tmp_path / "mini.db"
    db = Database(path)
    _seed(db, with_lines=with_lines)
    monkeypatch.setattr(web_app, "DB_PATH", path)
    return db


class TestHomepagePicksWithoutPersistedPrediction:
    def test_no_lines_no_prediction_serves_model_pick(self, tmp_path, monkeypatch):
        db = _mini_db(tmp_path, monkeypatch, with_lines=False)
        try:
            games = get_games_for_date(db, GAME_DATE)
            assert len(games) == 1
            picks = games[0]["two_picks"]
            assert picks, "sin líneas ni predicción, la tarjeta quedaba vacía"
            assert picks[0]["prob"] is not None
            assert picks[0]["market"] in ("ml", "spread", "total")
            # READ_ONLY-safe: no se persistió ninguna predicción.
            assert db.get_prediction(GAME_ID) is None
        finally:
            db.close()

    def test_with_lines_no_prediction_serves_total_and_side(self, tmp_path, monkeypatch):
        db = _mini_db(tmp_path, monkeypatch, with_lines=True)
        try:
            games = get_games_for_date(db, GAME_DATE)
            picks = games[0]["two_picks"]
            assert picks
            markets = [p["market"] for p in picks]
            assert "total" in markets  # total obligatorio con línea real
            assert any(p.get("odds") for p in picks)  # con cuota de mercado
            assert db.get_prediction(GAME_ID) is None
        finally:
            db.close()


def _mrow(market, selection, prob, ev, line=None, odds=1.91):
    return {"market": market, "selection": selection, "key": f"{market}:{selection}",
            "label": f"{market} {selection}", "prob": prob, "p_model": prob,
            "ev_pct": ev, "edge_novig": None, "model_delta": None, "line": line,
            "odds": odds, "market_line": line, "push": 0.0}


class TestGameCardFallbackAndBestEvNone:
    def test_card_fallback_when_analysis_two_picks_empty(self):
        game = {"game_id": "g1", "game_date": GAME_DATE,
                "start_time": f"{GAME_DATE}T21:00:00", "status": "Scheduled",
                "home_abbr": "CLE", "away_abbr": "SAS",
                "home_score": None, "away_score": None, "period": 0, "clock": "",
                "source": "espn", "lineups": {}}
        markets = [
            _mrow("ml", "away", 0.60, None, odds=1.52),
            _mrow("ml", "home", 0.40, None, odds=2.62),
            _mrow("spread", "away", 0.52, None, line=-4.5, odds=1.87),
            _mrow("total", "under", 0.58, None, line=225.5, odds=1.91),
            _mrow("total", "over", 0.42, None, line=225.5, odds=1.91),
        ]
        analysis = {
            "projection": {"exp_margin": -2.3, "exp_total": 221.7,
                           "home_pts": 109.0, "away_pts": 111.9},
            "probabilities": {"ml_home": 0.40, "ml_away": 0.60,
                              "spread_home": 0.48, "spread_away": 0.52,
                              "over": 0.42, "under": 0.58,
                              "home_tt_over": 0.5, "home_tt_under": 0.5,
                              "away_tt_over": 0.5, "away_tt_under": 0.5},
            "markets": markets, "market_lines": {},
            "features": {"home": {"wins": 10, "losses": 15, "inj_total": 0},
                         "away": {"wins": 21, "losses": 5, "inj_total": 0}},
            "injuries": [], "picks": markets, "two_picks": [],
        }
        card = _game_card(game, analysis, None)  # no debe explotar por ev_pct None
        assert card["best_ev"] is None
        assert card["two_picks"], "tarjeta sin picks pese a mercados con probabilidad"
        markets_out = [p["market"] for p in card["two_picks"]]
        assert "total" in markets_out
        assert any(m in ("ml", "spread") for m in markets_out)
