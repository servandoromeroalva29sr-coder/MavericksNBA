"""Tests Fase 9 — una sola fuente de picks: tarjeta == ticket == Rendimiento."""
import json
import sys
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from analytics_service import _two_best_picks, two_picks_from_prediction  # noqa: E402


def _pred(prob_ml_home=0.70, prob_spread_home=0.55, exp_margin=6.0, exp_total=230.0):
    return {
        "game_id": "401910999", "home_abbr": "MIL", "away_abbr": "PHI",
        "exp_margin": exp_margin, "exp_total": exp_total,
        "home_pts": 118.0, "away_pts": 112.0,
        "spread_line": -3.5, "total_line": 220.5,
        "home_tt_line": None, "away_tt_line": None,
        "prob_home_ml": prob_ml_home, "prob_away_ml": 1 - prob_ml_home,
        "prob_home_spread": prob_spread_home, "prob_away_spread": 1 - prob_spread_home,
        "prob_over": 0.60, "prob_under": 0.40,
        "prob_home_tt_over": 0.5, "prob_home_tt_under": 0.5,
        "prob_away_tt_over": 0.5, "prob_away_tt_under": 0.5,
        "actual_home_score": 115, "actual_away_score": 108,
        "odds_json": json.dumps({
            "ml:home": {"odds": 2.20}, "ml:away": {"odds": 1.62},
            "spread:home": {"odds": 1.91}, "spread:away": {"odds": 1.91},
            "total:over": {"odds": 1.91}, "total:under": {"odds": 1.91},
        }),
        "ev_json": "{}",
    }


def _mrow(market, selection, prob, ev, edge, delta=None, line=None, odds=1.91):
    return {"market": market, "selection": selection, "key": f"{market}:{selection}",
            "label": f"{market} {selection}", "prob": prob, "p_model": prob,
            "ev_pct": ev, "prob_raw": prob + 0.05, "edge_novig": edge,
            "model_delta": delta, "line": line, "odds": odds,
            "market_line": line if market in ("spread", "total") else None,
            "push": 0.0}


class TestTwoPicksFromPredictionUnified:
    def test_ml_wins_side_when_more_valuable(self):
        picks = two_picks_from_prediction(_pred(), "MIL", "PHI")
        markets = [p["market"] for p in picks]
        assert "ml" in markets and "spread" not in markets
        assert "total" in markets

    def test_spread_wins_side_when_more_valuable(self):
        # exp_margin grande (12) con ML de cuota corta: el spread (1.91) tiene
        # mas valor que el ML favorito; las probs se recalculan desde el
        # margen/líneas dentro de two_picks_from_prediction.
        pred = _pred(prob_ml_home=0.80, prob_spread_home=0.87, exp_margin=12.0)
        pred["odds_json"] = json.dumps({
            "ml:home": {"odds": 1.60}, "ml:away": {"odds": 2.30},
            "spread:home": {"odds": 1.91}, "spread:away": {"odds": 1.91},
            "total:over": {"odds": 1.91}, "total:under": {"odds": 1.91},
        })
        picks = two_picks_from_prediction(pred, "MIL", "PHI")
        markets = [p["market"] for p in picks]
        assert "spread" in markets and "ml" not in markets


class TestTwoBestPicksDelegatesToPrimary:
    def test_side_slot_decided_by_value_not_always_spread(self):
        proj = {"exp_margin": 6.0, "exp_total": 230.0, "home_pts": 118.0, "away_pts": 112.0}
        markets = [
            _mrow("ml", "home", 0.68, 12.0, 0.12, odds=2.10),
            _mrow("ml", "away", 0.32, -20.0, -0.12, odds=1.75),
            _mrow("spread", "home", 0.58, 6.0, 0.05, delta=9.5, line=-3.5),
            _mrow("spread", "away", 0.42, -18.0, -0.05, delta=-9.5, line=3.5),
            _mrow("total", "over", 0.62, 9.0, 0.08, delta=9.5, line=220.5),
            _mrow("total", "under", 0.38, -15.0, -0.08, delta=-9.5, line=220.5),
        ]
        out = _two_best_picks({}, proj, {}, markets, {})
        assert [p["market"] for p in out] == ["total", "ml"]
        assert out[0]["selection"] == "over"


class TestTwoBestRescreenStability:
    def test_two_best_output_survives_primary_rescreen(self):
        # _game_detail vuelve a cribar two_picks con _primary_market_picks:
        # las filas deben traer market_line/edge/delta o el ticket queda vacio.
        from analytics_service import _primary_market_picks
        proj = {"exp_margin": 6.0, "exp_total": 230.0, "home_pts": 118.0, "away_pts": 112.0}
        markets = [
            _mrow("ml", "home", 0.68, 12.0, 0.12, odds=2.10),
            _mrow("ml", "away", 0.32, -20.0, -0.12, odds=1.75),
            _mrow("spread", "home", 0.58, 6.0, 0.05, delta=9.5, line=-3.5),
            _mrow("spread", "away", 0.42, -18.0, -0.05, delta=-9.5, line=3.5),
            _mrow("total", "over", 0.62, 9.0, 0.08, delta=9.5, line=220.5),
            _mrow("total", "under", 0.38, -15.0, -0.08, delta=-9.5, line=220.5),
        ]
        out = _two_best_picks({}, proj, {}, markets, {})
        again = _primary_market_picks(markets, proj, limit=2)
        assert [p["market"] for p in again] == [p["market"] for p in out]
        assert out and all("market_line" in p and "edge_novig" in p for p in out)


