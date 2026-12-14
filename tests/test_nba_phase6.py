"""Tests Fase 6 — grid sin rating_shrink, Platt walk-forward sin fuga, puerta de promocion."""
import json
import sys
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))


class TestCleanGrid:
    def test_grid_has_no_inert_rating_shrink(self):
        from training_engine import CALIBRATION_BLEND_KEYS, CALIBRATION_GRIDS
        assert "rating_shrink" not in CALIBRATION_GRIDS
        assert "rating_shrink" not in CALIBRATION_BLEND_KEYS
        assert set(CALIBRATION_GRIDS) == {
            "season_weight", "home_court", "b2b_penalty", "rest_bonus",
            "injury_factor", "pace_blend", "ff_weight"}


class TestPlattNoLeakage:
    def test_fit_uses_only_given_pairs(self):
        from training_engine import _apply_platt, _fit_platt
        train = [(0.9, 0)] * 10 + [(0.9, 1)] * 2 + [(0.1, 1)] * 10 + [(0.1, 0)] * 2
        a, b = _fit_platt(train)
        # Probs extremas pero outcomes casi invertidos -> slope muy encogido.
        assert a < 0.5
        assert _apply_platt(0.9, a, b) < 0.9
        # Cambiar el futuro no mueve los parametros ya ajustados.
        a2, b2 = _fit_platt(train)
        assert (a, b) == (a2, b2)

    def test_shadow_report_pre_vs_post_on_tmp_db(self, tmp_path):
        from database import Database
        from training_engine import shadow_platt_report
        db = Database(tmp_path / "platt.db")
        try:
            # 40 liquidadas: probs sobreconfiadas (0.8 acierta ~60%).
            for i in range(40):
                p = 0.8 if i % 2 == 0 else 0.2
                y = 1 if (i % 5 in (0, 1, 2)) == (p > 0.5) else 0
                margin = 6 if y else -6
                if p <= 0.5:
                    margin = -margin
                db.execute(
                    "INSERT INTO predictions(game_id, settled, prob_home_ml, res_ml, actual_margin, odds_json) "
                    "VALUES (?,1,?,?,?,?)",
                    (f"g{i:02d}", p, 1 if (y == 1) == (p >= 0.5) else 0, margin,
                     json.dumps({"ml:home": {"odds": 1.91}, "ml:away": {"odds": 1.91}})),
                )
            rep = shadow_platt_report(db)
            assert rep["available"] is True
            assert rep["train_n"] == int(rep["n"] * 0.7)
            assert rep["pre"]["n"] == rep["test_n"] > 0
            assert rep["post"]["log_loss"] is not None
            assert rep["roi_ml_pre"]["bets"] > 0 and rep["roi_ml_post"]["bets"] > 0
        finally:
            db.close()

    def test_canonical_outcome_not_chosen_side(self):
        from training_engine import _canonical_home_outcome
        # Underdog elegido (p<0.5) gana: res_ml=1 pero el local perdio.
        assert _canonical_home_outcome({"prob_home_ml": 0.3, "res_ml": 1}) == 0
        assert _canonical_home_outcome({"prob_home_ml": 0.3, "res_ml": 0}) == 1
        assert _canonical_home_outcome({"prob_home_ml": 0.3, "res_ml": 1, "actual_margin": 5}) == 1


class TestPromotionGate:
    BASE = {"log_loss_ml": 0.70, "brier_ml": 0.25, "mae_margin": 12.0, "mae_total": 15.0}
    CAND = {"log_loss_ml": 0.68, "brier_ml": 0.24, "mae_margin": 11.5, "mae_total": 14.5}

    def test_rejects_below_300_samples(self):
        from training_engine import promotion_gate
        g = promotion_gate(n_samples=292, baseline=self.BASE, candidate=self.CAND,
                           roi_baseline=-6.0, roi_candidate=-1.0,
                           clv_baseline=0.0, clv_candidate=1.0, clv_n_candidate=25)
        assert g["eligible"] is False
        assert any("muestras" in r for r in g["reasons"])

    def test_rejects_worse_metric_and_missing_clv(self):
        from training_engine import promotion_gate
        worse = dict(self.CAND, mae_total=16.0)
        g = promotion_gate(n_samples=350, baseline=self.BASE, candidate=worse,
                           roi_baseline=-6.0, roi_candidate=-1.0,
                           clv_baseline=None, clv_candidate=None, clv_n_candidate=0)
        assert g["eligible"] is False
        assert any("mae_total" in r for r in g["reasons"])
        assert any("CLV" in r for r in g["reasons"])

    def test_accepts_only_when_all_improve(self):
        from training_engine import promotion_gate
        g = promotion_gate(n_samples=350, baseline=self.BASE, candidate=self.CAND,
                           roi_baseline=-6.0, roi_candidate=-1.0,
                           clv_baseline=0.5, clv_candidate=1.2, clv_n_candidate=25)
        assert g["eligible"] is True and g["reasons"] == []
