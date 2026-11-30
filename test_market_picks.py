import unittest

from analytics_service import _clear_picks, _market_summary, _primary_market_picks
from model_engine import market_probabilities, parlay_metrics


class MarketPickTests(unittest.TestCase):
    def setUp(self):
        self.game = {"home_abbr": "ATL", "away_abbr": "DET"}
        self.projection = {
            "exp_margin": -3.52,
            "exp_total": 232.48,
            "home_pts": 114.48,
            "away_pts": 118.0,
        }
        self.probabilities = {
            "ml_home": 0.3671,
            "ml_away": 0.6329,
            "market_lines": {
                "spread_home": True,
                "total": True,
                "home_tt": False,
                "away_tt": False,
            },
        }
        self.markets = [
            self._row("ml", "home", "ATL Moneyline", 0.3671, odds=2.14),
            self._row("ml", "away", "DET Moneyline", 0.6329, odds=1.7407),
            self._row("spread", "home", "ATL Spread +2.5", 0.4608, line=2.5,
                      market_line=True, model_delta=-1.02),
            self._row("spread", "away", "DET Spread -2.5", 0.5392, line=-2.5,
                      market_line=True, model_delta=1.02, odds=1.9434,
                      ev_pct=4.8, implied=51.5, odds_input="-106"),
            self._row("total", "over", "Over 224.5", 0.691, line=224.5,
                      market_line=True, model_delta=7.98, odds=1.9259,
                      ev_pct=33.1, implied=51.9, odds_input="-108"),
            self._row("total", "under", "Under 224.5", 0.309, line=224.5,
                      market_line=True, model_delta=-7.98),
            self._row("tt_home", "over", "ATL Team Total Over 114.5", 0.499,
                      line=114.5),
            self._row("tt_home", "under", "ATL Team Total Under 114.5", 0.501,
                      line=114.5),
            self._row("tt_away", "over", "DET Team Total Over 118.0", 0.485,
                      line=118.0),
            self._row("tt_away", "under", "DET Team Total Under 118.0", 0.485,
                      line=118.0),
        ]
        self.lines = {"spread_home": 2.5, "total": 224.5}

    @staticmethod
    def _row(market, selection, label, prob, **overrides):
        row = {
            "market": market,
            "selection": selection,
            "label": label,
            "prob": prob,
            "market_line": False,
            "odds": None,
            "odds_input": "",
            "implied": None,
            "ev_pct": None,
        }
        row.update(overrides)
        return row

    def test_total_pick_displays_side_probability_and_value(self):
        picks = _clear_picks(
            self.game, self.projection, self.probabilities, self.markets, self.lines
        )
        total = next(pick for pick in picks if pick["market"] == "total")

        self.assertTrue(total["conclusion"].startswith("OVER 224.5"))
        self.assertIn("69.1%", total["conclusion"])
        self.assertIn("+8.0 pts", total["detail"])
        self.assertIn("EV +33.1%", total["detail"])

    def test_spread_uses_covering_side_and_correct_delta(self):
        picks = _clear_picks(
            self.game, self.projection, self.probabilities, self.markets, self.lines
        )
        spread = next(pick for pick in picks if pick["market"] == "spread")
        summary = _market_summary(
            self.game, self.projection, self.probabilities, self.markets, self.lines
        )

        self.assertTrue(spread["conclusion"].startswith("DET Spread -2.5"))
        self.assertIn("+1.0 pts", spread["detail"])
        self.assertIn("+1.0 pts", summary["blocks"][1]["detail"])

    def test_missing_total_line_does_not_create_over_under_pick(self):
        markets = [
            {**row, "market_line": False} if row["market"] == "total" else row
            for row in self.markets
        ]
        picks = _clear_picks(
            self.game, self.projection, self.probabilities, markets, {}
        )
        total = next(pick for pick in picks if pick["market"] == "total")

        self.assertIsNone(total["probability"])
        self.assertIn("no se asigna Over/Under", total["detail"])
        self.assertIn("Team Total no publicada", picks[3]["detail"])

    def test_published_team_total_gets_its_own_probability(self):
        markets = []
        for row in self.markets:
            if row["market"] == "tt_home":
                row = {**row, "market_line": True}
                if row["selection"] == "over":
                    row.update(
                        label="ATL Team Total Over 110.5",
                        line=110.5,
                        prob=0.58,
                        model_delta=3.98,
                        odds=1.9,
                        odds_input="-111",
                        implied=0.526,
                        ev_pct=10.2,
                    )
                else:
                    row.update(label="ATL Team Total Under 110.5", line=110.5)
            markets.append(row)
        picks = _clear_picks(
            self.game,
            self.projection,
            self.probabilities,
            markets,
            {**self.lines, "home_tt": 110.5},
        )
        team_totals = next(pick for pick in picks if pick["market"] == "team_totals")

        self.assertIn("ATL OVER 110.5 · 58.0%", team_totals["conclusion"])
        self.assertIn("EV +10.2%", team_totals["value_detail"])

    def test_primary_view_returns_two_supported_team_markets_only(self):
        picks = _clear_picks(
            self.game, self.projection, self.probabilities, self.markets, self.lines
        )

        primary = _primary_market_picks(picks, self.projection)

        self.assertEqual(len(primary), 2)
        self.assertEqual(primary[0]["market"], "total")
        # El ranking por EV puede preferir el spread con +EV frente a un ML sin
        # valor; lo que se exige es que sean mercados de equipo respaldados.
        self.assertTrue(
            {pick["market"] for pick in primary} <= {"ml", "spread", "total"}
        )
        self.assertNotIn("team_totals", {pick["market"] for pick in primary})

    def test_close_game_does_not_force_moneyline_or_spread(self):
        picks = [
            {"market": "ml", "probability": 0.52, "market_line": True},
            {"market": "spread", "probability": 0.54, "market_line": True},
            {"market": "total", "probability": 0.70, "market_line": True, "model_delta": 5.0},
        ]

        primary = _primary_market_picks(picks, {"exp_margin": 1.0})

        self.assertEqual([pick["market"] for pick in primary], ["total"])

    def test_model_probabilities_are_capped_and_complementary(self):
        probabilities = market_probabilities(
            {"exp_margin": 100.0, "exp_total": 300.0, "home_pts": 160.0, "away_pts": 140.0},
            {"spread_home": -8.5, "total": 215.0, "home_tt": 110.5, "away_tt": 105.5},
            {"margin_sd": 5.0, "total_sd": 8.0, "team_total_sd": 5.0},
        )

        self.assertLessEqual(probabilities["ml_home"], 0.70)
        self.assertGreaterEqual(probabilities["ml_away"], 0.30)
        self.assertAlmostEqual(probabilities["ml_home"] + probabilities["ml_away"], 1.0)
        self.assertTrue(all(
            0.25 <= probabilities[key] <= 0.70
            for key in ("ml_home", "ml_away", "spread_home", "spread_away",
                        "over", "under", "home_tt_over", "home_tt_under",
                        "away_tt_over", "away_tt_under")
        ))

    def test_parlay_warns_about_opposite_moneyline_and_spread_sides(self):
        result = parlay_metrics([
            {
                "game_id": "same-game",
                "market": "ml",
                "selection": "home",
                "prob": 0.99,
                "odds": 1.91,
                "label": "Local ML",
            },
            {
                "game_id": "same-game",
                "market": "spread",
                "selection": "away",
                "prob": 0.99,
                "odds": 1.91,
                "label": "Visitante Spread",
            },
        ])

        self.assertTrue(any("Lados opuestos" in warning for warning in result["warnings"]))
        self.assertTrue(all(leg["prob"] <= 0.70 for leg in result["legs"]))


if __name__ == "__main__":
    unittest.main()
