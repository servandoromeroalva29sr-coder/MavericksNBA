import unittest
from threading import Lock
from unittest.mock import patch

from training_engine import performance_report, settle_predictions
from web_app import Dashboard, _final_prediction_picks, _prediction_outcomes


class _FinalGameDatabase:
    def __init__(self, prediction, game):
        self.prediction = {
            "game_id": "game-1",
            "game_date": "2026-11-22",
            "features": {},
            "exp_margin": 3.0,
            "exp_total": 210.0,
            "home_pts": 108.0,
            "away_pts": 102.0,
            "prob_home_ml": 0.62,
            "prob_away_ml": 0.38,
            "prob_home_spread": 0.55,
            "prob_away_spread": 0.45,
            "prob_over": 0.6,
            "prob_under": 0.4,
            "prob_home_tt_over": 0.55,
            "prob_home_tt_under": 0.45,
            "prob_away_tt_over": 0.52,
            "prob_away_tt_under": 0.48,
        }
        self.prediction.update(prediction)
        self.game = {"status": "Final", "home_score": 108, "away_score": 102}
        self.game.update(game)
        self.settled = None

    def get_unsettled_predictions(self):
        return [self.prediction]

    def get_game(self, _game_id):
        return self.game

    def get_active_weights(self):
        return {}

    def mark_prediction_settled(self, _game_id, results):
        self.settled = results

    def save_training_sample(self, _sample):
        pass


class _PerformanceDatabase:
    def get_performance_summary(self):
        return {"n_games": 1}

    def get_active_weights(self):
        return {"version": 3}

    def get_weight_history(self, _limit):
        return [{"version": 3, "created_at": "2026-11-22 12:00:00"}]

    def get_market_performance(self):
        return [{
            "game_id": "game-1",
            "game_date": "2026-11-22",
            "home_abbr": "ATL",
            "away_abbr": "DET",
            "home_score": 108,
            "away_score": 102,
            "prob_home_ml": 0.62,
            "prob_away_ml": 0.38,
            "prob_home_spread": 0.55,
            "prob_away_spread": 0.45,
            "prob_over": 0.6,
            "prob_under": 0.4,
            "prob_home_tt_over": 0.55,
            "prob_home_tt_under": 0.45,
            "prob_away_tt_over": 0.52,
            "prob_away_tt_under": 0.48,
            "spread_line": None,
            "total_line": 205.5,
            "home_tt_line": None,
            "away_tt_line": 100.5,
            "res_ml": 1,
            "res_spread": 1,
            "res_total": 0,
            "res_home_tt": 1,
            "res_away_tt": -1,
        }]

    def count_training_samples(self):
        return 12


class _FinalRefreshDatabase:
    def get_games(self, _game_date, days=1):
        return [{"game_id": "game-1", "status": "Final"}]

    def get_unsettled_predictions(self):
        return [{
            "game_id": "game-1",
            "status": "Final",
            "home_score": 108,
            "away_score": 102,
        }]

    def set_meta(self, key, value):
        pass

    def get_daily_top3(self, game_date):
        return None


