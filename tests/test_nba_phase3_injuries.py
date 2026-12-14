"""Tests Fase 3 — bajas por uso/minutos/rotaciones (sin fugas as-of).

Fixtures con la forma REAL de boxscore_json:
players[].statistics[0].keys = [minutes, points,
fieldGoalsMade-fieldGoalsAttempted, threePoint..., freeThrows...,
rebounds, assists, turnovers, steals, blocks, offensiveRebounds,
defensiveRebounds, fouls, plusMinus] (verificado en BD).
"""
import copy
import sys
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from model_engine import (  # noqa: E402
    aggregate_injuries,
    aggregate_player_usage,
    build_features,
    normalize_player_name,
    parse_player_lines,
    project,
    usage_injury_profile,
)

KEYS = ["minutes", "points", "fieldGoalsMade-fieldGoalsAttempted",
        "threePointFieldGoalsMade-threePointFieldGoalsAttempted",
        "freeThrowsMade-freeThrowsAttempted", "rebounds", "assists",
        "turnovers", "steals", "blocks", "offensiveRebounds",
        "defensiveRebounds", "fouls", "plusMinus"]


def _athlete(name, stats):
    return {"athlete": {"displayName": name}, "stats": stats}


def _boxscore(star_minutes="33"):
    players = [
        _athlete("Star Player", [star_minutes, "25", "9-18", "3-8", "6-7", "6", "5", "2", "1", "1", "2", "4", "3", "+10"]),
        _athlete("Bench Player", ["12", "4", "1-4", "0-1", "2-2", "2", "1", "0", "0", "0", "0", "2", "1", "-3"]),
        _athlete("Filler One", ["30", "8", "3-8", "1-3", "1-2", "5", "2", "1", "0", "0", "1", "4", "2", "0"]),
        _athlete("Filler Two", ["30", "7", "2-7", "1-3", "2-2", "4", "1", "1", "1", "0", "1", "3", "2", "0"]),
        _athlete("Filler Three", ["30", "6", "2-6", "0-2", "2-3", "3", "1", "0", "0", "1", "0", "3", "2", "0"]),
    ]
    team_stats = [
        ("fieldGoalsMade-fieldGoalsAttempted", "40-90"),
        ("threePointFieldGoalsMade-threePointFieldGoalsAttempted", "10-30"),
        ("freeThrowsMade-freeThrowsAttempted", "20-25"),
        ("offensiveRebounds", "12"), ("defensiveRebounds", "28"),
        ("totalRebounds", "40"), ("turnovers", "14"), ("totalTurnovers", "14"),
    ]
    return {
        "teams": [{"team": {"abbreviation": "MIL"},
                   "statistics": [{"name": n, "displayValue": v} for n, v in team_stats]}],
        "players": [{"team": {"abbreviation": "MIL"},
                     "statistics": [{"names": [k.upper() for k in KEYS], "keys": KEYS, "athletes": players}]}],
    }


def _game(day, star_minutes="33"):
    return {"game_date": day, "home_abbr": "MIL", "away_abbr": "PHI",
            "home_score": 110, "away_score": 105, "boxscore": _boxscore(star_minutes)}


def _stats(**over):
    s = {"gp": 82, "wins": 50, "losses": 32, "pts_pg": 115.0, "opp_pts_pg": 110.0,
         "pace": 100.0, "ortg": 115.0, "drtg": 110.0, "net_rtg": 5.0}
    s.update(over)
    return s


class TestPlayerLines:
    def test_parse_raw_shape(self):
        lines = parse_player_lines(_boxscore(), "MIL")
        star = next(x for x in lines if x["name"] == "Star Player")
        assert star["minutes"] == 33.0 and star["pts"] == 25.0
        assert (star["fgm"], star["fga"]) == (9.0, 18.0)
        assert (star["ftm"], star["fta"]) == (6.0, 7.0)
        assert star["tov"] == 2.0 and star["oreb"] == 2.0 and star["partial"] is False

    def test_minutes_colon_format(self):
        lines = parse_player_lines(_boxscore(star_minutes="33:24"), "MIL")
        star = next(x for x in lines if x["name"] == "Star Player")
        assert star["minutes"] == pytest.approx(33.4)

    def test_partial_shape_marks_missing(self):
        box = {"box": [{"team": "MIL", "players": [{"name": "Star Player", "min": 33, "pts": 25, "fg": "9-18"}]}]}
        (star,) = parse_player_lines(box, "MIL")
        assert star["partial"] is True and star["tov"] is None and star["fta"] is None


class TestPlayerUsageAsOf:
    def test_aggregate_excludes_future_games(self):
        games = [_game("2026-11-01"), _game("2026-11-02"), _game("2026-11-03"), _game("2026-11-20")]
        agg = aggregate_player_usage(games, "MIL", before_date="2026-11-10")
        star = agg[normalize_player_name("Star Player")]
        assert star["gp"] == 3 and star["minutes_total"] == pytest.approx(99.0)
        assert star["poss_pg"] == pytest.approx(18 + 0.44 * 7 - 2 + 2)
        bench = agg[normalize_player_name("Bench Player")]
        assert star["minutes_share"] > bench["minutes_share"]
        assert 0 < star["minutes_share"] < 0.5

    def test_usage_profile_requires_minimum_sample(self):
        games = [_game("2026-11-01"), _game("2026-11-02"), _game("2026-11-03")]
        agg = aggregate_player_usage(games, "MIL", before_date="2026-11-10")
        prof = usage_injury_profile(agg[normalize_player_name("Star Player")])
        assert prof is not None and prof["impact_pts"] > 2.0
        assert prof["player_context"]["usage_source"] == "boxscore_history"
        assert prof["player_context"]["minutes_share_pct"] is not None
        # Bench: 36 minutos totales < minimo -> None (fallback por estatus).
        assert usage_injury_profile(agg[normalize_player_name("Bench Player")]) is None
        # GP<3 aunque sume minutos -> None.
        agg2 = aggregate_player_usage(games[:2], "MIL", before_date="2026-11-10")
        assert usage_injury_profile(agg2[normalize_player_name("Star Player")]) is None


