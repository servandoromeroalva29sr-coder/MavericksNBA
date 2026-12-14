"""Tests Fase 1/2 NBA — posesiones/splits/Four Factors + shrinkage n/(n+k).

Fixtures con la forma REAL almacenada en games.boxscore_json
(teams[].statistics[] name/displayValue de ESPN, verificado en BD) y con
la salida reducida de LiveConnector (forma parcial por jugador).
"""
import sys
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from model_engine import (  # noqa: E402
    _blend_team,
    aggregate_team_windows,
    build_features,
    game_minutes,
    pace48_from_totals,
    possessions_from_totals,
    project,
    sample_shrinkage_weight,
    shrink_to_prior,
    team_totals_from_boxscore,
)

# Boxscore real (forma A): MIL@PHI 2026-11-21 almacenado en BD.
BOX_MIL_PHI = {
    "teams": [
        {"team": {"abbreviation": "MIL"}, "statistics": [
            {"name": "fieldGoalsMade-fieldGoalsAttempted", "displayValue": "48-101"},
            {"name": "threePointFieldGoalsMade-threePointFieldGoalsAttempted", "displayValue": "16-44"},
            {"name": "freeThrowsMade-freeThrowsAttempted", "displayValue": "17-18"},
            {"name": "offensiveRebounds", "displayValue": "15"},
            {"name": "defensiveRebounds", "displayValue": "34"},
            {"name": "totalRebounds", "displayValue": "49"},
            {"name": "turnovers", "displayValue": "8"},
            {"name": "totalTurnovers", "displayValue": "8"},
        ]},
        {"team": {"abbreviation": "PHI"}, "statistics": [
            {"name": "fieldGoalsMade-fieldGoalsAttempted", "displayValue": "45-88"},
            {"name": "threePointFieldGoalsMade-threePointFieldGoalsAttempted", "displayValue": "9-28"},
            {"name": "freeThrowsMade-freeThrowsAttempted", "displayValue": "33-37"},
            {"name": "offensiveRebounds", "displayValue": "7"},
            {"name": "defensiveRebounds", "displayValue": "35"},
            {"name": "totalRebounds", "displayValue": "42"},
            {"name": "turnovers", "displayValue": "4"},
            {"name": "totalTurnovers", "displayValue": "4"},
        ]},
    ]
}


def _totals(**kw):
    base = {"fgm": 40.0, "fga": 90.0, "fg3m": 10.0, "fg3a": 30.0, "ftm": 20.0,
            "fta": 25.0, "oreb": 12.0, "dreb": 28.0, "reb": 40.0, "tov": 14.0,
            "pts": None, "partial": False}
    base.update(kw)
    return base


def _record(venue, minutes=48.0):
    return {
        "game_date": "2026-11-01", "venue": venue,
        "points_for": 110, "points_against": 105,
        "totals_for": _totals(),
        "totals_against": _totals(fgm=38.0, fga=88.0, fg3m=9.0, fg3a=28.0,
                                  ftm=18.0, fta=22.0, oreb=10.0, dreb=27.0,
                                  reb=37.0, tov=15.0),
        "minutes": minutes,
    }


