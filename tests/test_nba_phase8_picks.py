"""Tests de selección de Total obligatorio y secundario NBA."""
import sys
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from analytics_service import _primary_market_picks, _pick_support_score  # noqa: E402


def _row(market, selection, prob, ev, edge, delta=None, line=None, odds=1.91):
    return {
        "market": market, "selection": selection, "key": f"{market}:{selection}",
        "label": f"{market} {selection}", "prob": prob, "p_model": prob,
        "ev_pct": ev, "edge_novig": edge, "model_delta": delta,
        "line": line, "odds": odds,
        "market_line": True if market != "ml" else None,
    }


class TestEqualWeight:
    def test_support_score_ignores_model_delta(self):
        ml = _row("ml", "home", 0.60, 10.0, 0.08)
        spread = _row("spread", "home", 0.60, 10.0, 0.08, delta=8.0, line=-3.5)
        # Antes el spread sumaba +3.6 por el delta; ahora puntuan igual.
        assert _pick_support_score(ml) == pytest.approx(_pick_support_score(spread))

    def test_ml_wins_side_slot_when_more_valuable(self):
        proj = {"exp_margin": 6.0, "exp_total": 230.0}
        rows = [
            _row("ml", "home", 0.62, 12.0, 0.10, odds=1.95),
            _row("ml", "away", 0.38, -20.0, -0.10, odds=1.95),
            _row("spread", "home", 0.60, 8.0, 0.06, delta=5.0, line=-3.5),
            _row("spread", "away", 0.40, -20.0, -0.06, delta=-5.0, line=3.5),
            _row("total", "over", 0.60, 9.0, 0.07, delta=10.0, line=220.0),
            _row("total", "under", 0.40, -20.0, -0.07, delta=-10.0, line=220.0),
        ]
        picks = _primary_market_picks(rows, proj, limit=2)
        markets = [p["market"] for p in picks]
        assert markets == ["total", "ml"]

    def test_spread_wins_side_slot_when_more_valuable(self):
        proj = {"exp_margin": 6.0, "exp_total": 230.0}
        rows = [
            _row("ml", "home", 0.58, 2.0, 0.03, odds=1.95),
            _row("ml", "away", 0.42, -20.0, -0.03, odds=1.95),
            _row("spread", "home", 0.66, 14.0, 0.12, delta=6.0, line=-2.5),
            _row("spread", "away", 0.34, -20.0, -0.12, delta=-6.0, line=2.5),
            _row("total", "over", 0.60, 9.0, 0.07, delta=10.0, line=220.0),
            _row("total", "under", 0.40, -20.0, -0.07, delta=-10.0, line=220.0),
        ]
        picks = _primary_market_picks(rows, proj, limit=2)
        markets = [p["market"] for p in picks]
        assert markets == ["total", "spread"]

    def test_symmetric_min_edge_gate_for_spread(self):
        proj = {"exp_margin": 6.0, "exp_total": 230.0}
        rows = [
            _row("ml", "home", 0.58, 2.0, 0.01, odds=1.95),          # edge <2pp: fuera
            _row("ml", "away", 0.42, -20.0, -0.01, odds=1.95),
            _row("spread", "home", 0.66, 14.0, 0.01, delta=6.0, line=-2.5),  # edge <2pp: fuera
            _row("spread", "away", 0.34, -20.0, -0.01, delta=-6.0, line=2.5),
            _row("total", "over", 0.60, 9.0, 0.07, delta=10.0, line=220.0),
            _row("total", "under", 0.40, -20.0, -0.07, delta=-10.0, line=220.0),
        ]
        picks = _primary_market_picks(rows, proj, limit=2)
        markets = [p["market"] for p in picks]
        assert markets == ["total", "spread"]
        assert picks[1]["informational"] is True

    def test_no_total_value_uses_informative_total_and_side(self):
        rows = [
            _row("total", "over", 0.48, -5.0, -0.02, line=220.0),
            _row("total", "under", 0.52, -5.0, 0.02, line=220.0),
            _row("ml", "home", 0.62, 12.0, 0.10, odds=1.95),
            _row("ml", "away", 0.38, -20.0, -0.10, odds=1.95),
        ]
        picks = _primary_market_picks(rows, limit=2)
        assert [p["market"] for p in picks] == ["total", "ml"]
        assert picks[0]["informational"] is True
        assert picks[1]["ev_pct"] > 0

    def test_missing_prices_still_returns_two_model_picks(self):
        rows = [
            _row("total", "over", 0.53, None, None, line=220.5, odds=None),
            _row("total", "under", 0.47, None, None, line=220.5, odds=None),
            _row("ml", "home", 0.61, None, None, odds=None),
            _row("ml", "away", 0.39, None, None, odds=None),
        ]
        picks = _primary_market_picks(rows, limit=2)
        assert [p["market"] for p in picks] == ["total", "ml"]
        assert all(p["odds_pending"] and p["ev_pending"] for p in picks)

    def test_incomplete_data_marks_candidate_sin_base_and_clears_ev(self):
        missing_fields = ["home.drtg", "away.l10_ortg"]
        rows = [
            {**_row("total", "over", 0.62, 18.4, 0.12, line=220.5),
             "data_complete": False, "missing_fields": missing_fields},
            {**_row("total", "under", 0.38, -20.0, -0.12, line=220.5),
             "data_complete": False, "missing_fields": missing_fields},
            {**_row("ml", "home", 0.64, 15.0, 0.11),
             "data_complete": False, "missing_fields": missing_fields},
            {**_row("ml", "away", 0.36, -20.0, -0.11),
             "data_complete": False, "missing_fields": missing_fields},
        ]

        picks = _primary_market_picks(rows, limit=2)

        assert len(picks) == 2
        assert all(pick["pick_status"].startswith("Sin base") for pick in picks)
        assert all(pick["ev_pct"] is None for pick in picks)
        assert all(pick["informational"] for pick in picks)
