# -*- coding: utf-8 -*-
"""Motor cuantitativo NHL: goles esperados + Poisson (con OT/SO).

Modelo v1, solo mercados de equipo (sin player props):
- Esperados: goles favor/en contra por partido vs media de liga, ventaja
  de local, ajuste por portero (save% vs media de liga; usa el save% del
  portero si está confirmado/probable y falla al save% del equipo) y
  descanso (back-to-back penaliza ataque y defensa; 3+ días bonifica leve).
- Probabilidades: distribución conjunta Poisson de goles en regulación;
  el empate se reparte OT/SO (ganador OT suma +1 gol al marcador final).
  Moneyline principal a 2 vías (incluye OT/SO); se exponen también las
  probabilidades de regulación (reg_home/reg_draw/reg_away) para un
  futuro Moneyline a 3 vías. Puck Line (-1.5/+1.5 típica), Total y
  Team Totals con push cuando la línea es entera.
- EV con ev_per_unit del motor NBA; ev_pct is None si no hay cuota
  (los llamadores deben tolerarlo siempre).
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from model_engine import ev_per_unit

LEAGUE_AVG_GOALS = 3.0
LEAGUE_SAVE_PCT = 0.905
HOME_GOALS_EDGE = 1.05
MAX_GOALS = 20
OT_HOME_BASE = 0.5


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def poisson_pmf(k: int, lam: float) -> float:
    if lam <= 0:
        return 1.0 if k == 0 else 0.0
    # Iterativo estable para lam pequeña (0..8).
    p = math.exp(-lam)
    for i in range(1, k + 1):
        p *= lam / i
    return p


def _rest_factors(rest_days: Optional[int]) -> (float, float):
    """(factor ataque propio, factor ataque rival) por descanso.

    Back-to-back (1 día): rinde menos atacando (0.96) y concede más
    (el rival ataca x1.03). Con 3+ días de descanso, leve ventaja."""
    if rest_days is None:
        return 1.0, 1.0
    if rest_days <= 1:
        return 0.96, 1.03
    if rest_days >= 3:
        return 1.015, 0.99
    return 1.0, 1.0


def _goalie_adj(save_pct: Optional[float], league_save: float = LEAGUE_SAVE_PCT) -> float:
    """Multiplicador de goles esperados del rival según el portero."""
    if save_pct is None:
        return 1.0
    try:
        sv = float(save_pct)
    except (TypeError, ValueError):
        return 1.0
    if sv > 1.5:
        sv = sv / 100.0
    return _clamp(1.0 - (sv - league_save) * 6.0, 0.85, 1.18)


def _goalie_save_pct(goalie: Optional[Dict[str, Any]], team_stats: Dict[str, Any]) -> Optional[float]:
    if goalie:
        sv = goalie.get("save_pct")
        if sv is not None:
            return sv
    return (team_stats or {}).get("save_pct")


def expected_goals(
    home_stats: Dict[str, Any],
    away_stats: Dict[str, Any],
    home_goalie: Optional[Dict[str, Any]] = None,
    away_goalie: Optional[Dict[str, Any]] = None,
    home_rest_days: Optional[int] = None,
    away_rest_days: Optional[int] = None,
    league_avg: float = LEAGUE_AVG_GOALS,
) -> Dict[str, float]:
    home_stats = home_stats or {}
    away_stats = away_stats or {}

    def _gf(stats: Dict[str, Any]) -> float:
        v = stats.get("goals_for_pg")
        return float(v) if v is not None else league_avg

    def _ga(stats: Dict[str, Any]) -> float:
        v = stats.get("goals_against_pg")
        return float(v) if v is not None else league_avg

    exp_home = league_avg * (_gf(home_stats) / league_avg) * (_ga(away_stats) / league_avg) * HOME_GOALS_EDGE
    exp_away = league_avg * (_gf(away_stats) / league_avg) * (_ga(home_stats) / league_avg)

    exp_home *= _goalie_adj(_goalie_save_pct(away_goalie, away_stats))
    exp_away *= _goalie_adj(_goalie_save_pct(home_goalie, home_stats))

    home_att, home_opp_att = _rest_factors(home_rest_days)
    away_att, away_opp_att = _rest_factors(away_rest_days)
    exp_home *= home_att * away_opp_att
    exp_away *= away_att * home_opp_att

    return {
        "exp_home_goals": _clamp(exp_home, 0.4, 7.5),
        "exp_away_goals": _clamp(exp_away, 0.4, 7.5),
    }


def outcome_distribution(exp_home: float, exp_away: float) -> Dict[str, Any]:
    """Distribuciones Poisson regulación + OT/SO (el ganador suma +1)."""
    ot_home = _clamp(OT_HOME_BASE + (exp_home - exp_away) * 0.04, 0.40, 0.60)
    reg_home = reg_draw = reg_away = 0.0
    final_diff: Dict[int, float] = {}
    final_total: Dict[int, float] = {}
    home_goals_final: Dict[int, float] = {}
    away_goals_final: Dict[int, float] = {}
    for hg in range(MAX_GOALS + 1):
        p_hg = poisson_pmf(hg, exp_home)
        if p_hg <= 0:
            continue
        for ag in range(MAX_GOALS + 1):
            p = p_hg * poisson_pmf(ag, exp_away)
            if p <= 0:
                continue
            if hg > ag:
                reg_home += p
            elif hg == ag:
                reg_draw += p
            else:
                reg_away += p
            # OT/SO: si hay empate, el ganador suma un gol al marcador.
            branches = [(hg, ag, 1.0)] if hg != ag else [
                (hg + 1, ag, ot_home),
                (hg, ag + 1, 1.0 - ot_home),
            ]
            for fhg, fag, w in branches:
                pw = p * w
                final_diff[fhg - fag] = final_diff.get(fhg - fag, 0.0) + pw
                final_total[fhg + fag] = final_total.get(fhg + fag, 0.0) + pw
                home_goals_final[fhg] = home_goals_final.get(fhg, 0.0) + pw
                away_goals_final[fag] = away_goals_final.get(fag, 0.0) + pw
    return {
        "reg_home": reg_home, "reg_draw": reg_draw, "reg_away": reg_away,
        "ot_home_prob": ot_home,
        "ml_home": sum(p for d, p in final_diff.items() if d > 0),
        "ml_away": sum(p for d, p in final_diff.items() if d < 0),
        "final_diff": final_diff, "final_total": final_total,
        "home_goals_final": home_goals_final, "away_goals_final": away_goals_final,
    }


def _prob_over(dist: Dict[int, float], line: float) -> (float, float, float):
    over = sum(p for v, p in dist.items() if v > line)
    under = sum(p for v, p in dist.items() if v < line)
    push = sum(p for v, p in dist.items() if v == line)
    return over, under, push


def _prob_spread_home(dist_diff: Dict[int, float], spread_home_line: float) -> (float, float, float):
    """Local con hándicap `spread_home_line` (p. ej. -1.5): cubre si
    diff + línea > 0. Devuelve (p_local_cubre, p_visita_cubre, push)."""
    home_cover = away_cover = push = 0.0
    for diff, p in dist_diff.items():
        adj = diff + spread_home_line
        if adj > 0:
            home_cover += p
        elif adj < 0:
            away_cover += p
        else:
            push += p
    return home_cover, away_cover, push


def _ev_pct(prob: float, odds: Optional[float], push: float = 0.0) -> Optional[float]:
    if prob is None:
        return None
    ev = ev_per_unit(float(prob), odds, float(push or 0.0))
    if ev is None:
        return None
    return round(float(ev) * 100.0, 1)


def _default_total_line(exp_total: float) -> float:
    return math.floor(exp_total * 2) / 2.0 + 0.5


def _default_tt_line(exp_goals: float) -> float:
    return math.floor(exp_goals * 2) / 2.0 + 0.5


def analyze_nhl(
    home_stats: Dict[str, Any],
    away_stats: Dict[str, Any],
    lines: Optional[Dict[str, float]] = None,
    odds: Optional[Dict[str, Optional[float]]] = None,
    home_abbr: str = "HOME",
    away_abbr: str = "AWAY",
    home_goalie: Optional[Dict[str, Any]] = None,
    away_goalie: Optional[Dict[str, Any]] = None,
    home_rest_days: Optional[int] = None,
    away_rest_days: Optional[int] = None,
) -> Dict[str, Any]:
    """Análisis NHL completo para un partido (función pura, sin BD/red).

    lines: {"spread_home", "total", "home_tt", "away_tt"} de mercado si
    existen; si faltan se derivan del modelo y se marcan market_line=False.
    odds: {"ml:home", "ml:away", "spread:home", ..., "total:over", ...}.
    """
    lines = dict(lines or {})
    odds = dict(odds or {})
    exp = expected_goals(
        home_stats, away_stats,
        home_goalie=home_goalie, away_goalie=away_goalie,
        home_rest_days=home_rest_days, away_rest_days=away_rest_days,
    )
    exp_home = exp["exp_home_goals"]
    exp_away = exp["exp_away_goals"]
    exp_total = exp_home + exp_away
    exp_diff = exp_home - exp_away
    dist = outcome_distribution(exp_home, exp_away)

    market_lines_present = {
        "spread_home": lines.get("spread_home") is not None,
        "total": lines.get("total") is not None,
        "home_tt": lines.get("home_tt") is not None,
        "away_tt": lines.get("away_tt") is not None,
    }
    spread_home = float(lines["spread_home"]) if market_lines_present["spread_home"] else (-1.5 if exp_diff >= 0 else 1.5)
    total_line = float(lines["total"]) if market_lines_present["total"] else _default_total_line(exp_total)
    home_tt_line = float(lines["home_tt"]) if lines.get("home_tt") is not None else _default_tt_line(exp_home)
    away_tt_line = float(lines["away_tt"]) if lines.get("away_tt") is not None else _default_tt_line(exp_away)

    puck_home, puck_away, puck_push = _prob_spread_home(dist["final_diff"], spread_home)
    over_p, under_p, total_push = _prob_over(dist["final_total"], total_line)
    htt_over, htt_under, htt_push = _prob_over(dist["home_goals_final"], home_tt_line)
    att_over, att_under, att_push = _prob_over(dist["away_goals_final"], away_tt_line)

    def _row(market, selection, label, prob, odds_key, line, push=0.0):
        o = odds.get(odds_key)
        return {
            "key": f"{market}:{selection}", "market": market, "selection": selection,
            "label": label, "prob": prob, "odds": o,
            "ev_pct": _ev_pct(prob, o, push), "line": line,
            "market_line": bool(market_lines_present.get("spread_home") if market in ("ml", "puck_line")
                                else market_lines_present.get("total") if market == "total"
                                else market_lines_present.get("home_tt") if market == "tt_home"
                                else market_lines_present.get("away_tt") if market == "tt_away" else False),
            "push": push,
        }

    markets: List[Dict[str, Any]] = [
        _row("ml", "home", f"{home_abbr} Moneyline", dist["ml_home"], "ml:home", None),
        _row("ml", "away", f"{away_abbr} Moneyline", dist["ml_away"], "ml:away", None),
        _row("puck_line", "home", f"{home_abbr} Puck Line {spread_home:+.1f}", puck_home, "spread:home", spread_home, puck_push),
        _row("puck_line", "away", f"{away_abbr} Puck Line {-spread_home:+.1f}", puck_away, "spread:away", -spread_home, puck_push),
        _row("total", "over", f"Over {total_line:g}", over_p, "total:over", total_line, total_push),
        _row("total", "under", f"Under {total_line:g}", under_p, "total:under", total_line, total_push),
        _row("tt_home", "over", f"{home_abbr} Team Total Over {home_tt_line:g}", htt_over, "tt_home:over", home_tt_line, htt_push),
        _row("tt_home", "under", f"{home_abbr} Team Total Under {home_tt_line:g}", htt_under, "tt_home:under", home_tt_line, htt_push),
        _row("tt_away", "over", f"{away_abbr} Team Total Over {away_tt_line:g}", att_over, "tt_away:over", away_tt_line, att_push),
        _row("tt_away", "under", f"{away_abbr} Team Total Under {away_tt_line:g}", att_under, "tt_away:under", away_tt_line, att_push),
    ]

    def _best(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not rows:
            return None
        with_odds = [r for r in rows if r.get("odds")]
        if with_odds:
            return max(with_odds, key=lambda r: (r.get("ev_pct") if r.get("ev_pct") is not None else -1e9))
        return max(rows, key=lambda r: float(r.get("prob") or 0.0))

    total_pick = _best([m for m in markets if m["market"] == "total"])
    side_pick = _best([m for m in markets if m["market"] in ("ml", "puck_line")])
    two_picks: List[Dict[str, Any]] = []
    for pick_row in (total_pick, side_pick):
        if pick_row is None:
            continue
        two_picks.append({
            "market": pick_row["market"], "selection": pick_row["selection"],
            "label": pick_row["label"], "prob": pick_row["prob"],
            "odds": pick_row["odds"], "line": pick_row["line"],
            "ev_pct": pick_row["ev_pct"], "market_line": pick_row["market_line"],
        })

    probabilities = {
        "reg_home_win": dist["reg_home"], "reg_draw": dist["reg_draw"], "reg_away_win": dist["reg_away"],
        "ml_home": dist["ml_home"], "ml_away": dist["ml_away"],
        "puck_home": puck_home, "puck_away": puck_away, "puck_push": puck_push,
        "over": over_p, "under": under_p, "total_push": total_push,
        "home_tt_over": htt_over, "home_tt_under": htt_under,
        "away_tt_over": att_over, "away_tt_under": att_under,
        "lines": {
            "spread_home": spread_home, "total": total_line,
            "home_tt": home_tt_line, "away_tt": away_tt_line,
            "market_lines": {
                "spread_home": market_lines_present["spread_home"],
                "total": market_lines_present["total"],
            },
        },
    }
    return {
        "sport": "NHL",
        "projection": {
            "exp_home_goals": exp_home, "exp_away_goals": exp_away,
            "exp_total": exp_total, "exp_diff": exp_diff,
        },
        "probabilities": probabilities,
        "lines": probabilities["lines"],
        "markets": markets,
        "two_picks": two_picks[:2],
        "picks": markets,
    }


def settle_nhl_pick(pick: Dict[str, Any], home_goals: int, away_goals: int) -> str:
    """hit/miss/push de un pick NHL con marcador final (incluye OT/SO)."""
    market = str(pick.get("market") or "")
    selection = str(pick.get("selection") or "")
    line = pick.get("line")
    if market == "ml":
        winner = "home" if home_goals > away_goals else "away"
        return "hit" if selection == winner else "miss"
    if market == "puck_line" and line is not None:
        diff = (home_goals - away_goals) if selection == "home" else (away_goals - home_goals)
        adj = diff + float(line)
        return "hit" if adj > 0 else "push" if adj == 0 else "miss"
    if market == "total" and line is not None:
        total = home_goals + away_goals
        if total == float(line):
            return "push"
        return "hit" if (total > float(line)) == (selection == "over") else "miss"
    if market in ("tt_home", "tt_away") and line is not None:
        goals = home_goals if market == "tt_home" else away_goals
        if goals == float(line):
            return "push"
        return "hit" if (goals > float(line)) == (selection == "over") else "miss"
    return "miss"