class TestPossessionsAndPace:
    def test_totals_from_raw_boxscore(self):
        totals = team_totals_from_boxscore(BOX_MIL_PHI)
        assert totals["MIL"]["fga"] == 101.0 and totals["MIL"]["oreb"] == 15.0
        assert totals["MIL"]["tov"] == 8.0 and totals["MIL"]["partial"] is False
        assert possessions_from_totals(totals["MIL"]) == pytest.approx(101.92)
        assert possessions_from_totals(totals["PHI"]) == pytest.approx(101.28)

    def test_pace48_normalizes_overtime(self):
        totals = team_totals_from_boxscore(BOX_MIL_PHI)["MIL"]
        assert pace48_from_totals(totals, 48.0) == pytest.approx(101.92)
        # Con OT (53 min) el ritmo por 48 no se infla: baja del bruto.
        assert pace48_from_totals(totals, 53.0) == pytest.approx(101.92 * 48 / 53)
        assert pace48_from_totals(totals, 53.0) < possessions_from_totals(totals)

    def test_game_minutes_from_period_scores(self):
        ps = {"home": [{"period": i} for i in range(1, 6)], "away": [{"period": i} for i in range(1, 6)]}
        assert game_minutes({"period_scores": ps}) == 53.0
        assert game_minutes({"period_scores": {"home": [1, 2, 3, 4], "away": [1, 2, 3, 4]}}) == 48.0
        assert game_minutes({"period": 6}) == 58.0
        assert game_minutes({}) == 48.0

    def test_partial_boxscore_shape_cannot_compute_possessions(self):
        box = {"box": [{"team": "LAL", "players": [
            {"fg": "10-20", "reb": 5, "pts": 12}, {"fg": "10-20", "reb": 5, "pts": 12}]}]}
        totals = team_totals_from_boxscore(box)
        assert totals["LAL"]["fgm"] == 20.0 and totals["LAL"]["fga"] == 40.0
        assert totals["LAL"]["partial"] is True
        assert possessions_from_totals(totals["LAL"]) is None  # faltan FTA/OREB/TOV


class TestAggregateWindows:
    def test_season_ratings_and_four_factors(self):
        records = [_record("home"), _record("home"), _record("away"), _record("away")]
        agg = aggregate_team_windows(records)
        assert agg["gp"] == 4 and agg["home_gp"] == 2 and agg["away_gp"] == 2
        assert agg["ortg"] == pytest.approx(100 * 110 / 103.0)
        assert agg["drtg"] == pytest.approx(100 * 105 / 102.68)
        assert agg["pace"] == pytest.approx(103.0)
        # eFG propio/permitido por sumas, no media de porcentajes.
        assert agg["efg_pct"] == pytest.approx(50.0)
        assert agg["opp_efg_pct"] == pytest.approx(100 * (38 + 4.5) / 88)
        assert agg["tov_pct"] == pytest.approx(100 * 14 / 103.0)
        assert agg["opp_tov_pct"] == pytest.approx(100 * 15 / 102.68)
        # ORB% con rebote defensivo rival y 3PAr cuando existe.
        assert agg["orb_pct"] == pytest.approx(100 * 12 / (12 + 27))
        assert agg["opp_orb_pct"] == pytest.approx(100 * 10 / (10 + 28))
        assert agg["ft_rate"] == pytest.approx(100 * 25 / 90)
        assert agg["threep_ar"] == pytest.approx(100 * 30 / 90)
        assert agg["opp_threep_ar"] == pytest.approx(100 * 28 / 88)
        assert agg["ff_opp_estimated"] == 0
        assert agg["l10_gp"] if "l10_gp" in agg else agg["gp"] == 4

    def test_score_only_records_fall_back_to_league_pace(self):
        records = [{"venue": "home", "points_for": 110, "points_against": 100,
                    "totals_for": None, "totals_against": None, "minutes": 48.0}] * 3
        agg = aggregate_team_windows(records)
        assert agg["poss_gp"] == 0 and agg["pace_estimated"] is True
        assert agg["efg_pct"] is None  # sin boxscore no se inventa FF


class TestShrinkage:
    def test_weight_function(self):
        assert sample_shrinkage_weight(0, 10) == 0.0
        assert sample_shrinkage_weight(10, 10) == 0.5
        assert shrink_to_prior(120.0, 114.0, 80, 10) == pytest.approx(114 + (80 / 90) * 6)
        assert shrink_to_prior(None, 114.0, 80, 10) == 114.0

    def test_blend_shrinks_more_with_small_sample(self):
        base = {"wins": 0, "losses": 0, "ortg": 130.0, "drtg": 100.0, "pace": 105.0}
        small = _blend_team({**base, "gp": 5}, "home", {})
        large = _blend_team({**base, "gp": 80}, "home", {})
        # Misma media cruda: con GP=80 se conserva mas desviacion vs liga (114).
        assert abs(small["ortg"] - 114.0) < abs(large["ortg"] - 114.0)
        assert large["ortg"] > small["ortg"] > 114.0