class PredictionSettlementTests(unittest.TestCase):
    def test_missing_market_lines_are_not_scored_as_suggested_lines(self):
        db = _FinalGameDatabase({}, {})

        result = settle_predictions(db)

        self.assertEqual(result["settled"], 1)
        self.assertEqual(db.settled["res_ml"], 1)
        self.assertIsNone(db.settled["res_spread"])
        self.assertIsNone(db.settled["res_total"])
        self.assertIsNone(db.settled["res_home_tt"])
        self.assertIsNone(db.settled["res_away_tt"])

    def test_actual_market_lines_are_scored_against_final_score(self):
        db = _FinalGameDatabase(
            {
                "spread_line": -2.5,
                "total_line": 205.5,
                "home_tt_line": 104.5,
                "away_tt_line": 100.5,
            },
            {},
        )

        settle_predictions(db)

        self.assertEqual(db.settled["res_spread"], 1)
        self.assertEqual(db.settled["res_total"], 1)
        self.assertEqual(db.settled["res_home_tt"], 1)
        self.assertEqual(db.settled["res_away_tt"], 1)

    def test_dashboard_marks_hit_miss_push_and_unpriced_markets(self):
        prediction = {
            "settled": 1,
            "prob_home_ml": 0.62,
            "prob_away_ml": 0.38,
            "prob_home_spread": 0.55,
            "prob_away_spread": 0.45,
            "prob_over": 0.6,
            "prob_under": 0.4,
            "prob_home_tt_over": 0.55,
            "prob_home_tt_under": 0.45,
            "prob_away_tt_over": 0.52,
            "prob_away_tt_under": 0.48,
            "spread_line": None,
            "total_line": 205.5,
            "home_tt_line": None,
            "away_tt_line": 100.5,
            "res_ml": 1,
            "res_spread": 1,
            "res_total": 0,
            "res_home_tt": 1,
            "res_away_tt": -1,
        }

        result = _prediction_outcomes(prediction, "ATL", "DET", 108, 102)
        outcomes = {row["market"]: row["result"] for row in result["outcomes"]}

        self.assertEqual(result["score"], "102–108")
        self.assertEqual(outcomes["ml"], "hit")
        self.assertEqual(outcomes["spread"], "not_evaluated")
        self.assertEqual(outcomes["total"], "miss")
        self.assertEqual(outcomes["tt_away"], "push")
        self.assertEqual(result["hits"], 1)
        self.assertEqual(result["evaluated"], 3)

    def test_final_game_cards_keep_the_saved_pre_game_selection(self):
        prediction = {
            "settled": 1,
            "exp_margin": -3.0,
            "exp_total": 211.0,
            "home_pts": 104.0,
            "away_pts": 107.0,
            "prob_home_ml": 0.38,
            "prob_away_ml": 0.62,
            "prob_home_spread": 0.46,
            "prob_away_spread": 0.54,
            "prob_over": 0.68,
            "prob_under": 0.32,
            "prob_home_tt_over": 0.5,
            "prob_home_tt_under": 0.5,
            "prob_away_tt_over": 0.5,
            "prob_away_tt_under": 0.5,
            "spread_line": -2.5,
            "total_line": 205.5,
            "home_tt_line": None,
            "away_tt_line": None,
            "odds": {},
            "ev": {},
            "res_ml": 1,
            "res_spread": 1,
            "res_total": 1,
            "res_home_tt": None,
            "res_away_tt": None,
        }
        game = {
            "home_abbr": "ATL",
            "away_abbr": "DET",
            "home_score": 108,
            "away_score": 102,
        }
        settlement = _prediction_outcomes(prediction, "ATL", "DET", 108, 102)

        picks = _final_prediction_picks(game, prediction, settlement)

        self.assertIn("DET Moneyline", picks[0]["conclusion"])
        self.assertIn("DET Spread +2.5", picks[1]["conclusion"])
        self.assertTrue(picks[2]["conclusion"].startswith("OVER 205.5"))
        self.assertIn("sin línea real", picks[3]["detail"])

    def test_refresh_retries_final_unsettled_predictions_without_status_transition(self):
        dashboard = object.__new__(Dashboard)
        dashboard.db = _FinalRefreshDatabase()
        dashboard.connector = type(
            "Connector", (), {"refresh_scores": lambda self, *_args, **_kwargs: {}}
        )()
        dashboard._refresh_lock = Lock()
        dashboard._refreshing = True
        dashboard._last_attempt = 0.0
        dashboard._refresh_result = {}
        dashboard._refresh_error = None

        with patch("web_app.close_and_learn") as close_and_learn:
            dashboard._refresh_worker()

        close_and_learn.assert_called_once()

    def test_recent_report_contains_selected_picks_and_outcomes(self):
        report = performance_report(_PerformanceDatabase())

        self.assertEqual(report["recent"][0]["score"], "102–108")
        # Exactamente 2 picks por partido (Total + mejor Lado), liquidados X/2.
        self.assertEqual(report["recent"][0]["evaluated"], 2)
        self.assertEqual(report["recent"][0]["hits"], 2)
        picks = {pick["market"]: pick for pick in report["recent"][0]["picks"]}
        self.assertEqual(picks["ml"]["result"], "hit")
        self.assertEqual(picks["total"]["label"], "OVER 205.5")
        self.assertEqual(picks["total"]["result"], "hit")
        self.assertNotIn("spread", picks)
        self.assertEqual(report["learning"]["version"], 3)
        self.assertIsNone(report["detail"]["acc_spread"])
        self.assertIsNone(report["detail"]["acc_tt"])


if __name__ == "__main__":
    unittest.main()
