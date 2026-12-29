import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import local_now  # noqa: E402
from database import Database  # noqa: E402
from training_engine import compute_clv_by_market, performance_report, settle_predictions  # noqa: E402


class TestClosingWindowAndFreezeSafety:
    def _seed_game(self, db: Database, gid: str, start_dt, status: str = "Scheduled"):
        db.upsert_games([{
            "game_id": gid,
            "game_date": start_dt.date().isoformat(),
            "start_time": start_dt.isoformat(),
            "home_abbr": "CHA",
            "away_abbr": "PHI",
            "status": status,
            "source": "espn",
        }])
        db.save_market_line(gid, "total", "over", 213.5, 1.93, source="espn", is_frozen=True)
        db.save_market_line(gid, "total", "under", 213.5, 1.89, source="espn", is_frozen=True)
        db.execute(
            "INSERT INTO predictions(game_id, total_line, odds_json, ev_json, is_frozen) VALUES (?, ?, ?, ?, 1)",
            (gid, 213.5, '{"total:over":{"odds":1.93}}', '{"total:over":0.031}'),
        )

    def test_window_captures_only_pre_30min_before_tipoff_and_preserves_frozen(self, tmp_path):
        db = Database(tmp_path / "clv_win.db")
        try:
            now = local_now()
            self._seed_game(db, "in_win", now + timedelta(minutes=15))
            self._seed_game(db, "too_early", now + timedelta(minutes=45))
            self._seed_game(db, "after_tip", now - timedelta(minutes=10))
            self._seed_game(db, "live_game", now + timedelta(minutes=10), status="In Progress")

            captured = db.capture_closing_for_scheduled()
            assert captured == 2  # total:over + total:under para in_win

            assert "total:over_closing" in db.get_market_lines("in_win")
            assert "total:over_closing" not in db.get_market_lines("too_early")
            assert "total:over_closing" not in db.get_market_lines("after_tip")
            assert "total:over_closing" not in db.get_market_lines("live_game")

            pred = db.query_one("SELECT is_frozen, odds_json, ev_json, closing_total FROM predictions WHERE game_id='in_win'")
            assert pred["is_frozen"] == 1
            assert pred["odds_json"] == '{"total:over":{"odds":1.93}}'
            assert pred["ev_json"] == '{"total:over":0.031}'
            assert pred["closing_total"] == 213.5
        finally:
            db.close()


class TestRealClvOnlyAndByMarket:
    def test_settle_predictions_excludes_synthetic_fallback_and_aggregates_real(self, tmp_path):
        db = Database(tmp_path / "clv_real.db")
        try:
            # Juego 1: Final con cierre REAL solo en total y ml, SIN cierre en spread
            db.upsert_games([{
                "game_id": "g_real",
                "game_date": "2026-12-20",
                "start_time": "2026-12-20T20:00:00",
                "home_abbr": "CHA",
                "away_abbr": "PHI",
                "status": "Final",
                "home_score": 112,
                "away_score": 106,
                "source": "espn",
            }])
            db.save_market_line("g_real", "total", "over_closing", 215.5, 1.85, source="espn+closing_capture", is_closing=True)
            db.save_market_line("g_real", "total", "under_closing", 215.5, 1.98, source="espn+closing_capture", is_closing=True)
            db.save_market_line("g_real", "ml", "home_closing", None, 1.80, source="espn+closing_capture", is_closing=True)
            db.save_market_line("g_real", "ml", "away_closing", None, 2.05, source="espn+closing_capture", is_closing=True)
            db.execute(
                """
                INSERT INTO predictions(
                    game_id, model_version, home_pts, away_pts, exp_margin, exp_total,
                    prob_home_ml, prob_away_ml, prob_home_spread, prob_away_spread,
                    prob_over, prob_under, spread_line, total_line,
                    closing_total, closing_ml_home, closing_ml_away,
                    odds_json, ev_json, is_frozen, settled
                ) VALUES (?, 1, 110, 108, 2.0, 218.0, 0.60, 0.40, 0.56, 0.44, 0.58, 0.42, -1.5, 214.5, 215.5, 1.80, 2.05, ?, '{}', 1, 0)
                """,
                (
                    "g_real",
                    json.dumps({
                        "total:over": {"odds": 1.95},
                        "total:under": {"odds": 1.87},
                        "spread:home": {"odds": 1.91},
                        "spread:away": {"odds": 1.91},
                        "ml:home": {"odds": 1.95},
                        "ml:away": {"odds": 1.90},
                    }),
                ),
            )
            res = settle_predictions(db)
            assert res["settled"] == 1

            pred = db.query_one("SELECT clv_total, clv_total_pct, clv_ml, clv_ml_pct, clv_spread, clv_spread_pct FROM predictions WHERE game_id='g_real'")
            assert pred["clv_total"] is not None
            assert pred["clv_ml"] is not None
            # Spread no tenía cierre real -> no se inventa CLV sintético (-110)
            assert pred["clv_spread"] is None
            assert pred["clv_spread_pct"] is None

            rep = performance_report(db)
            by_mkt = rep["clv_by_market"]
            assert by_mkt["total"]["n"] == 1 and by_mkt["total"]["mean_pct"] is not None
            assert by_mkt["ml"]["n"] == 1 and by_mkt["ml"]["mean_pct"] is not None
            assert by_mkt["spread"]["n"] == 0 and by_mkt["spread"]["mean_pct"] is None
        finally:
            db.close()

    def test_compute_clv_by_market_ignores_synthetic_historical_rows(self):
        rows = [
            # Fila con cierre real en total
            {"closing_total": 220.5, "clv_total_pct": 2.4, "clv_total_beat": 1},
            # Fila histórica con clv_spread_pct pero sin closing_spread -> ignorada
            {"closing_spread": None, "clv_spread_pct": 4.0, "clv_spread_beat": 1},
        ]
        out = compute_clv_by_market(rows)
        assert out["total"] == {"mean_pct": 2.4, "beat_pct": 100.0, "n": 1}
        assert out["spread"] == {"mean_pct": None, "beat_pct": None, "n": 0}
        assert out["ml"] == {"mean_pct": None, "beat_pct": None, "n": 0}
