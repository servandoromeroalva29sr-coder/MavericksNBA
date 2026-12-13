# -*- coding: utf-8 -*-
"""MAVERICKS · Núcleo matemático único (determinista).
Centraliza fórmulas y la selección de 2 picks para ORACLE y AUDITOR,
sin duplicar lógica en JS. Re-exporta desde model_engine la math ya validada.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

# Re-export determinista desde el motor (fuente única).
from model_engine import (  # noqa: F401
    normal_cdf,
    normal_pdf,
    implied_probability,
    american_to_decimal,
    devig_power_2way,
    devig_worst_case_2way,
    ev_per_unit,
    kelly_fraction,
    shrink_to_market,
    parse_odds,
    logit,
    sigmoid,
    norm_ppf,
    calibrate_probability,
    FT_FACTOR,
    HOME_COURT_MODERN,
    MAX_MODEL_EDGE,
    MAX_EV_CAP,
    MIN_PROB_FOR_EV,
)

# ============================================================================
# Pace & Efficiency Calculations (deterministic)
# ============================================================================

def calculate_pace(
    home_pace: float,
    away_pace: float,
    league_pace: float,
    pace_blend: float = 0.5,
    ft_adjustment: float = 1.0 - (0.42 - 0.44) * 0.5,  # ~0.99
    injury_pace_impact: float = 0.0,
) -> float:
    """
    Calculate expected pace for a game.
    
    Metodología moderna NBA:
    - Posesiones con factor FT μ=0.42, escaladas a 48 min
    - ExpPace = (Pace_A + Pace_B) / 2, ajustado por factor FT
    - Base = league_pace * pace_blend + ((home_pace + away_pace) / 2) * (1 - pace_blend)
    """
    base_pace = league_pace * pace_blend + ((home_pace + away_pace) / 2.0) * (1.0 - pace_blend)
    poss = base_pace * ft_adjustment
    poss -= 0.04 * injury_pace_impact
    return max(92.0, min(108.0, poss))


def calculate_efficiencies(
    home_ortg: float,
    home_drtg: float,
    away_ortg: float,
    away_drtg: float,
    league_ortg: float,
    league_drtg: float,
    home_inj_off: float = 0.0,
    home_inj_def: float = 0.0,
    away_inj_off: float = 0.0,
    away_inj_def: float = 0.0,
    injury_factor: float = 1.0,
    rating_shrink: float = 0.75,
    per100: float = 1.0,
) -> Tuple[float, float, float, float]:
    """
    Calculate adjusted offensive/defensive efficiencies with injury impact and shrinkage.
    
    Returns: (home_off, home_def, away_off, away_def)
    """
    h_off = home_ortg - injury_factor * home_inj_off / per100
    a_off = away_ortg - injury_factor * away_inj_off / per100
    h_def = home_drtg + injury_factor * home_inj_def / per100
    a_def = away_drtg + injury_factor * away_inj_def / per100
    
    # Clamp to reasonable bounds
    h_off = max(92.0, min(132.0, h_off))
    a_off = max(92.0, min(132.0, a_off))
    h_def = max(92.0, min(132.0, h_def))
    a_def = max(92.0, min(132.0, a_def))
    
    # Regression to mean (Bayesian shrinkage)
    h_off = league_ortg + rating_shrink * (h_off - league_ortg)
    a_off = league_ortg + rating_shrink * (a_off - league_ortg)
    h_def = league_drtg + rating_shrink * (h_def - league_drtg)
    a_def = league_drtg + rating_shrink * (a_def - league_drtg)
    
    return h_off, h_def, a_off, a_def


def calculate_projected_score(
    home_off: float,
    home_def: float,
    away_off: float,
    away_def: float,
    league_ortg: float,
    league_drtg: float,
    pace: float,
    home_rest_adj: float = 0.0,
    away_rest_adj: float = 0.0,
    home_ff_mult: float = 1.0,
    away_ff_mult: float = 1.0,
) -> Tuple[float, float, float, float]:
    """
    Calculate projected points and margins.
    
    Returns: (home_pts, away_pts, exp_margin, exp_total)
    
    Metodología:
    - PPP = o_A + d_B - L  (efficiencies centered on league)
    - Four Factors modernos: eFG% 46%, TOV% 35%, ORB% 12%, FTr 7%
    - Interacciones ORtg×Pace y DRtg×Pace
    - Ventaja localía moderna +1.85 pts
    """
    per100 = max(pace / 100.0, 1e-6)
    
    # Home points: own offense vs away defense, adjusted for league
    home_ppg = (home_off + away_def - league_ortg) * home_ff_mult * per100
    away_ppg = (away_off + home_def - league_ortg) * away_ff_mult * per100
    
    # Apply rest adjustments
    home_ppg += home_rest_adj
    away_ppg += away_rest_adj
    
    # Home court advantage
    home_ppg += HOME_COURT_MODERN / 2.0
    away_ppg -= HOME_COURT_MODERN / 2.0
    
    # Clamp
    home_pts = max(75.0, min(145.0, home_ppg))
    away_pts = max(75.0, min(145.0, away_ppg))
    
    exp_margin = home_pts - away_pts
    exp_total = home_pts + away_pts
    
    return home_pts, away_pts, exp_margin, exp_total


def calculate_market_probabilities(
    exp_margin: float,
    exp_total: float,
    home_pts: float,
    away_pts: float,
    spread_line: Optional[float],
    total_line: Optional[float],
    home_tt_line: Optional[float],
    away_tt_line: Optional[float],
    margin_sd: float = 12.0,
    total_sd: float = 14.0,
    team_total_sd: float = 10.0,
) -> Dict[str, float]:
    """
    Calculate calibrated probabilities for all markets using normal distribution.
    
    Returns dict with: ml_home, ml_away, spread_home, spread_away, 
    over, under, home_tt_over, home_tt_under, away_tt_over, away_tt_under
    """
    probs = {}
    
    # Moneyline (home win probability)
    prob_home_ml = normal_cdf(exp_margin / margin_sd)
    prob_home_ml = calibrate_probability(prob_home_ml)
    probs["ml_home"] = prob_home_ml
    probs["ml_away"] = calibrate_probability(1.0 - prob_home_ml)
    
    # Spread
    if spread_line is not None:
        spread_diff = exp_margin + spread_line  # positive = home covers
        prob_home_spread = normal_cdf(spread_diff / margin_sd)
        probs["spread_home"] = calibrate_probability(prob_home_spread)
        probs["spread_away"] = calibrate_probability(1.0 - prob_home_spread)
    else:
        probs["spread_home"] = probs["ml_home"]
        probs["spread_away"] = probs["ml_away"]
    
    # Total Over/Under
    if total_line is not None:
        total_diff = exp_total - total_line
        prob_over = normal_cdf(total_diff / total_sd)
        probs["over"] = calibrate_probability(prob_over)
        probs["under"] = calibrate_probability(1.0 - prob_over)
    else:
        probs["over"] = 0.5
        probs["under"] = 0.5
    
    # Team Totals
    if home_tt_line is not None:
        home_tt_diff = home_pts - home_tt_line
        prob_home_tt_over = normal_cdf(home_tt_diff / team_total_sd)
        probs["home_tt_over"] = calibrate_probability(prob_home_tt_over)
        probs["home_tt_under"] = calibrate_probability(1.0 - prob_home_tt_over)
    else:
        probs["home_tt_over"] = 0.5
        probs["home_tt_under"] = 0.5
    
    if away_tt_line is not None:
        away_tt_diff = away_pts - away_tt_line
        prob_away_tt_over = normal_cdf(away_tt_diff / team_total_sd)
        probs["away_tt_over"] = calibrate_probability(prob_away_tt_over)
        probs["away_tt_under"] = calibrate_probability(1.0 - prob_away_tt_over)
    else:
        probs["away_tt_over"] = 0.5
        probs["away_tt_under"] = 0.5
    
    return probs


def calculate_rest_adjustment(rest: Optional[int], b2b: int, weights: Dict[str, float]) -> float:
    """
    Modelo no lineal de descanso:
    - 0 días (B2B): ~-1.77 a -2.0 pts (fatiga acumulada)
    - 1 día: ~-0.13 pts (descanso mínimo)
    - 2-3 días: pico óptimo (+0.3 a +0.5 pts)
    - 4+ días: ligero declive/óxido (-0.1 pts por día extra)
    """
    b2b_penalty = float(weights.get("b2b_penalty", 1.8))
    rest_bonus = float(weights.get("rest_bonus", 0.5))
    
    if b2b:
        return -b2b_penalty * 1.35
    
    if rest is None:
        return 0.0
    
    rest = int(rest)
    if rest == 0:
        return -0.5
    elif rest == 1:
        return -0.13
    elif rest in (2, 3):
        return rest_bonus * (0.6 if rest == 2 else 1.0)
    else:
        return rest_bonus * 0.8 - (rest - 3) * 0.1


# ============================================================================
# EWMA & Situational Factors
# ============================================================================

def ewma_series(values: List[float], alpha: float = 0.3) -> List[float]:
    """
    Exponentially Weighted Moving Average (EWMA) multi-horizon.
    
    Args:
        values: List of values (most recent last)
        alpha: Smoothing factor (0.3 ~ 7-day half-life)
    
    Returns:
        List of EWMA values (same length as input)
    """
    if not values:
        return []
    ewma = [float(values[0])]
    for v in values[1:]:
        ewma.append(alpha * float(v) + (1 - alpha) * ewma[-1])
    return ewma


def ewma_multi_horizon(
    values: List[float],
    alphas: Optional[List[float]] = None
) -> Dict[str, List[float]]:
    """
    EWMA at multiple horizons for pace/efficiency trends.
    
    Default alphas:
        - 0.15: long-term (~20 days)
        - 0.30: medium-term (~7 days)  
        - 0.50: short-term (~3 days)
    """
    if alphas is None:
        alphas = [0.15, 0.30, 0.50]
    
    result = {}
    for alpha in alphas:
        horizon = "long" if alpha < 0.2 else ("medium" if alpha < 0.4 else "short")
        result[horizon] = ewma_series(values, alpha)
    return result


def situational_adjustments(
    home_abbr: str,
    away_abbr: str,
    home_rest: Optional[int],
    away_rest: Optional[int],
    home_b2b: int,
    away_b2b: int,
    is_b2b_home_return: bool = False,
    is_b2b_away_return: bool = False,
    altitude_bonus: bool = False,
) -> Dict[str, float]:
    """
    Situational adjustments for team factors:
    - Home court base (moderate)
    - B2B differentiating home return vs road trip
    - Altitude bonus for DEN/UTA
    - Rest advantage
    
    Returns dict with adjustment points.
    """
    # Home court advantage (moderate base)
    home_court_base = 1.85  # HOME_COURT_MODERN
    
    # B2B adjustments
    # B2B home return (playing at home after road game): less penalty
    # B2B road trip (playing away on second night): more penalty
    b2b_penalty = 1.8
    b2b_home_return_penalty = b2b_penalty * 0.8   # -1.44 pts
    b2b_road_trip_penalty = b2b_penalty * 1.2     # -2.16 pts
    
    # Altitude bonus (Denver +1.0, Utah +0.75)
    altitude_den = 1.0
    altitude_uta = 0.75
    
    adjustments = {
        "home_court": home_court_base,
        "home_b2b_adj": 0.0,
        "away_b2b_adj": 0.0,
        "home_altitude": 0.0,
        "away_altitude": 0.0,
        "rest_advantage": 0.0,
    }
    
    # B2B adjustments
    if home_b2b:
        if is_b2b_home_return:
            adjustments["home_b2b_adj"] = -b2b_home_return_penalty
        else:
            adjustments["home_b2b_adj"] = -b2b_road_trip_penalty
    
    if away_b2b:
        if is_b2b_away_return:
            adjustments["away_b2b_adj"] = -b2b_home_return_penalty
        else:
            adjustments["away_b2b_adj"] = -b2b_road_trip_penalty
    
    # Altitude
    if home_abbr.upper() == "DEN":
        adjustments["home_altitude"] = altitude_den
    elif home_abbr.upper() == "UTA":
        adjustments["home_altitude"] = altitude_uta
    
    if away_abbr.upper() == "DEN":
        adjustments["away_altitude"] = altitude_den
    elif away_abbr.upper() == "UTA":
        adjustments["away_altitude"] = altitude_uta
    
    # Rest advantage (difference in rest days)
    if home_rest is not None and away_rest is not None:
        rest_diff = home_rest - away_rest
        if rest_diff > 0:
            adjustments["rest_advantage"] = min(rest_diff * 0.15, 0.6)
        elif rest_diff < 0:
            adjustments["rest_advantage"] = max(rest_diff * 0.15, -0.6)
    
    return adjustments


def rotation_adjustment(
    injuries: List[Dict[str, Any]],
    team_abbr: str,
    starters_min_threshold: float = 28.0,
    bench_quality_penalty: float = 0.5
) -> Dict[str, float]:
    """
    Adjustment for rotation depth based on injuries.
    - Key starter out: larger impact
    - Bench quality matters (simplified proxy)
    
    Returns dict with offensive/defensive adjustment points.
    """
    team_injuries = [inj for inj in injuries if inj.get("team_abbr", "").upper() == team_abbr.upper()]
    
    off_impact = 0.0
    def_impact = 0.0
    rotation_impact = 0.0
    
    for inj in team_injuries:
        if inj.get("status", "").lower() not in ("out", "doubtful"):
            continue
        
        minutes = float(inj.get("minutes_per_game", 0) or 0)
        is_starter = minutes >= starters_min_threshold
        
        impact = float(inj.get("impact_pts", 0) or 0)
        off_impact_pts = float(inj.get("off_impact_pts", 0) or 0)
        def_impact_pts = float(inj.get("def_impact_pts", 0) or 0)
        
        if is_starter:
            off_impact += off_impact_pts
            def_impact += def_impact_pts
            rotation_impact += bench_quality_penalty
        else:
            # Bench player - smaller impact
            off_impact += off_impact_pts * 0.5
            def_impact += def_impact_pts * 0.5
            rotation_impact += bench_quality_penalty * 0.3
    
    return {
        "off_impact": off_impact,
        "def_impact": def_impact,
        "rotation_impact": rotation_impact,
    }


def calculate_situational_efficiencies(
    home_ortg: float,
    home_drtg: float,
    away_ortg: float,
    away_drtg: float,
    situational_adj: Dict[str, float],
    rotation_home: Dict[str, float],
    rotation_away: Dict[str, float],
) -> Tuple[float, float, float, float]:
    """
    Apply situational and rotation adjustments to team efficiencies.
    """
    # Home court advantage
    h_off = home_ortg + situational_adj.get("home_court", 0) / 2.0
    a_off = away_ortg - situational_adj.get("home_court", 0) / 2.0
    
    # Altitude
    h_off += situational_adj.get("home_altitude", 0) * 0.5
    h_def = home_drtg - situational_adj.get("home_altitude", 0) * 0.5
    a_off -= situational_adj.get("away_altitude", 0) * 0.5
    a_def = away_drtg + situational_adj.get("away_altitude", 0) * 0.5
    
    # B2B
    h_off += situational_adj.get("home_b2b_adj", 0) * 0.6
    a_off += situational_adj.get("away_b2b_adj", 0) * 0.6
    h_def -= situational_adj.get("home_b2b_adj", 0) * 0.4
    a_def -= situational_adj.get("away_b2b_adj", 0) * 0.4
    
    # Rest advantage
    rest_adv = situational_adj.get("rest_advantage", 0)
    h_off += rest_adv * 0.5
    a_off -= rest_adv * 0.5
    
    # Rotation impact from injuries
    h_off -= rotation_home.get("off_impact", 0)
    h_def += rotation_home.get("def_impact", 0)
    a_off -= rotation_away.get("off_impact", 0)
    a_def += rotation_away.get("def_impact", 0)
    
    # Rotation depth penalty
    h_off -= rotation_home.get("rotation_impact", 0)
    h_def += rotation_home.get("rotation_impact", 0)
    a_off -= rotation_away.get("rotation_impact", 0)
    a_def += rotation_away.get("rotation_impact", 0)
    
    # Clamp to reasonable bounds
    h_off = max(92.0, min(132.0, h_off))
    a_off = max(92.0, min(132.0, a_off))
    h_def = max(92.0, min(132.0, h_def))
    a_def = max(92.0, min(132.0, a_def))
    
    return h_off, h_def, a_off, a_def


# ============================================================================
# Devigging Methods (already re-exported from model_engine)
# ============================================================================

def devig_multiplicative(
    decimal_a: Optional[float],
    decimal_b: Optional[float]
) -> Optional[Tuple[float, float]]:
    """Multiplicative devigging (default for Spread/Total)."""
    if not decimal_a or not decimal_b:
        return None
    da, db = float(decimal_a), float(decimal_b)
    if da <= 1.0 or db <= 1.0:
        return None
    q_a, q_b = 1.0 / da, 1.0 / db
    total = q_a + q_b
    if total <= 1.0:
        return q_a / total, q_b / total
    return q_a / total, q_b / total


def devig_shin_2way(
    decimal_a: Optional[float],
    decimal_b: Optional[float]
) -> Optional[Tuple[float, float]]:
    """Shin method: assumes proportional insider trading."""
    if not decimal_a or not decimal_b:
        return None
    da = float(decimal_a)
    db = float(decimal_b)
    if da <= 1.0 or db <= 1.0:
        return None
    q_a = 1.0 / da
    q_b = 1.0 / db
    total = q_a + q_b
    margin = total - 1.0
    if margin <= 0:
        return q_a / total, q_b / total
    p_a_raw = q_a / total
    z = (math.sqrt(margin**2 + 4*margin*(1-p_a_raw)) - margin) / 2.0
    p_a = (q_a - z) / (1.0 - z)
    p_b = 1.0 - p_a
    return clamp(p_a, 0.001, 0.999), clamp(p_b, 0.001, 0.999)


def devig_ml_conservative(
    decimal_a: Optional[float],
    decimal_b: Optional[float]
) -> Optional[Tuple[float, float]]:
    """
    Conservative Moneyline devigging for heavy favorites (|american| > 250).
    Uses multiplicative-Shin average to avoid false +EV on heavy favorites.
    """
    if not decimal_a or not decimal_b:
        return None
    da, db = float(decimal_a), float(decimal_b)
    if da <= 1.0 or db <= 1.0:
        return None
    
    # Check if either side is heavy favorite (> |250|)
    def is_heavy_favorite(decimal_odds: float) -> bool:
        if decimal_odds <= 1.0:
            return False
        american = prob_to_american(1.0 / decimal_odds)
        return abs(american) > 250
    
    heavy_a = is_heavy_favorite(da)
    heavy_b = is_heavy_favorite(db)
    
    # If no heavy favorite, use standard multiplicative
    if not heavy_a and not heavy_b:
        return devig_multiplicative(da, db)
    
    # For heavy favorite games, use average of multiplicative and Shin
    mult = devig_multiplicative(da, db)
    shin = devig_shin_2way(da, db)
    
    if mult and shin:
        return (
            clamp((mult[0] + shin[0]) / 2.0, 0.001, 0.999),
            clamp((mult[1] + shin[1]) / 2.0, 0.001, 0.999)
        )
    elif mult:
        return mult
    elif shin:
        return shin
    return q_a / total, q_b / total


def devig_worst_case_conservative(
    decimal_a: Optional[float],
    decimal_b: Optional[float]
) -> Optional[Tuple[float, float]]:
    """
    Worst-case devigging: uses multiple methods and selects most conservative
    probability for each side to avoid false +EV on underdogs.
    """
    if not decimal_a or not decimal_b:
        return None
    da, db = float(decimal_a), float(decimal_b)
    if da <= 1.0 or db <= 1.0:
        return None
    
    q_a, q_b = 1.0 / da, 1.0 / db
    total = q_a + q_b
    
    methods = []
    
    # Multiplicative
    methods.append(("mult", q_a / total, q_b / total))
    
    # Power
    power = devig_power_balanced(da, db)
    if power:
        methods.append(("power", power[0], power[1]))
    
    # Additive/Shin
    margin = total - 1.0
    if margin > 0:
        p_a = (q_a - margin / 2.0) / (1.0 - margin)
        p_b = (q_b - margin / 2.0) / (1.0 - margin)
        methods.append(("additive", max(0.001, min(0.999, p_a)), max(0.001, min(0.999, p_b))))
    
    # Shin
    shin = devig_shin_2way(da, db)
    if shin:
        methods.append(("shin", shin[0], shin[1]))
    
    # Probit
    z = norm_ppf(q_a / total)
    p_a = normal_cdf(z - margin / 2.0)
    methods.append(("probit", max(0.001, min(0.999, p_a)), max(0.001, min(0.999, 1.0 - p_a))))
    
    if not methods:
        return q_a / total, q_b / total
    
    # Select most conservative for each side
    p_a_vals = [m[1] for m in methods]
    p_b_vals = [m[2] for m in methods]
    
    # Favorite (p > 0.5): minimum probability (min edge)
    # Underdog (p < 0.5): maximum probability (min edge)
    p_a_is_fav = q_a / total > 0.5
    p_b_is_fav = q_b / total > 0.5
    
    if p_a_is_fav:
        p_a_conservative = min(p_a_vals)
    else:
        p_a_conservative = max(p_a_vals)
    
    if p_b_is_fav:
        p_b_conservative = min(p_b_vals)
    else:
        p_b_conservative = max(p_b_vals)
    
    return p_a_conservative, p_b_conservative


# ============================================================================
# Closing Line Value (CLV) & Fractional Kelly Stake Sizing
# ============================================================================

def calculate_clv(
    pick_odds: float,
    pick_prob: float,
    closing_odds: float,
    push_prob: float = 0.0,
    method: str = "multiplicative"
) -> Optional[Dict[str, float]]:
    """
    Calculate Closing Line Value (CLV) for a pick.
    
    CLV measures how much better/worse the pick odds were compared to the closing line.
    Uses devigging to get fair probabilities from closing odds.
    
    Args:
        pick_odds: Decimal odds at which the pick was made
        pick_prob: Model probability at pick time
        closing_odds: Decimal odds at closing
        push_prob: Push probability for the market
        method: Devigging method ("multiplicative", "shin", "conservative")
    
    Returns:
        Dict with CLV metrics or None if insufficient data
    """
    if not pick_odds or not closing_odds or pick_odds <= 1.0 or closing_odds <= 1.0:
        return None
    
    # Get fair probability from closing odds
    if method == "shin":
        fair_result = devig_shin_2way(closing_odds, None)
    elif method == "conservative":
        fair_result = devig_ml_conservative(closing_odds, None)
    else:
        fair_result = devig_multiplicative(closing_odds, None)
    
    # Need both sides for proper devigging
    if not fair_result:
        return None
    
    # For CLV, we need the fair probability of our selection
    # If we have only one side's closing odds, we need the other side
    # For now, assume we have both sides from market data
    
    # Calculate expected value at pick time vs closing
    pick_ev = pick_prob * (pick_odds - 1.0) - (1.0 - pick_prob)
    
    # Fair probability from closing (devigged)
    fair_prob = fair_result[0] if fair_result else None
    if fair_prob is None:
        return None
    
    # CLV = (fair_prob * (pick_odds - 1)) - (1 - fair_prob)
    # This represents the expected value of the pick at closing fair probability
    clv = fair_prob * (pick_odds - 1.0) - (1.0 - fair_prob)
    
    # CLV percentage (relative to stake)
    clv_pct = clv * 100.0
    
    # Beating the closing line: positive CLV means we got better odds than closing
    beat_closing = clv > 0
    
    return {
        "clv": round(clv, 4),
        "clv_pct": round(clv_pct, 2),
        "beat_closing": beat_closing,
        "fair_prob": round(fair_prob, 4),
        "pick_ev": round(pick_ev, 4),
    }


def calculate_clv_from_market(
    pick_key: str,
    pick_odds: float,
    pick_prob: float,
    closing_lines: Dict[str, float],
    push_prob: float = 0.0,
    market: str = "ml"
) -> Optional[Dict[str, float]]:
    """
    Calculate CLV using full market closing lines (both sides).
    
    Args:
        pick_key: Key identifying the pick (e.g., "ml:home", "spread:home", "total:over")
        pick_odds: Decimal odds at pick time
        pick_prob: Model probability at pick time
        closing_lines: Dict with closing odds for both sides
                      e.g., {"ml_home": 1.9, "ml_away": 2.1}
        push_prob: Push probability
        market: Market type ("ml", "spread", "total")
    
    Returns:
        Dict with CLV metrics
    """
    if not pick_odds or pick_odds <= 1.0:
        return None
    
    # Determine which closing odds to use based on pick
    if market == "ml":
        closing_odds = closing_lines.get("ml_home") if "home" in pick_key else closing_lines.get("ml_away")
        opp_odds = closing_lines.get("ml_away") if "home" in pick_key else closing_lines.get("ml_home")
    elif market == "spread":
        closing_odds = closing_lines.get("spread_home") if "home" in pick_key else closing_lines.get("spread_away")
        opp_odds = closing_lines.get("spread_away") if "home" in pick_key else closing_lines.get("spread_home")
    elif market == "total":
        closing_odds = closing_lines.get("total_over") if "over" in pick_key else closing_lines.get("total_under")
        opp_odds = closing_lines.get("total_under") if "over" in pick_key else closing_lines.get("total_over")
    else:
        closing_odds = closing_lines.get(pick_key)
        opp_odds = None
    
    if not closing_odds or closing_odds <= 1.0:
        return None
    
    # Devig using both sides if available
    if opp_odds and opp_odds > 1.0:
        fair_result = devig_multiplicative(closing_odds, opp_odds)
        fair_prob = fair_result[0] if "home" in pick_key or "over" in pick_key else fair_result[1]
    else:
        # Single side only - use implied prob with assumption
        fair_prob = 1.0 / closing_odds
    
    if fair_prob is None or fair_prob <= 0 or fair_prob >= 1:
        return None
    
    # Pick EV at pick time
    pick_ev = pick_prob * (pick_odds - 1.0) - (1.0 - pick_prob)
    
    # CLV: EV using closing fair probability
    clv = fair_prob * (pick_odds - 1.0) - (1.0 - fair_prob)
    clv_pct = clv * 100.0
    
    # Beating the closing line
    beat_closing = clv > 0
    
    # Edge over implied at closing
    implied_closing = 1.0 / closing_odds
    edge_vs_closing = pick_prob - implied_closing
    
    return {
        "clv": round(clv, 4),
        "clv_pct": round(clv_pct, 2),
        "beat_closing": beat_closing,
        "fair_prob": round(fair_prob, 4),
        "implied_closing": round(implied_closing, 4),
        "edge_vs_closing": round(edge_vs_closing, 4),
        "pick_ev": round(pick_ev, 4),
        "pick_odds": pick_odds,
        "closing_odds": closing_odds,
    }


def fractional_kelly_stake(
    probability: float,
    decimal_odds: float,
    push_prob: float = 0.0,
    fraction: float = 0.25,
    max_stake: float = 0.10,
    min_prob_for_kelly: float = 0.51
) -> Dict[str, float]:
    """
    Calculate fractional Kelly stake with conservative defaults.
    
    Args:
        probability: Model win probability
        decimal_odds: Decimal odds
        push_prob: Push probability
        fraction: Kelly fraction (0.25 = quarter Kelly, conservative)
        max_stake: Maximum stake as fraction of bankroll
        min_prob_for_kelly: Minimum probability to recommend Kelly (avoid longshots)
    
    Returns:
        Dict with stake recommendations
    """
    if not decimal_odds or decimal_odds <= 1.0 or probability <= 0 or probability >= 1:
        return {
            "kelly_full": 0.0,
            "kelly_fractional": 0.0,
            "recommended_stake": 0.0,
            "recommended_stake_pct": 0.0,
            "ev_per_unit": 0.0,
            "recommend": False,
            "reason": "Invalid inputs"
        }
    
    # EV per unit
    ev_per_unit = probability * (decimal_odds - 1.0) - (1.0 - probability)
    
    # Full Kelly
    b = decimal_odds - 1.0
    kelly_full = (probability * b - (1.0 - probability)) / b if b > 0 else 0.0
    
    # Only recommend if EV > 0 and probability exceeds minimum
    recommend = ev_per_unit > 0 and probability >= min_prob_for_kelly
    
    if not recommend:
        return {
            "kelly_full": round(max(0.0, kelly_full), 4),
            "kelly_fractional": 0.0,
            "recommended_stake": 0.0,
            "recommended_stake_pct": 0.0,
            "ev_per_unit": round(ev_per_unit, 4),
            "recommend": False,
            "reason": "Negative EV or probability too low"
        }
    
    # Fractional Kelly
    kelly_fractional = kelly_full * fraction
    recommended_stake = min(kelly_fractional, max_stake)
    
    # Cap at reasonable level for <200 settled games
    # Conservative: 0.25x Kelly, max 2.5% of bankroll
    conservative_fraction = 0.25
    conservative_max = 0.025
    kelly_conservative = min(kelly_full * conservative_fraction, conservative_max)
    
    return {
        "kelly_full": round(max(0.0, kelly_full), 4),
        "kelly_fractional": round(kelly_fractional, 4),
        "kelly_conservative": round(kelly_conservative, 4),
        "recommended_stake": round(recommended_stake, 4),
        "recommended_stake_pct": round(recommended_stake * 100, 2),
        "ev_per_unit": round(ev_per_unit, 4),
        "recommend": recommend,
        "reason": "Positive EV" if recommend else "Negative EV or low probability"
    }


def aggregate_clv_metrics(
    settled_picks: List[Dict[str, Any]],
    min_picks: int = 10
) -> Dict[str, Any]:
    """
    Aggregate CLV metrics across settled picks for performance tracking.
    
    Args:
        settled_picks: List of settled picks with CLV data
        min_picks: Minimum picks for meaningful statistics
    
    Returns:
        Dict with aggregate CLV metrics
    """
    if not settled_picks or len(settled_picks) < min_picks:
        return {
            "total_picks": len(settled_picks) if settled_picks else 0,
            "mean_clv": 0.0,
            "median_clv": 0.0,
            "beat_closing_rate": 0.0,
            "positive_clv_rate": 0.0,
            "mean_ev": 0.0,
            "sample_size": len(settled_picks) if settled_picks else 0,
            "insufficient_data": True,
        }
    
    clv_values = [p.get("clv", 0) for p in settled_picks if p.get("clv") is not None]
    clv_pct_values = [p.get("clv_pct", 0) for p in settled_picks if p.get("clv_pct") is not None]
    beat_closing = [p.get("beat_closing", False) for p in settled_picks]
    positive_clv = [p.get("clv", 0) > 0 for p in settled_picks]
    ev_values = [p.get("pick_ev", 0) for p in settled_picks if p.get("pick_ev") is not None]
    
    import statistics
    
    return {
        "total_picks": len(settled_picks),
        "mean_clv": round(statistics.mean(clv_values), 4) if clv_values else 0.0,
        "median_clv": round(statistics.median(clv_values), 4) if clv_values else 0.0,
        "mean_clv_pct": round(statistics.mean(clv_pct_values), 2) if clv_pct_values else 0.0,
        "median_clv_pct": round(statistics.median(clv_pct_values), 2) if clv_pct_values else 0.0,
        "beat_closing_rate": round(sum(beat_closing) / len(beat_closing), 4) if beat_closing else 0.0,
        "positive_clv_rate": round(sum(positive_clv) / len(positive_clv), 4) if positive_clv else 0.0,
        "mean_ev": round(statistics.mean(ev_values), 4) if ev_values else 0.0,
        "std_clv": round(statistics.stdev(clv_values), 4) if len(clv_values) > 1 else 0.0,
        "sample_size": len(clv_values),
        "insufficient_data": False,
    }


# ============================================================================
# EV Calculation & Pick Selection (Unified for ORACLE & AUDITOR)
# ============================================================================

def _ev_value(m: Dict[str, Any]) -> float:
    # EV crudo (prob x cuota, sin cap ni gate) para comparar lados ML/Spread
    # en igualdad de condiciones; respaldo al ev_pct visible de la fila.
    try:
        p = m.get("prob")
        odds = m.get("odds")
        if p is not None and odds:
            p = float(p)
            odds = float(odds)
            if odds > 1.0:
                push = float(m.get("push") or 0.0)
                return round((p * (odds - 1.0) - max(0.0, 1.0 - p - push)) * 100.0, 1)
    except Exception:
        pass
    v = m.get("ev_pct")
    return float(v) if v is not None else -9.0


def select_two_picks(markets: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Selecciona exactamente 2 picks de equipo:
    1) mejor Total (ALTA/BAJA) por EV con línea;
    2) mejor Lado (ML o Spread) por EV.
    Fuente única compartida por ORACLE y AUDITOR.
    """
    # Filter totals with market line
    totals = [m for m in markets if m.get("market") == "total" 
              and m.get("line") is not None and m.get("market_line")]
    total_pick = max(totals, key=lambda m: (_ev_value(m), float(m.get("prob") or 0)), default=None)
    
    # Filter sides (ML or Spread) with market line
    sides = [m for m in markets if m.get("market") in ("ml", "spread")
             and (m.get("market_line") or m.get("market") == "ml")]
    side_pick = max(sides, key=lambda m: (_ev_value(m), float(m.get("prob") or 0)), default=None)
    
    out = []
    if total_pick:
        out.append({
            "market": "total", 
            "selection": total_pick.get("selection"),
            "label": total_pick.get("label"), 
            "prob": total_pick.get("prob"),
            "odds": _best_odds(total_pick), 
            "line": total_pick.get("line"),
            "ev_pct": total_pick.get("ev_pct"),
            "model_delta": total_pick.get("model_delta"),
            "explanation": total_pick.get("explanation", "")
        })
    if side_pick:
        out.append({
            "market": side_pick.get("market"), 
            "selection": side_pick.get("selection"),
            "label": side_pick.get("label"), 
            "prob": side_pick.get("prob"),
            "odds": _best_odds(side_pick), 
            "line": side_pick.get("line"),
            "ev_pct": side_pick.get("ev_pct"),
            "model_delta": side_pick.get("model_delta"),
            "explanation": side_pick.get("explanation", "")
        })
    return out