class TestGameCardBestEvIsPrimary:
    def test_card_best_ev_matches_primary_first_pick(self):
        from web_app import _game_card
        game = {"game_id": "g1", "game_date": "2026-12-14", "start_time": "2026-12-14T20:00:00",
                "status": "Scheduled", "home_abbr": "MIL", "away_abbr": "PHI",
                "home_score": None, "away_score": None, "period": 0, "clock": "",
                "source": "espn", "lineups": {}}
        markets = [
            _mrow("ml", "home", 0.62, 12.0, 0.10, odds=1.95),
            _mrow("ml", "away", 0.38, -12.0, -0.10, odds=1.90),
            _mrow("spread", "home", 0.66, 15.0, 0.16, delta=9.0, line=-3.5),
            _mrow("spread", "away", 0.34, -15.0, -0.16, delta=-9.0, line=3.5),
            _mrow("total", "over", 0.60, 9.0, 0.07, delta=10.0, line=220.5),
            _mrow("total", "under", 0.40, -9.0, -0.07, delta=-10.0, line=220.5),
        ]
        analysis = {
            "projection": {"exp_margin": 6.0, "exp_total": 230.0, "home_pts": 118.0, "away_pts": 112.0},
            "probabilities": {"ml_home": 0.62, "ml_away": 0.38, "spread_home": 0.58,
                              "spread_away": 0.42, "over": 0.60, "under": 0.40,
                              "home_tt_over": 0.5, "home_tt_under": 0.5,
                              "away_tt_over": 0.5, "away_tt_under": 0.5},
            "markets": markets,
            "market_lines": {"spread:home": {"line": -3.5, "odds": 1.91},
                             "total:over": {"line": 220.5, "odds": 1.91},
                             "ml:home": {"line": None, "odds": 1.95}},
            "features": {"home": {"wins": 20, "losses": 5, "inj_total": 0},
                         "away": {"wins": 15, "losses": 10, "inj_total": 0}},
            "injuries": [], "picks": markets,
            "two_picks": [
                {"market": "total", "selection": "over", "label": "Over 220.5",
                 "prob": 0.60, "odds": 1.91, "line": 220.5, "ev_pct": 9.0},
                {"market": "ml", "selection": "home", "label": "MIL Moneyline",
                 "prob": 0.62, "odds": 1.95, "line": None, "ev_pct": 12.0},
            ],
        }
        card = _game_card(game, analysis, None)
        # La pill de la tarjeta es el primer primario (ML por support score:
        # 0.36+10+4.5=14.86 vs spread 0.48+10+7.2=17.68 -> en realidad spread
        # gana por edge; lo que se exige es coherencia pill == primario).
        from analytics_service import _primary_market_picks
        primary = _primary_market_picks(markets, analysis["projection"], limit=10)
        assert card["best_ev_key"] == primary[0]["key"] or (
            card["best_ev"] is None and primary[0].get("ev_pct") is None)


class TestPickPerformanceAnnotation:
    def test_is_primary_marks_same_picks_as_two_picks(self, tmp_path):
        from database import Database
        from web_app import Dashboard
        db = Database(tmp_path / "mini.db")
        try:
            db.upsert_games([{"game_id": "401910999", "game_date": "2026-12-14",
                              "home_abbr": "MIL", "away_abbr": "PHI", "status": "Final",
                              "home_score": 115, "away_score": 108, "source": "espn"}])
            pred = _pred()
            cols = ["game_id", "settled", "actual_margin", "actual_total", "actual_home_score",
                    "actual_away_score", "spread_line", "total_line", "home_tt_line", "away_tt_line",
                    "exp_margin", "exp_total", "home_pts", "away_pts",
                    "prob_home_ml", "prob_away_ml", "prob_home_spread", "prob_away_spread",
                    "prob_over", "prob_under", "prob_home_tt_over", "prob_home_tt_under",
                    "prob_away_tt_over", "prob_away_tt_under",
                    "res_ml", "res_spread", "res_total", "res_home_tt", "res_away_tt",
                    "odds_json", "ev_json", "model_version"]
            vals = ["401910999", 1, 7, 223, 115, 108, -3.5, 220.5, None, None,
                    6.0, 230.0, 118.0, 112.0, 0.70, 0.30, 0.55, 0.45, 0.60, 0.40,
                    0.5, 0.5, 0.5, 0.5, 1, 0, 1, None, None, pred["odds_json"], "{}", 67]
            db.execute(f"INSERT INTO predictions ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", vals)
            dash = Dashboard.__new__(Dashboard)
            dash.db = db
            rep = dash.get_pick_performance()
            detail = next(g for g in rep["games"] if g["game_id"] == "401910999")
            flagged = {(m["market"], m["selection"]) for m in detail["markets"] if m.get("is_primary")}
            expected = {(p["market"], p["selection"]) for p in two_picks_from_prediction(pred, "MIL", "PHI")}
            # Backend rows usan abbr/OVER en selection; se comparan mercados marcados.
            assert {m for m, _s in flagged} == {m for m, _s in expected}
            assert flagged  # al menos un primario marcado
        finally:
            db.close()
