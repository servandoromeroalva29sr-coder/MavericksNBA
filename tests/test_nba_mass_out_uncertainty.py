import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from analytics_service import _extract_frozen_picks  # noqa: E402
from config import DEFAULT_WEIGHTS  # noqa: E402
from model_engine import (  # noqa: E402
    aggregate_injuries,
    build_features,
    market_probabilities,
    project,
)
from web_app import _game_card  # noqa: E402


def _team_stats():
    return {
        "pace": 100.0,
        "ortg": 115.0,
        "drtg": 113.0,
        "efg_pct": 54.0,
        "tov_pct": 13.0,
        "orb_pct": 25.0,
        "ft_rate": 24.0,
        "opp_efg_pct": 53.0,
        "opp_tov_pct": 13.5,
        "opp_orb_pct": 24.5,
        "opp_ft_rate": 23.0,
        "games": 30,
    }


def _make_out_list(team_abbr: str, count: int, impact: float = 5.0):
    return [
        {
            "team_abbr": team_abbr,
            "player_name": f"{team_abbr}_Player_{i}",
            "status": "out",
            "impact_pts": impact,
            "is_key_player": True,
        }
        for i in range(count)
    ]


class TestMassOutVarianceCushion:
    def test_aggregate_injuries_preserves_13_cap_with_mass_outs(self):
        injs = _make_out_list("PHI", 6, impact=6.0)
        agg = aggregate_injuries(injs, "PHI")
        assert agg["total"] <= 13.0
        assert len(agg["details"]) == 6

    def test_normal_outs_no_cushion(self):
        game = {"home_abbr": "CHA", "away_abbr": "PHI"}
        injs = _make_out_list("CHA", 2, 3.0) + _make_out_list("PHI", 1, 3.0)
        feats = build_features(_team_stats(), _team_stats(), game, injuries=injs)
        proj = project(feats)
        assert proj["home_out_count"] == 2
        assert proj["away_out_count"] == 1
        assert proj["high_injury_uncertainty"] is False
        assert proj["margin_sd_extra"] == 0.0
        assert proj["total_sd_extra"] == 0.0

    def test_six_total_outs_triggers_bounded_cushion_and_widens_sd(self):
        game = {"home_abbr": "SAS", "away_abbr": "MIL"}
        injs = _make_out_list("SAS", 3, 3.0) + _make_out_list("MIL", 3, 3.0)
        feats = build_features(_team_stats(), _team_stats(), game, injuries=injs)
        proj = project(feats)
        assert proj["home_out_count"] == 3
        assert proj["away_out_count"] == 3
        assert proj["high_injury_uncertainty"] is True
        assert 0.0 < proj["margin_sd_extra"] <= 5.5
        assert 0.0 < proj["total_sd_extra"] <= 4.5

        base_proj = project(build_features(_team_stats(), _team_stats(), game, injuries=[]))
        probs_mass = market_probabilities(proj, lines={"total": proj["exp_total"] - 5.0})
        probs_base = market_probabilities(base_proj, lines={"total": proj["exp_total"] - 5.0})
        assert probs_mass["uncertainty"]["total_sd"] > probs_base["uncertainty"]["total_sd"]
        assert probs_mass["uncertainty"]["margin_sd"] > probs_base["uncertainty"]["margin_sd"]

    def test_four_outs_on_single_team_triggers_cushion_and_bounds(self):
        game = {"home_abbr": "LAC", "away_abbr": "DEN"}
        injs = _make_out_list("LAC", 4, 3.0)
        feats = build_features(_team_stats(), _team_stats(), game, injuries=injs)
        proj = project(feats)
        assert proj["home_out_count"] == 4
        assert proj["away_out_count"] == 0
        assert proj["high_injury_uncertainty"] is True
        assert 0.0 < proj["margin_sd_extra"] <= 5.5
        assert 0.0 < proj["total_sd_extra"] <= 4.5

        # Extremadamente masivo (10+10) sigue acotado al techo
        injs_extreme = _make_out_list("LAC", 10, 3.0) + _make_out_list("DEN", 10, 3.0)
        proj_extreme = project(build_features(_team_stats(), _team_stats(), game, injuries=injs_extreme))
        assert proj_extreme["margin_sd_extra"] <= 5.5
        assert proj_extreme["total_sd_extra"] <= 4.5

    def test_game_card_exposes_out_counts_and_flag(self):
        game = {
            "game_id": "401910166",
            "game_date": "2026-12-21",
            "start_time": "2026-12-21T20:00:00",
            "home_abbr": "SAS",
            "away_abbr": "MIL",
            "status": "Scheduled",
        }
        injs = _make_out_list("SAS", 4, 3.0) + _make_out_list("MIL", 2, 3.0)
        feats = build_features(_team_stats(), _team_stats(), game, injuries=injs)
        proj = project(feats)
        probs = market_probabilities(proj)
        analysis = {
            "projection": proj,
            "probabilities": probs,
            "markets": [],
            "market_lines": {},
            "picks": [],
            "two_picks": [],
            "features": feats,
            "injuries": injs,
            "market_summary": "",
            "market_analysis": {},
            "consensus": {},
            "line_history": [],
            "covers": {},
            "primary_picks": [],
        }
        card = _game_card(game, analysis, prediction=None)
        assert card["home_out_count"] == 4
        assert card["away_out_count"] == 2
        assert card["high_injury_uncertainty"] is True


class TestEvAboveCap:
    def test_stored_pair_picks_caps_ev_at_15_and_marks_review(self):
        stored = {
            "game_id": "401910159",
            "spread_line": 1.5,
            "total_line": 213.5,
            "prob_over": 0.55,
            "prob_under": 0.45,
            "prob_home_ml": 0.90,
            "prob_away_ml": 0.10,
            "prob_home_spread": 0.88,
            "prob_away_spread": 0.12,
            "odds_json": json.dumps({
                "total:over": {"odds": 1.93},
                "total:under": {"odds": 1.89},
                "ml:home": {"odds": 2.04},
                "ml:away": {"odds": 1.81},
                "spread:home": {"odds": 1.93},
                "spread:away": {"odds": 1.88},
            }),
            "ev_json": "{}",
        }
        picks = _extract_frozen_picks(
            stored,
            {"game_id": "401910159", "home_abbr": "CHA", "away_abbr": "PHI"},
            DEFAULT_WEIGHTS,
        )
        side_picks = [p for p in picks if p["market"] in ("ml", "spread")]
        assert side_picks
        capped = side_picks[0]
        assert capped["ev_pct"] == pytest.approx(15.0)
        assert capped["informational"] is True
        assert "EV atípico / Revisión" in capped["label"]