def _best_odds(m: Dict[str, Any]) -> Optional[float]:
    o = m.get("odds")
    try:
        return float(o) if o is not None else None
    except (TypeError, ValueError):
        return None


def build_market_rows(
    probabilities: Dict[str, float],
    market_lines: Dict[str, Dict[str, Any]],
    projection: Dict[str, float],
    exp_margin: float,
    exp_total: float,
) -> List[Dict[str, Any]]:
    """
    Build market rows with probabilities, odds, lines, EV for all team markets.
    Used by both frontend (via API) and analytics_service.
    """
    rows = []
    
    # Moneyline
    for side in ["home", "away"]:
        key = f"ml:{side}"
        prob = probabilities.get(key.replace(":", "_"))
        if prob is None:
            prob = probabilities.get(f"ml_{side}", 0.5)
        line_data = market_lines.get(key)
        odds = line_data.get("odds") if line_data else None
        ev = ev_per_unit(prob, odds) if odds else None
        rows.append({
            "market": "ml",
            "selection": side,
            "key": key,
            "label": f"{side.upper()} Moneyline",
            "prob": prob,
            "odds": odds,
            "line": None,
            "market_line": odds is not None,
            "ev_pct": round(ev * 100, 1) if ev is not None else None,
            "implied": implied_probability(odds) if odds else None,
        })
    
    # Spread
    spread_line = None
    for sel in ["home", "away"]:
        key = f"spread:{sel}"
        line_data = market_lines.get(key)
        if line_data and line_data.get("line") is not None:
            spread_line = line_data["line"] if sel == "home" else -line_data["line"]
            break
    
    if spread_line is not None:
        for side in ["home", "away"]:
            key = f"spread:{side}"
            prob = probabilities.get(key.replace(":", "_"))
            if prob is None:
                prob = probabilities.get(f"spread_{side}", 0.5)
            line_data = market_lines.get(key)
            odds = line_data.get("odds") if line_data else None
            line = line_data.get("line") if line_data else (spread_line if side == "home" else -spread_line)
            ev = ev_per_unit(prob, odds) if odds else None
            model_delta = (exp_margin + line) if side == "home" else (-exp_margin - line)
            rows.append({
                "market": "spread",
                "selection": side,
                "key": key,
                "label": f"{side.upper()} Spread {line:+.1f}",
                "prob": prob,
                "odds": odds,
                "line": line,
                "market_line": True,
                "ev_pct": round(ev * 100, 1) if ev is not None else None,
                "implied": implied_probability(odds) if odds else None,
                "model_delta": round(model_delta, 1),
            })
    else:
        # No market line, use projection
        for side in ["home", "away"]:
            key = f"spread:{side}"
            prob = probabilities.get(key.replace(":", "_"), 0.5)
            rows.append({
                "market": "spread",
                "selection": side,
                "key": key,
                "label": f"{side.upper()} Spread (proj)",
                "prob": prob,
                "odds": None,
                "line": None,
                "market_line": False,
                "ev_pct": None,
                "implied": None,
                "model_delta": None,
            })
    
    # Total
    total_line = market_lines.get("total:over", {}).get("line") or market_lines.get("total:under", {}).get("line")
    if total_line is not None:
        for side in ["over", "under"]:
            key = f"total:{side}"
            prob = probabilities.get(key.replace(":", "_"))
            if prob is None:
                prob = probabilities.get(side, 0.5)
            line_data = market_lines.get(key)
            odds = line_data.get("odds") if line_data else None
            ev = ev_per_unit(prob, odds) if odds else None
            model_delta = (exp_total - total_line) if side == "over" else (total_line - exp_total)
            rows.append({
                "market": "total",
                "selection": side,
                "key": key,
                "label": f"{side.upper()} {total_line:.1f}",
                "prob": prob,
                "odds": odds,
                "line": total_line,
                "market_line": True,
                "ev_pct": round(ev * 100, 1) if ev is not None else None,
                "implied": implied_probability(odds) if odds else None,
                "model_delta": round(model_delta, 1),
            })
    else:
        for side in ["over", "under"]:
            key = f"total:{side}"
            prob = probabilities.get(key.replace(":", "_"), 0.5)
            rows.append({
                "market": "total",
                "selection": side,
                "key": key,
                "label": f"{side.upper()} (proj)",
                "prob": prob,
                "odds": None,
                "line": None,
                "market_line": False,
                "ev_pct": None,
                "implied": None,
                "model_delta": None,
            })
    
    # Team Totals
    for market_key, team_key in [("tt_home", "home"), ("tt_away", "away")]:
        tt_line = market_lines.get(f"{market_key}:over", {}).get("line") or market_lines.get(f"{market_key}:under", {}).get("line")
        projected = projection.get(f"{team_key}_pts", 0)
        if tt_line is not None:
            for side in ["over", "under"]:
                key = f"{market_key}:{side}"
                prob = probabilities.get(key.replace(":", "_"))
                if prob is None:
                    prob = probabilities.get(f"{team_key}_tt_{side}", 0.5)
                line_data = market_lines.get(key)
                odds = line_data.get("odds") if line_data else None
                ev = ev_per_unit(prob, odds) if odds else None
                model_delta = (projected - tt_line) if side == "over" else (tt_line - projected)
                rows.append({
                    "market": market_key,
                    "selection": side,
                    "key": key,
                    "label": f"{team_key.upper()} Team Total {side.upper()} {tt_line:.1f}",
                    "prob": prob,
                    "odds": odds,
                    "line": tt_line,
                    "market_line": True,
                    "ev_pct": round(ev * 100, 1) if ev is not None else None,
                    "implied": implied_probability(odds) if odds else None,
                    "model_delta": round(model_delta, 1),
                })
        else:
            for side in ["over", "under"]:
                key = f"{market_key}:{side}"
                prob = probabilities.get(key.replace(":", "_"), 0.5)
                rows.append({
                    "market": market_key,
                    "selection": side,
                    "key": key,
                    "label": f"{team_key.upper()} Team Total {side.upper()} (proj)",
                    "prob": prob,
                    "odds": None,
                    "line": None,
                    "market_line": False,
                    "ev_pct": None,
                    "implied": None,
                    "model_delta": None,
                })
    
    return rows