class TestEnrichment:
    def test_enrich_replaces_flat_default_with_usage(self):
        from analytics_service import _enrich_injuries_with_usage

        class StubDB:
            def get_team_game_history(self, abbr, before_date=None, limit=82):
                return [_game("2026-11-03"), _game("2026-11-02"), _game("2026-11-01")]

        inj = {"team_abbr": "MIL", "player_name": "Star Player", "status": "out",
               "impact_pts": 3.0, "off_impact_pts": 2.16, "def_impact_pts": 0.84,
               "player_context": {}, "source": "espn"}
        out = _enrich_injuries_with_usage(StubDB(), [inj], "2026-11-10")
        assert out[0]["impact_pts"] != 3.0 and out[0]["impact_pts"] > 2.0
        assert out[0]["player_context"]["usage_source"] == "boxscore_history"
        assert out[0]["minutes_per_game"] == pytest.approx(33.0)

    def test_enrich_fallback_without_history_keeps_record(self):
        from analytics_service import _enrich_injuries_with_usage

        class EmptyDB:
            def get_team_game_history(self, abbr, before_date=None, limit=82):
                return []

        inj = {"team_abbr": "MIL", "player_name": "Star Player", "status": "out",
               "impact_pts": 3.0, "off_impact_pts": 2.16, "def_impact_pts": 0.84,
               "player_context": {}, "source": "espn"}
        assert _enrich_injuries_with_usage(EmptyDB(), [dict(inj)], "2026-11-10")[0] == inj


def _features(injuries):
    game = {"home_abbr": "MIL", "away_abbr": "PHI", "home_rest": 2, "away_rest": 2}
    return build_features(_stats(), _stats(), game, injuries=injuries)


class TestSingleLayerAndPace:
    def test_no_double_application_from_details(self):
        inj = [{"team_abbr": "MIL", "player_name": "Star Player", "status": "out",
                "impact_pts": 6.0, "off_impact_pts": 4.0, "def_impact_pts": 2.0,
                "player_context": {"minutes_share_pct": 13.0}}]
        feats = _features(inj)
        baseline = project(_features([]))
        # Si quedara la capa de rotacion, los detalles seguirian moviendo la
        # proyeccion aun con los agregados a cero. Consolidado: con los
        # agregados a cero el resultado vuelve al baseline sin bajas.
        zeroed = copy.deepcopy(feats)
        for side in ("home", "away"):
            zeroed[side]["inj_off_pts"] = 0.0
            zeroed[side]["inj_def_pts"] = 0.0
            zeroed[side]["inj_total"] = 0.0
            zeroed[side]["inj_minute_share"] = 0.0
            zeroed[side]["inj_uncertainty"] = 0.0
        assert project(zeroed)["home_pts"] == baseline["home_pts"]
        assert project(zeroed)["exp_total_regulation"] == baseline["exp_total_regulation"]
        assert project(feats)["exp_margin"] != baseline["exp_margin"]

    def test_pace_uses_lost_minute_share_not_flat_points(self):
        feats = _features([])
        base = project(feats)
        shared = copy.deepcopy(feats)
        shared["home"]["inj_minute_share"] = 0.13
        with_share = project(shared)
        assert with_share["possessions"] < base["possessions"]
        assert with_share["exp_total_regulation"] < base["exp_total_regulation"]

    def test_aggregate_minute_share_status_weighted(self):
        inj = [{"team_abbr": "MIL", "player_name": "Star Player", "status": "questionable",
                "impact_pts": 6.0, "off_impact_pts": 4.0, "def_impact_pts": 2.0,
                "player_context": {"minutes_share_pct": 13.0}}]
        agg = aggregate_injuries(inj, "MIL")
        # STATUS_IMPACT questionable = 0.35
        assert agg["minute_share"] == pytest.approx(0.13 * 0.35, abs=0.002)
        out = aggregate_injuries([{**inj[0], "status": "out"}], "MIL")
        assert out["minute_share"] == pytest.approx(0.13, abs=0.002)


class TestUncertaintySD:
    def test_questionable_inflates_sd_more_than_out(self):
        def run(status):
            inj = [{"team_abbr": "MIL", "player_name": "Star Player", "status": status,
                    "impact_pts": 6.0, "off_impact_pts": 4.0, "def_impact_pts": 2.0,
                    "player_context": {"minutes_share_pct": 13.0}}]
            return project(_features(inj))

        q = run("questionable")
        o = run("out")
        assert q["home_tt_sd_extra"] > 0 and q["margin_sd_extra"] > 0
        assert q["home_tt_sd_extra"] > o["home_tt_sd_extra"]
        assert o["home_tt_sd_extra"] == 0.0