class TestSingleFourFactorsLayer:
    def _stats(self, **over):
        s = {"gp": 82, "wins": 50, "losses": 32, "pts_pg": 115.0, "opp_pts_pg": 110.0,
             "pace": 100.0, "ortg": 115.0, "drtg": 110.0, "net_rtg": 5.0,
             "efg_pct": 54.0, "tov_pct": 12.8, "orb_pct": 27.5, "ft_rate": 24.0,
             "opp_efg_pct": 54.0, "opp_tov_pct": 12.8, "opp_orb_pct": 27.5,
             "opp_ft_rate": 24.0}
        s.update(over)
        return s

    def test_no_ff_mult_and_matchup_ff_applies_once(self):
        game = {"home_abbr": "BOS", "away_abbr": "NYK", "home_rest": 2, "away_rest": 2}
        strong_ff = {"efg_pct": 58.0, "tov_pct": 10.0, "orb_pct": 32.0, "ft_rate": 30.0,
                     "opp_efg_pct": 50.0, "opp_tov_pct": 14.0, "opp_orb_pct": 24.0,
                     "opp_ft_rate": 20.0}
        f_strong = build_features(self._stats(**strong_ff), self._stats(), game)
        f_league = build_features(self._stats(), self._stats(), game)
        # Capa unica: build_features ya no emite multiplicadores FF.
        assert "ff_mult" not in f_strong["home"] and "ff_mult" not in f_strong["away"]
        # Mismos ORtg/DRtg/Pace: el FF del matchup debe sumar puntos locales.
        assert project(f_strong)["home_pts"] > project(f_league)["home_pts"]


class TestTrainServeConsistency:
    def test_historical_stats_score_only_uses_league_fallbacks(self):
        from training_engine import _historical_team_stats
        from config import LEAGUE_DEFAULTS
        games = [{"game_date": f"2026-11-0{i}", "venue": "home" if i % 2 else "away",
                  "points_for": 110, "points_against": 105,
                  "totals_for": None, "totals_against": None, "minutes": 48.0} for i in range(1, 6)]
        ctx = _historical_team_stats(games, "2026-11-10", dict(LEAGUE_DEFAULTS))
        assert ctx is not None
        stats, _rest, _b2b = ctx
        assert stats["pace"] == LEAGUE_DEFAULTS["pace"]
        assert stats["efg_pct"] == LEAGUE_DEFAULTS["efg_pct"]
        assert stats["source"] == "historical_score_rollup"

    def test_historical_stats_with_boxscore_uses_real_pace_and_ff(self):
        from training_engine import _historical_team_stats
        from config import LEAGUE_DEFAULTS
        games = [{**r, "game_date": f"2026-11-0{i + 1}"} for i, r in enumerate(
            [_record("home"), _record("away"), _record("home"), _record("away")])]
        ctx = _historical_team_stats(games, "2026-11-10", dict(LEAGUE_DEFAULTS))
        assert ctx is not None
        stats, _rest, _b2b = ctx
        assert stats["pace"] == pytest.approx(103.0)
        assert stats["efg_pct"] == pytest.approx(50.0)
        assert stats["source"] == "boxscore_history"


