"""Tests unitarios Fase 3 — MAVERICKS 3.0
Valida: probabilidades [0,1], EV sin línea, ausencia de player props, liquidación.
"""
import math
import sqlite3
import sys
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from model_engine import (  # noqa: E402
    aggregate_injuries,
    market_probabilities,
    normal_cdf,
    project,
    settle_market_result,
)


class TestProbabilities:
    def test_probabilities_in_range(self):
        proj = {"exp_margin": -5.0, "exp_total": 220.0, "home_pts": 110.0, "away_pts": 115.0}
        lines = {"spread_home": -3.5, "total": 218.5}
        probs = market_probabilities(proj, lines)
        for key in ("ml_home", "ml_away", "spread_home", "spread_away", "over", "under"):
            val = probs.get(key)
            if val is not None:
                assert 0.0 <= val <= 1.0, f"{key}={val} fuera de [0,1]"

    def test_probabilities_sum_to_one(self):
        proj = {"exp_margin": -5.0, "exp_total": 220.0}
        probs = market_probabilities(proj, None)
        assert abs(probs["ml_home"] + probs["ml_away"] - 1.0) < 0.01
        assert abs(probs["over"] + probs["under"] - 1.0) < 0.05

    def test_normal_cdf_bounds(self):
        assert normal_cdf(0) == pytest.approx(0.5, abs=1e-4)
        assert normal_cdf(10) > 0.99
        assert normal_cdf(-10) < 0.01


class TestEVWithoutLine:
    def test_ev_no_line_returns_none(self):
        ev = settle_market_result(0.6, 100.0, None, "over", "total")
        assert ev is None or ev == 0

    def test_settle_total_hit(self):
        res = settle_market_result(0.6, 220.0, 218.5, "over", "total")
        assert res == 1

    def test_settle_total_miss(self):
        res = settle_market_result(0.6, 215.0, 218.5, "over", "total")
        assert res == 0

    def test_settle_spread_hit(self):
        res = settle_market_result(0.55, 5.0, -3.5, "home", "spread")
        assert res == 1


class TestInjuryImpact:
    def test_aggregate_out_player(self):
        injuries = [{"team_abbr": "BOS", "player_name": "Star", "status": "out",
                     "impact_pts": 3.0, "off_impact_pts": 1.44, "def_impact_pts": 1.56}]
        agg = aggregate_injuries(injuries, "BOS")
        assert agg["total"] > 0
        assert agg["off"] > 0
        assert agg["def"] > 0

    def test_no_injuries_returns_zero(self):
        agg = aggregate_injuries([], "BOS")
        assert agg["total"] == 0.0

    def test_projection_with_injuries_reduces_margin(self):
        base = {"home": {"pts_pg": 115, "pace": 99, "ortg": 113, "drtg": 112},
                "away": {"pts_pg": 110, "pace": 99, "ortg": 110, "drtg": 115},
                "home_rest": 2, "away_rest": 1}
        with_inj = dict(base)
        with_inj["home"] = dict(base["home"], inj_off_pts=3.0, inj_def_pts=3.0)
        p1 = project(base)
        p2 = project(with_inj)
        assert p2["exp_margin"] < p1["exp_margin"]


class TestNoPlayerProps:
    def test_only_team_markets(self):
        conn = sqlite3.connect(str(BASE_DIR / "nba_analytics.db"))
        markets = [r[0] for r in conn.execute("SELECT DISTINCT market FROM market_lines").fetchall()]
        conn.close()
        allowed = {"ml", "spread", "total"}
        for m in markets:
            assert m in allowed, f"mercado no permitido: {m}"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))