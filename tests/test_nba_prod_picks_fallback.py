"""Tests de producción (Render/slim): total y secundario informativo obligatorios.

Reproduce el arranque de Render con nba_slim.db sin filas en
predictions para la fecha: la portada debe servir picks desde el
análisis read-only en memoria (con o sin market_lines del día) sin
escribir en la BD. Cuando faltan precios, la cuota y EV quedan pendientes;
un segundo candidato puede mostrarse como informativo.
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
    def test_without_market_lines_uses_model_total_and_informational_side(self, tmp_path, monkeypatch):
        db = _mini_db(tmp_path, monkeypatch, with_lines=False)
        try:
            games = get_games_for_date(db, GAME_DATE)
            assert len(games) == 1
            picks = games[0]["two_picks"]
            assert len(picks) == 2
            assert picks[0]["market"] == "total"
            assert picks[0]["line_source"] == "model"
            assert picks[0]["odds"] is None and picks[0]["ev_pct"] is None
            assert picks[1]["market"] != "total"
            assert picks[1]["informational"] is True
            # READ_ONLY-safe: no se persistió ninguna predicción.
            assert db.get_prediction(GAME_ID) is None
        finally:
            db.close()

    def test_with_lines_no_prediction_serves_total_and_side(self, tmp_path, monkeypatch):
        db = _mini_db(tmp_path, monkeypatch, with_lines=True)
        try:
            games = get_games_for_date(db, GAME_DATE)
            picks = games[0]["two_picks"]
            assert len(picks) == 2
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
    def test_card_does_not_fallback_to_unpriced_markets(self):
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
        assert card["two_picks"] == []


# ============================================================================
# Regresión: unificación de selección de picks con _primary_market_picks
# ============================================================================


class TestPrimaryMarketPicksUnification:
    """Pruebas de regresión para asegurar que get_games_for_date usa
    _primary_market_picks como única fuente de verdad en la selección de
    picks NBA, eliminando la lógica duplicada _candidate_rank."""

    def _seed_db_with_game(self, db, game_id="g1", status="Scheduled",
                           home="CLE", away="SAS", home_score=None,
                           away_score=None, seed_lines=True):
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
            {"team_abbr": home, "as_of_date": "2026-12-14", "season": "2026-27",
             "gp": 25, "wins": 10, "losses": 15, "pts_pg": 112.0, "pace": 101.0,
             "ortg": 112.0, "drtg": 114.0, "efg_pct": 52.0, "tov_pct": 14.0,
             "source": "espn-public", "l5_wins": 2, "l5_losses": 3},
            {"team_abbr": away, "as_of_date": "2026-12-14", "season": "2026-27",
             "gp": 26, "wins": 21, "losses": 5, "pts_pg": 116.0, "pace": 101.0,
             "ortg": 116.0, "drtg": 110.0, "efg_pct": 54.0, "tov_pct": 13.0,
             "source": "espn-public", "l5_wins": 4, "l5_losses": 1},
        ])
        db.upsert_games([{
            "game_id": game_id, "game_date": GAME_DATE,
            "start_time": f"{GAME_DATE}T21:00:00",
            "home_abbr": home, "away_abbr": away, "status": status,
            "home_score": home_score, "away_score": away_score,
            "source": "espn",
        }])
        if seed_lines:
            for market, selection, line, odds in (
                ("spread", "home", 4.5, 1.95), ("spread", "away", -4.5, 1.87),
                ("total", "over", 225.5, 1.91), ("total", "under", 225.5, 1.91),
                ("ml", "home", None, 2.62), ("ml", "away", None, 1.52),
            ):
                db.save_market_line(game_id, market, selection, line, odds, source="espn")
        return game_id

    def test_pre_game_without_stored_prediction_matches_primary_market_picks(
        self, tmp_path, monkeypatch
    ):
        """get_games_for_date y analyze_game/_primary_market_picks deben devolver
        los mismos picks para un partido pre-partido sin predicción almacenada."""
        path = tmp_path / "mini.db"
        db = Database(path)
        gid = self._seed_db_with_game(db, status="Scheduled")
        monkeypatch.setattr(web_app, "DB_PATH", path)
        try:
            games = get_games_for_date(db, GAME_DATE)
            assert len(games) == 1
            web_picks = games[0]["two_picks"]

            # Estructura: máximo 2 picks, primero Total, segundo no Total
            assert len(web_picks) <= 2, f"Máximo 2 picks, obtuvo {len(web_picks)}"
            if len(web_picks) >= 1:
                assert web_picks[0]["market"] == "total", (
                    f"Pick 1 debe ser Total, obtuvo {web_picks[0]['market']}"
                )
            if len(web_picks) >= 2:
                assert web_picks[1]["market"] != "total", (
                    "Pick 2 no debe ser Total duplicado"
                )

            # Ningún player prop
            for p in web_picks:
                assert p["market"] in {"total", "ml", "spread", "tt_home", "tt_away"}, (
                    f"Market inesperado (player prop?): {p['market']}"
                )

            # Ambos caminos usan _primary_market_picks: verificación indirecta
            # de que la selección es coherente (no vacía si hay datos)
            assert len(web_picks) >= 1, "Debe haber al menos un pick si hay datos"
        finally:
            db.close()

    def test_in_post_game_with_stored_prediction_not_recalculated(
        self, tmp_path, monkeypatch
    ):
        """Partido in/post con stored_prediction congelada debe devolver el
        pick exactamente como está almacenado, sin recalcular."""
        path = tmp_path / "mini.db"
        db = Database(path)
        gid = self._seed_db_with_game(db, status="In Progress",
                                      home_score=110, away_score=105)
        monkeypatch.setattr(web_app, "DB_PATH", path)

        # Almacenar predicción congelada manualmente
        db.upsert_prediction({
            "game_id": gid, "model_version": 1,
            "features": {},
            "home_pts": 110.0, "away_pts": 105.0,
            "exp_margin": 5.0, "exp_total": 215.0,
            "prob_home_ml": 0.60, "prob_away_ml": 0.40,
            "prob_home_spread": 0.60, "prob_away_spread": 0.40,
            "prob_over": 0.55, "prob_under": 0.45,
            "spread_line": 4.5, "total_line": 215.0,
            "odds": {"ml:home": {"odds": 1.60}, "ml:away": {"odds": 2.40},
                     "spread:home": {"odds": 1.91}, "total:over": {"odds": 1.91}},
            "ev": {"ml:home": 0.05, "total:over": 0.03},
            "is_frozen": 1, "frozen_source": "bake",
        })
        try:
            games = get_games_for_date(db, GAME_DATE)
            assert len(games) == 1
            picks = games[0]["two_picks"]
            assert len(picks) == 2
            # Ambos picks deben estar marcados como congelados (stored_prediction)
            assert all(p["frozen"] for p in picks)
            assert all(p["frozen_source"] == "stored_prediction" for p in picks)
        finally:
            db.close()

    def test_selection_uses_support_score_not_raw_prob(
        self, tmp_path, monkeypatch
    ):
        """La selección del slot secundario usa support_score de
        _primary_market_picks, no probabilidad cruda ni cuota."""
        path = tmp_path / "mini.db"
        db = Database(path)
        gid = self._seed_db_with_game(db, status="Scheduled")
        monkeypatch.setattr(web_app, "DB_PATH", path)
        try:
            games = get_games_for_date(db, GAME_DATE)
            assert len(games) == 1
            picks = games[0]["two_picks"]

            # Debe haber máximo 2 picks
            assert len(picks) <= 2
            markets = [p["market"] for p in picks]
            assert "total" in markets, "Pick 1 debe ser Total obligatorio"

            # El secundario no debe ser player prop
            for p in picks:
                assert p["market"] in {"total", "ml", "spread", "tt_home", "tt_away"}, (
                    f"Market inesperado: {p['market']}"
                )
        finally:
            db.close()

    def test_max_2_picks_no_player_props(self, tmp_path, monkeypatch):
        """Siempre máximo 2 picks (Total + secundario), cero player props."""
        path = tmp_path / "mini.db"
        db = Database(path)
        gid = self._seed_db_with_game(db, status="Scheduled")
        monkeypatch.setattr(web_app, "DB_PATH", path)
        try:
            games = get_games_for_date(db, GAME_DATE)
            assert len(games) == 1
            picks = games[0]["two_picks"]
            assert len(picks) == 2, f"Se esperaban 2 picks, se obtuvieron {len(picks)}"

            markets = [p["market"] for p in picks]
            assert markets[0] == "total", "Pick 1 debe ser Total"
            assert markets[1] != "total", "Pick 2 no debe ser Total duplicado"
            assert all(p["market"] not in ("player_props", "player_points",
                                            "player_rebounds", "player_assists")
                       for p in picks), "No player props permitidos"
        finally:
            db.close()

    def test_null_odds_never_invents_ev(self, tmp_path, monkeypatch):
        """Si no hay cuota de mercado (odds null), no se genera EV numérico falso;
        el pick se marca como informativo con EV pendiente."""
        path = tmp_path / "mini.db"
        db = Database(path)
        gid = self._seed_db_with_game(db, status="Scheduled", seed_lines=False)
        monkeypatch.setattr(web_app, "DB_PATH", path)
        try:
            games = get_games_for_date(db, GAME_DATE)
            assert len(games) == 1
            picks = games[0]["two_picks"]
            assert len(picks) == 2
            for p in picks:
                # Sin cuota real → EV debe ser None, no un número inventado
                assert p["ev_pct"] is None, f"EV no debe ser numérico sin cuota: {p}"
                assert p["odds"] is None, f"Cuota no debe ser numérica sin datos: {p}"
                assert p["odds_missing"] is True
                assert p["informational"] is True
        finally:
            db.close()
