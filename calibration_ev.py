#!/usr/bin/env python3
"""
Módulo de devigging, EV y auditoría de calibración.
Modo observacional — NO activa Platt scaling por defecto.
100% mercados de equipos NBA (spread, total, moneyline).
"""
from typing import Dict, Optional, Tuple
import math


def devig_multiplicative(odds_home: float, odds_away: float) -> Tuple[float, float]:
    """Devig multiplicativo para spread/total (2-way).
    Args: odds en formato decimal (ej: 1.91)
    Returns: (prob_home_sin_vig, prob_away_sin_vig)
    """
    if odds_home <= 1.0 or odds_away <= 1.0:
        return 0.5, 0.5
    imp_home = 1.0 / odds_home
    imp_away = 1.0 / odds_away
    total_imp = imp_home + imp_away
    return imp_home / total_imp, imp_away / total_imp


def devig_power(odds_home: float, odds_away: float, tolerance: float = 1e-6) -> Tuple[float, float]:
    """Devig power por bisección para moneyline (2-way).
    Encuentra p tal que odds_home = 1/(p^k) y odds_away = 1/((1-p)^k)
    donde k se ajusta para que la suma de probabilidades = 1.
    """
    if odds_home <= 1.0 or odds_away <= 1.0:
        return 0.5, 0.5
    
    imp_home = 1.0 / odds_home
    imp_away = 1.0 / odds_away
    
    # Bisección para encontrar k
    lo, hi = 0.5, 3.0
    for _ in range(50):
        mid = (lo + hi) / 2
        p_home = imp_home ** (1.0 / mid)
        p_away = imp_away ** (1.0 / mid)
        total = p_home + p_away
        if abs(total - 1.0) < tolerance:
            break
        if total > 1.0:
            lo = mid
        else:
            hi = mid
    
    p_home = imp_home ** (1.0 / mid)
    p_away = imp_away ** (1.0 / mid)
    total = p_home + p_away
    return p_home / total, p_away / total


def calc_ev(prob: float, odds: float, push_prob: float = 0.0) -> float:
    """EV real contemplando push.
    Args: prob (0-1), odds decimal (ej: 1.91), push_prob (0-1)
    Returns: EV como fracción (ej: 0.05 = +5%)
    """
    if odds <= 1.0 or prob is None:
        return 0.0
    if prob < 0 or prob > 1:
        return 0.0
    # EV = (prob * (odds - 1)) - (1 - prob - push_prob)
    return (prob * (odds - 1.0)) - (1.0 - prob - push_prob)


def brier_score(prob: float, outcome: int) -> float:
    """Brier Score: (prob - outcome)^2. Menor es mejor."""
    return (float(prob) - float(outcome)) ** 2


def murphy_decomposition(prob: float, outcome: int) -> Dict[str, float]:
    """Descomposición de Murphy: reliability, resolution, uncertainty.
    Para una sola observación, resolution=0, uncertainty=p*(1-p).
    """
    p = float(prob)
    o = float(outcome)
    uncertainty = p * (1.0 - p)
    # Para una observación, reliability = (p - o)^2, resolution = 0
    reliability = (p - o) ** 2
    resolution = 0.0
    return {
        "brier": reliability + resolution + uncertainty,
        "reliability": reliability,
        "resolution": resolution,
        "uncertainty": uncertainty,
    }


def audit_calibration(predictions: list) -> Dict[str, float]:
    """Audita calibración sobre lista de predicciones liquidadas.
    Args: [{'prob': float, 'outcome': int, 'market': str}]
    Returns: métricas agregadas (modo observacional, no modifica BD).
    """
    if not predictions:
        return {"n": 0, "brier": 0.0, "accuracy": 0.0, "mean_prob": 0.0}
    
    n = len(predictions)
    brier_total = 0.0
    hits = 0
    prob_sum = 0.0
    
    for pred in predictions:
        p = pred["prob"]
        o = pred["outcome"]
        brier_total += brier_score(p, o)
        prob_sum += p
        if o == 1:
            hits += 1
    
    return {
        "n": n,
        "brier": round(brier_total / n, 4),
        "accuracy": round(hits / n, 3),
        "mean_prob": round(prob_sum / n, 3),
    }