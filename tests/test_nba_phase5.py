"""Tests Fase 5 — ventana de cierre (game_date+start_time), ai_agent int,
ROI/CLV shadow sin inventar cuotas y diagnostico de calibracion."""
import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))


class TestClosingWindowParsing:
    def _setup(self, tmp_path, start_time, gid="gc1", game_date=None):
        from config import local_now
        from database import Database
        db = Database(tmp_path / "mini.db")
        today = game_date or local_now().date().isoformat()
        db.upsert_games([{"game_id": gid, "game_date": today, "start_time": start_time,
                          "home_abbr": "MIL", "away_abbr": "PHI", "status": "Scheduled",
                          "source": "espn"}])
        db.save_market_line(gid, "spread", "home", -5.5, 1.91, source="espn_core")
        db.execute("INSERT INTO predictions(game_id) VALUES (?)", (gid,))
        return db

    def test_time_only_start_time_within_window_captured(self, tmp_path):
        from config import local_now
        soon = local_now() + timedelta(minutes=15)
        start = soon.strftime("%H:%M")
        db = self._setup(tmp_path, start, game_date=soon.date().isoformat())
        try:
            assert db.capture_closing_for_scheduled() >= 1
            lines = db.get_market_lines("gc1")
            assert lines["spread:home_closing"]["is_closing"] == 1
            assert lines["spread:home_closing"]["source"].endswith("+closing_capture")
            pred = db.query_one("SELECT closing_spread FROM predictions WHERE game_id='gc1'")
            assert pred["closing_spread"] == -5.5
        finally:
            db.close()

    def test_full_iso_far_future_not_captured(self, tmp_path):
        from config import local_now
        start = (local_now() + timedelta(hours=5)).isoformat()
        db = self._setup(tmp_path, start)
        try:
            assert db.capture_closing_for_scheduled() == 0
        finally:
            db.close()

    def test_unparseable_start_time_skipped_without_crash(self, tmp_path):
        db = self._setup(tmp_path, "TBD")
        try:
            assert db.capture_closing_for_scheduled() == 0
        finally:
            db.close()


class TestMarketHistorySchema:
    def test_fresh_database_supports_market_history_queries(self, tmp_path):
        from database import Database

        db = Database(tmp_path / "fresh.db")
        try:
            assert db.get_market_consensus("missing-game") == {}
            assert db.get_market_lines_history("missing-game") == []
            db.upsert_games([{
                "game_id": "utc-game", "game_date": "2026-12-16",
                "start_time": "2026-12-16T20:00:00",
                "start_time_utc": "2026-12-17T00:00:00Z",
                "home_abbr": "BOS", "away_abbr": "WAS",
            }])
            assert db.get_games("2026-12-16")[0]["start_time_utc"] == "2026-12-17T00:00:00Z"
        finally:
            db.close()


class TestAiAgentIntReturn:
    def test_maintain_handles_int_closing(self, monkeypatch):
        import ai_agent
        import training_engine

        class StubDB:
            def capture_closing_for_scheduled(self):
                return 3

        monkeypatch.setattr(training_engine, "settle_predictions", lambda db: {"settled": 0})
        monkeypatch.setattr(ai_agent, "master_agent", lambda db: {}, raising=False)
        rep = ai_agent.maintain(StubDB())
        assert rep["last_actions"]["closing"] == 3
        assert "closing_error" not in rep["last_actions"]


def _insert_pred(db, gid, odds, probs, res):
    cols = ["game_id", "settled", "actual_margin", "actual_total", "spread_line", "total_line",
            "home_tt_line", "away_tt_line", "prob_home_ml", "prob_away_ml", "prob_home_spread",
            "prob_away_spread", "prob_over", "prob_under", "prob_home_tt_over",
            "prob_home_tt_under", "prob_away_tt_over", "prob_away_tt_under",
            "res_ml", "res_spread", "res_total", "res_home_tt", "res_away_tt", "odds_json"]
    vals = [gid, 1, res["margin"], res["total"], -5.5, 224.5, 112.0, 110.0,
            probs["ml_home"], probs["ml_away"], probs["spread_home"], probs["spread_away"],
            probs["over"], probs["under"], probs["htt_over"], probs["htt_under"],
            probs["att_over"], probs["att_under"],
            res["ml"], res["spread"], res["total_r"], res["htt"], res["att"],
            json.dumps(odds)]
    db.execute(
        f"INSERT INTO predictions ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", vals)


class TestShadowRoi:
    def test_roi_and_real_clv_only_with_saved_odds(self, tmp_path):
        from database import Database
        from training_engine import shadow_calibration_diagnostics, shadow_roi_report
        db = Database(tmp_path / "roi.db")
        try:
            probs = {"ml_home": 0.65, "ml_away": 0.35, "spread_home": 0.40, "spread_away": 0.60,
                     "over": 0.55, "under": 0.45, "htt_over": 0.50, "htt_under": 0.50,
                     "att_over": 0.50, "att_under": 0.50}
            res = {"margin": 8, "total": 226.0, "ml": 1, "spread": 0, "total_r": 1, "htt": 0, "att": 0}
            odds = {"ml:home": {"odds": 1.91}, "ml:away": {"odds": 1.91},
                    "spread:home": {"odds": 1.91}, "spread:away": {"odds": 1.91},
                    "total:over": {"odds": 2.00}, "total:under": {"odds": 1.91}}
            _insert_pred(db, "2026-11-01:MIL@PHI", odds, probs, res)
            # Juego 2 sin cuotas guardadas: se omite y se cuenta, nunca se inventa.
            _insert_pred(db, "2026-11-02:MIL@PHI", {}, probs, res)
            # Cierre real decimal para el juego 1 (ml) en market_lines
            db.save_market_line("2026-11-01:MIL@PHI", "ml", "home_closing", None, 1.80,
                                source="espn_core_verified", is_closing=True)
            db.save_market_line("2026-11-01:MIL@PHI", "ml", "away_closing", None, 2.00,
                                source="espn_core_verified", is_closing=True)

            rep = shadow_roi_report(db)
            assert rep["available"] is True and rep["n_predictions"] == 2
            ml = rep["markets"]["ml"]
            assert ml["bets"] == 1 and ml["wins"] == 1
            assert ml["profit"] == pytest.approx(0.91)
            assert ml["roi_pct"] == pytest.approx(91.0)
            assert ml["skipped_no_odds"] == 1
            assert ml["clv_n_real"] == 1 and ml["avg_clv_pct"] is not None
            spread = rep["markets"]["spread"]
            # lado elegido away (0.60) con res_spread=0 -> pierde 1u
            assert spread["bets"] == 1 and spread["losses"] == 1 and spread["profit"] == pytest.approx(-1.0)
            total = rep["markets"]["total"]
            assert total["wins"] == 1 and total["profit"] == pytest.approx(1.00)

            diag = shadow_calibration_diagnostics(db)
            assert diag["available"] is True and diag["n"] == 2
            assert diag["ece"]["ml"] is not None
            assert diag["bins_ml"][6]["n"] == 2  # prob 0.65 cae en bin 0.6-0.7
        finally:
            db.close()