class TestConnectors:
    def test_espn_team_stats_parser_adds_threep_ar(self):
        from data_connectors import _parse_espn_team_stats
        payload = {
            "season": {"displayName": "2026-27"},
            "team": {"recordSummary": "30-20"},
            "results": {"stats": {"categories": [{"stats": [
                {"name": "gamesPlayed", "value": 50},
                {"name": "avgPoints", "value": 115.0},
                {"name": "avgFieldGoalsMade", "value": 40.0},
                {"name": "avgFieldGoalsAttempted", "value": 90.0},
                {"name": "avgThreePointFieldGoalsMade", "value": 10.0},
                {"name": "avgThreePointFieldGoalsAttempted", "value": 30.0},
                {"name": "avgFreeThrowsAttempted", "value": 25.0},
                {"name": "avgOffensiveRebounds", "value": 12.0},
                {"name": "avgTurnovers", "value": 14.0},
            ]}]}},
        }
        row = _parse_espn_team_stats(payload, "LAL")
        assert row["pace"] == pytest.approx(103.0)  # 90 + .44*25 - 12 + 14
        assert row["threep_ar"] == pytest.approx(100 * 30 / 90)
        # Sin claves opp_* en el payload real: quedan fuera (fallback liga).
        assert "opp_efg_pct" not in row

    def test_live_summary_exposes_team_totals(self, monkeypatch):
        import data_connectors as dc
        payload = {
            "header": {"competitions": [{"status": {}, "competitors": []}]},
            "boxscore": {"players": [], "teams": [
                {"team": {"abbreviation": "LAL"}, "statistics": [
                    {"name": "fieldGoalsMade-fieldGoalsAttempted", "displayValue": "48-101"}]}]},
            "plays": [],
        }
        monkeypatch.setattr(dc, "fetch_json_backoff", lambda *a, **k: payload)
        out = dc.LiveConnector().summary("401000000")
        assert out["team_totals"][0]["team"]["abbreviation"] == "LAL"
        assert out["team_totals"][0]["statistics"][0]["displayValue"] == "48-101"


class TestDatabaseAndOverlay:
    def test_boxscore_roundtrip_and_3par_columns(self, tmp_path):
        from database import Database
        db = Database(tmp_path / "mini.db")
        try:
            cols = {r["name"] for r in db.query("PRAGMA table_info(team_stats)")}
            assert {"threep_ar", "opp_threep_ar"} <= cols
            db.upsert_games([{
                "game_id": "g1", "game_date": "2026-11-21", "home_abbr": "PHI",
                "away_abbr": "MIL", "status": "Final", "home_score": 132,
                "away_score": 129, "period": 4, "source": "espn",
                "boxscore": BOX_MIL_PHI,
            }])
            hist = db.get_team_game_history("MIL", "2026-12-01")
            assert len(hist) == 1 and hist[0]["boxscore"]["teams"]
            db.save_game_boxscore("g1", {"teams": []})
            assert db.get_game("g1")["boxscore"] == {"teams": []}
            db.save_team_stats([{"team_abbr": "MIL", "as_of_date": "2026-11-22",
                                 "gp": 10, "threep_ar": 33.3}])
            assert db.get_team_stats("MIL", "2026-11-22")["threep_ar"] == pytest.approx(33.3)
        finally:
            db.close()

    def test_overlay_applies_real_windows_only_with_history(self):
        from analytics_service import _overlay_boxscore_history

        def row(day):
            return {"game_date": day, "home_abbr": "MIL", "away_abbr": "PHI",
                    "home_score": 110, "away_score": 105, "status": "Final",
                    "period": 4, "period_scores": {}, "boxscore": BOX_MIL_PHI}

        class StubDB:
            def get_team_game_history(self, abbr, before_date=None, limit=82):
                return [row("2026-11-03"), row("2026-11-02"), row("2026-11-01")]

        cached = {"ortg": 999.0, "source": "espn-public", "gp": 50}
        merged = _overlay_boxscore_history(StubDB(), dict(cached), "MIL", "2026-11-10")
        assert merged["source"] == "boxscore_history" and merged["ortg"] != 999.0

        class EmptyDB:
            def get_team_game_history(self, abbr, before_date=None, limit=82):
                return []

        assert _overlay_boxscore_history(EmptyDB(), dict(cached), "MIL", "2026-11-10") == cached