# ============================================================================
# Error Diagnosis Engine (AUDITOR)
# ============================================================================

def diagnose_pick_error(
    prediction: Dict[str, Any],
    box_score: Dict[str, Any],
    market_lines: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Diagnostica por qué falló un pick comparando predicción vs box score real.
    
    Returns:
        Dict con diagnosis por mercado, desviaciones y factores contribuyentes.
    """
    diagnosis = {
        "game_id": prediction.get("game_id"),
        "markets": {},
        "summary": {
            "total_picks": 0,
            "failed_picks": 0,
            "primary_failure_reasons": [],
        },
    }
    
    # Métricas reales del box score
    actual = {
        "home_pts": box_score.get("home_pts"),
        "away_pts": box_score.get("away_pts"),
        "home_pace": box_score.get("home_pace"),
        "away_pace": box_score.get("away_pace"),
        "home_ortg": box_score.get("home_ortg"),
        "away_ortg": box_score.get("away_ortg"),
        "home_drtg": box_score.get("home_drtg"),
        "away_drtg": box_score.get("away_drtg"),
        "home_efg_pct": box_score.get("home_efg_pct"),
        "away_efg_pct": box_score.get("away_efg_pct"),
        "home_tov_pct": box_score.get("home_tov_pct"),
        "away_tov_pct": box_score.get("away_tov_pct"),
        "home_ft_rate": box_score.get("home_ft_rate"),
        "away_ft_rate": box_score.get("away_ft_rate"),
        "home_fg3m": box_score.get("home_fg3m"),
        "home_fg3a": box_score.get("home_fg3a"),
        "away_fg3m": box_score.get("away_fg3m"),
        "away_fg3a": box_score.get("away_fg3a"),
    }
    
    # Métricas proyectadas
    projected = {
        "home_pts": prediction.get("home_pts"),
        "away_pts": prediction.get("away_pts"),
        "exp_margin": prediction.get("exp_margin"),
        "exp_total": prediction.get("exp_total"),
        "home_pace": prediction.get("home_poss"),
        "away_pace": prediction.get("away_poss"),
        "home_ortg": prediction.get("home_ortg_adj"),
        "away_ortg": prediction.get("away_ortg_adj"),
        "home_drtg": prediction.get("home_drtg_adj"),
        "away_drtg": prediction.get("away_drtg_adj"),
    }
    
    # Líneas de mercado
    spread_line = market_lines.get("spread:home", {}).get("line")
    total_line = market_lines.get("total:over", {}).get("line")
    home_tt_line = market_lines.get("tt_home:over", {}).get("line")
    away_tt_line = market_lines.get("tt_away:over", {}).get("line")
    
    # Diagnóstico por mercado
    markets_to_check = [
        ("ml", "Moneyline", prediction.get("res_ml")),
        ("spread", "Spread", prediction.get("res_spread")),
        ("total", "Total O/U", prediction.get("res_total")),
    ]
    
    if home_tt_line is not None:
        markets_to_check.append(("tt_home", "Team Total Home", prediction.get("res_home_tt")))
    if away_tt_line is not None:
        markets_to_check.append(("tt_away", "Team Total Away", prediction.get("res_away_tt")))
    
    failure_reasons = []
    
    for market_key, market_name, result in markets_to_check:
        if result is None:
            continue
        
        diagnosis["summary"]["total_picks"] += 1
        is_failure = result == 0
        if is_failure:
            diagnosis["summary"]["failed_picks"] += 1
        
        market_diag = {
            "market": market_name,
            "result": "ACIERTO" if result == 1 else "FALLO" if result == 0 else "PUSH",
            "deviations": {},
            "contributing_factors": [],
        }
        
        if market_key in ("ml", "spread"):
            # Diagnóstico de margen
            actual_margin = (actual["home_pts"] or 0) - (actual["away_pts"] or 0)
            proj_margin = projected.get("exp_margin")
            if proj_margin is not None and actual_margin is not None:
                dev = actual_margin - proj_margin
                market_diag["deviations"]["margin"] = round(dev, 1)
                if abs(dev) > 5:
                    market_diag["contributing_factors"].append(f"Desvío margen {dev:+.1f} pts")
            
            # Eficiencia ofensiva/defensiva
            if actual["home_ortg"] and projected.get("home_ortg"):
                ortg_dev = actual["home_ortg"] - projected["home_ortg"]
                if abs(ortg_dev) > 3:
                    market_diag["contributing_factors"].append(f"ORTG local {ortg_dev:+.1f}")
            
            if actual["away_ortg"] and projected.get("away_ortg"):
                ortg_dev = actual["away_ortg"] - projected["away_ortg"]
                if abs(ortg_dev) > 3:
                    market_diag["contributing_factors"].append(f"ORTG visita {ortg_dev:+.1f}")
            
            # Triples (efecto volatilidad)
            home_3p_pct = None
            if actual["home_fg3a"] and actual["home_fg3a"] > 0:
                home_3p_pct = 100.0 * actual["home_fg3m"] / actual["home_fg3a"]
            away_3p_pct = None
            if actual["away_fg3a"] and actual["away_fg3a"] > 0:
                away_3p_pct = 100.0 * actual["away_fg3m"] / actual["away_fg3a"]
            
            # Detección de anomalía de triples
            if home_3p_pct is not None and (home_3p_pct < 30 or home_3p_pct > 45):
                market_diag["contributing_factors"].append(f"Triples local anómalos {home_3p_pct:.1f}%")
            if away_3p_pct is not None and (away_3p_pct < 30 or away_3p_pct > 45):
                market_diag["contributing_factors"].append(f"Triples visita anómalos {away_3p_pct:.1f}%")
            
            # CLV (Closing Line Value)
            if spread_line is not None and market_key == "spread":
                clv = prediction.get("clv_spread")
                if clv is not None and clv < -0.5:
                    market_diag["contributing_factors"].append(f"CLV negativo spread {clv:+.2f}")
        
        elif market_key == "total":
            # Diagnóstico de totales
            actual_total = (actual["home_pts"] or 0) + (actual["away_pts"] or 0)
            proj_total = projected.get("exp_total")
            if proj_total is not None and actual_total is not None:
                dev = actual_total - proj_total
                market_diag["deviations"]["total"] = round(dev, 1)
                if abs(dev) > 6:
                    market_diag["contributing_factors"].append(f"Desvío total {dev:+.1f} pts")
            
            # Pace
            actual_pace = (actual["home_pace"] or 0 + actual["away_pace"] or 0) / 2 if actual["home_pace"] and actual["away_pace"] else None
            proj_pace = (projected.get("home_pace") or 0 + projected.get("away_pace") or 0) / 2 if projected.get("home_pace") and projected.get("away_pace") else None
            if actual_pace and proj_pace:
                pace_dev = actual_pace - proj_pace
                market_diag["deviations"]["pace"] = round(pace_dev, 1)
                if abs(pace_dev) > 2:
                    market_diag["contributing_factors"].append(f"Pace {pace_dev:+.1f} posesiones")
            
            # CLV total
            if total_line is not None:
                clv = prediction.get("clv_total")
                if clv is not None and clv < -0.5:
                    market_diag["contributing_factors"].append(f"CLV negativo total {clv:+.2f}")
        
        elif market_key in ("tt_home", "tt_away"):
            # Team totals
            team = "home" if market_key == "tt_home" else "away"
            actual_tt = actual.get(f"{team}_pts")
            proj_tt = projected.get(f"{team}_pts")
            line = home_tt_line if team == "home" else away_tt_line
            if proj_tt is not None and actual_tt is not None:
                dev = actual_tt - proj_tt
                market_diag["deviations"]["team_total"] = round(dev, 1)
                if abs(dev) > 5:
                    market_diag["contributing_factors"].append(f"Team total {team} {dev:+.1f}")
        
        diagnosis["markets"][market_key] = market_diag
        failure_reasons.extend(market_diag["contributing_factors"])
    
    # Resumen de razones principales
    from collections import Counter
    reason_counts = Counter(failure_reasons)
    diagnosis["summary"]["primary_failure_reasons"] = [
        {"reason": r, "count": c} for r, c in reason_counts.most_common(3)
    ]
    
    return diagnosis


def compute_adjustment_factors(
    diagnoses: List[Dict[str, Any]],
    min_samples: int = 10,
    max_adjustment: float = 0.15,
) -> Dict[str, float]:
    """
    Calcula factores de ajuste acotados basados en diagnósticos acumulados.
    
    Anti-overfitting:
    - Requiere mínimo de muestras
    - Limita magnitud del ajuste
    - Usa mediana (robusta) en lugar de media
    - Solo ajusta si hay consistencia direccional
    """
    if len(diagnoses) < min_samples:
        return {}
    
    adjustments = {}
    
    # Agrupar desviaciones por tipo
    margin_devs = []
    total_devs = []
    pace_devs = []
    ortg_home_devs = []
    ortg_away_devs = []
    
    for d in diagnoses:
        for mkt_key, mkt_diag in d.get("markets", {}).items():
            devs = mkt_diag.get("deviations", {})
            if "margin" in devs:
                margin_devs.append(devs["margin"])
            if "total" in devs:
                total_devs.append(devs["total"])
            if "pace" in devs:
                pace_devs.append(devs["pace"])
    
    # Función helper: mediana robusta con límite
    def bounded_median(vals: List[float], max_adj: float) -> float:
        if not vals:
            return 0.0
        sorted_vals = sorted(vals)
        n = len(sorted_vals)
        median = sorted_vals[n // 2] if n % 2 == 1 else (sorted_vals[n//2 - 1] + sorted_vals[n//2]) / 2
        return max(-max_adj, min(max_adj, median / 10.0))  # Escalar a factor
    
    # Solo ajustar si hay consistencia direccional (>60% mismo signo)
    def has_consistency(vals: List[float]) -> bool:
        if not vals:
            return False
        pos = sum(1 for v in vals if v > 0)
        neg = sum(1 for v in vals if v < 0)
        return max(pos, neg) / len(vals) > 0.6
    
    if has_consistency(margin_devs):
        adjustments["margin_bias"] = bounded_median(margin_devs, max_adjustment)
    
    if has_consistency(total_devs):
        adjustments["total_bias"] = bounded_median(total_devs, max_adjustment)
    
    if has_consistency(pace_devs):
        adjustments["pace_bias"] = bounded_median(pace_devs, max_adjustment)
    
    # Ajuste de dispersión (sigma) basado en error real vs predicho
    # Si errores reales consistentemente > sigma, aumentar sigma
    margin_errors = [d.get("markets", {}).get("spread", {}).get("deviations", {}).get("margin", 0) for d in diagnoses]
    total_errors = [d.get("markets", {}).get("total", {}).get("deviations", {}).get("total", 0) for d in diagnoses]
    
    if margin_errors:
        avg_abs_margin_err = sum(abs(e) for e in margin_errors) / len(margin_errors)
        # Si error promedio > 12 (sigma default), sugerir aumento
        if avg_abs_margin_err > 12:
            adjustments["margin_sd_factor"] = min(1.2, avg_abs_margin_err / 12.0)
    
    if total_errors:
        avg_abs_total_err = sum(abs(e) for e in total_errors) / len(total_errors)
        if avg_abs_total_err > 14:
            adjustments["total_sd_factor"] = min(1.2, avg_abs_total_err / 14.0)
    
    return adjustments


# ============================================================================
# Pick Explanation Generator (ORACLE - data-driven, concise)
# ============================================================================

def generate_pick_explanation(
    pick: Dict[str, Any],
    analysis: Dict[str, Any],
    game: Dict[str, Any],
    market_lines: Dict[str, Dict[str, Any]],
    learning_adjustments: Optional[Dict[str, float]] = None,
) -> str:
    """
    Genera una explicación corta (1 línea) para un pick basada en métricas reales.
    
    Args:
        pick: Dict con market, selection, label, prob, ev_pct, line, model_delta
        analysis: Dict con projection, two_picks, etc.
        game: Dict con home_abbr, away_abbr, status, etc.
        market_lines: Líneas de mercado para el partido
        learning_adjustments: Ajustes del AUDITOR si aplican
    
    Returns:
        String con explicación concisa para mostrar en UI.
    """
    proj = analysis.get("projection", {})
    market = pick.get("market")
    selection = pick.get("selection")
    prob = pick.get("prob")
    ev_pct = pick.get("ev_pct")
    line = pick.get("line")
    model_delta = pick.get("model_delta")
    
    home = game.get("home_abbr", "LOCAL")
    away = game.get("away_abbr", "VISITANTE")
    
    # Métricas base
    exp_margin = proj.get("exp_margin")
    exp_total = proj.get("exp_total")
    home_pace = proj.get("home_poss")
    away_pace = proj.get("away_poss")
    home_ortg = proj.get("home_ortg_adj")
    away_ortg = proj.get("away_ortg_adj")
    home_drtg = proj.get("home_drtg_adj")
    away_drtg = proj.get("away_drtg_adj")
    home_b2b = game.get("home_b2b", 0)
    away_b2b = game.get("away_b2b", 0)
    home_rest = game.get("home_rest")
    away_rest = game.get("away_rest")
    
    parts = []
    
    if market == "total":
        # Total Over/Under explanation
        side = "Over" if selection == "over" else "Under"
        if exp_total is not None and line is not None:
            diff = exp_total - line
            parts.append(f"Proy {exp_total:.1f} vs línea {line:.1f} (Δ {diff:+.1f})")
        if exp_total is not None:
            parts.append(f"Pace {((home_pace or 0)+(away_pace or 0))/2:.1f}")
        if prob is not None:
            parts.append(f"P={prob:.0%}")
        if ev_pct is not None and ev_pct > 0:
            parts.append(f"EV+{ev_pct:.1f}%")
        
        # Factores contextuales
        factors = []
        if home_b2b: factors.append(f"{home} B2B")
        if away_b2b: factors.append(f"{away} B2B")
        if home_rest is not None and home_rest <= 1: factors.append(f"{home} 1d rest")
        if away_rest is not None and away_rest <= 1: factors.append(f"{away} 1d rest")
        if learning_adjustments and learning_adjustments.get("total_bias", 0) != 0:
            bias = learning_adjustments["total_bias"]
            factors.append(f"ajuste total {bias:+.0%}")
        if factors:
            parts.append("; ".join(factors))
        
        return f"{side} {line:.1f}: " + " | ".join(parts)
    
    elif market in ("ml", "spread"):
        # Moneyline or Spread explanation
        team = home if selection == "home" else away
        opp = away if selection == "home" else home
        
        if market == "ml":
            if prob is not None:
                parts.append(f"P(ML)={prob:.0%}")
            if ev_pct is not None and ev_pct > 0:
                parts.append(f"EV+{ev_pct:.1f}%")
        else:  # spread
            if line is not None and exp_margin is not None:
                diff = (exp_margin + line) if selection == "home" else (-exp_margin - line)
                parts.append(f"Margen proy {exp_margin:+.1f} vs línea {line:+.1f} (Δ {diff:+.1f})")
            if model_delta is not None:
                parts.append(f"Edge modelo {model_delta:+.1f}")
            if prob is not None:
                parts.append(f"P(cover)={prob:.0%}")
            if ev_pct is not None and ev_pct > 0:
                parts.append(f"EV+{ev_pct:.1f}%")
        
        # Factores de eficiencia
        if market == "ml" or market == "spread":
            team_ortg = home_ortg if selection == "home" else away_ortg
            team_drtg = home_drtg if selection == "home" else away_drtg
            opp_ortg = away_ortg if selection == "home" else home_ortg
            opp_drtg = away_drtg if selection == "home" else home_drtg
            
            if team_ortg and opp_drtg:
                net_rtg = team_ortg - opp_drtg
                parts.append(f"NetRtg {net_rtg:+.1f}")
        
        # Factores contextuales
        factors = []
        if (selection == "home" and home_b2b) or (selection == "away" and away_b2b):
            factors.append(f"{team} B2B")
        rest_val = home_rest if selection == "home" else away_rest
        if rest_val is not None and rest_val <= 1:
            factors.append(f"{team} 1d rest")
        if learning_adjustments and learning_adjustments.get("margin_bias", 0) != 0:
            bias = learning_adjustments["margin_bias"]
            factors.append(f"ajuste margen {bias:+.0%}")
        if factors:
            parts.append("; ".join(factors))
        
        label = "ML" if market == "ml" else f"Spread {line:+.1f}" if line else "Spread"
        return f"{team} {label}: " + " | ".join(parts)
    
    # Fallback
    return pick.get("label", "")