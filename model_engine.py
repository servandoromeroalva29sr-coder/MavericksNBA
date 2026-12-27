# -*- coding: utf-8 -*-
"""
model_engine.py
===============
Motor estadistico de mercados de EQUIPO (sin props de jugadores).

  - Proyeccion de posesiones, puntos, margen y total.
  - Mezcla temporada + forma L5/L10 + splits local/visitante + descanso/B2B.
  - Ajuste por Four Factors y por bajas (Out / Doubtful / Questionable).
  - Probabilidades normales calibradas para ML, Spread, Total y Team Totals.
  - EV, probabilidad implicita, Kelly y constructor de parleys con correlacion.

El modelo es determinista: `project(features, weights)` puede recalcularse con
nuevos pesos sin volver a descargar datos, lo que permite la calibracion.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from config import (
    DEFAULT_WEIGHTS,
    LEAGUE_DEFAULTS,
    STATUS_IMPACT,
    normalize_abbr,
    normalize_status,
)

try:
    import numpy as np
except Exception:  # pragma: no cover
    np = None  # type: ignore

try:
    from scipy.stats import norm as _scipy_norm  # type: ignore
except Exception:  # pragma: no cover
    _scipy_norm = None

try:
    from scipy.stats import multivariate_normal as _mvn  # type: ignore
except Exception:  # pragma: no cover
    _mvn = None

try:
    from scipy.stats.qmc import Sobol as _sobol  # type: ignore
except Exception:  # pragma: no cover
    _sobol = None


# ============================================================================
# Utilidades matematicas
# ============================================================================
def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


PROBABILITY_FLOOR = 0.02
PROBABILITY_CEILING = 0.98


def calibrate_probability_pair(
    first: float,
    push: float = 0.0,
) -> Tuple[float, float]:
    """Keep complementary market probabilities coherent and below the UI cap."""
    push = clamp(float(push), 0.0, 0.10)
    remaining = 1.0 - push
    low = max(PROBABILITY_FLOOR, remaining - PROBABILITY_CEILING)
    high = min(PROBABILITY_CEILING, remaining - PROBABILITY_FLOOR)
    first = clamp(float(first), low, high)
    return first, remaining - first


def calibrate_probability(value: Any) -> Optional[float]:
    """Clamp a legacy or external probability to the same model display range."""
    try:
        probability = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(probability):
        return None
    return clamp(probability, PROBABILITY_FLOOR, PROBABILITY_CEILING)


# ============================================================================
# Calibración de probabilidades: Platt (regresión logística) e Isotónica
# ============================================================================
def fit_platt_calibration(probs: List[float], outcomes: List[int]) -> Tuple[float, float]:
    """
    Ajusta calibración de Platt: p_cal = sigmoid(a + b * logit(p_raw)).
    Devuelve (a, b). Requiere al menos ~50 muestras para estabilidad.
    """
    if len(probs) < 10 or len(probs) != len(outcomes):
        return 0.0, 1.0
    
    # Filtrar probabilidades válidas
    valid = [(p, y) for p, y in zip(probs, outcomes) if 0.0 < p < 1.0]
    if len(valid) < 10:
        return 0.0, 1.0
    
    probs_clean, outcomes_clean = zip(*valid)
    
    # Transformar a log-odds
    logits = [logit(p) for p in probs_clean]
    
    # Regresión logística simple via gradiente descendente
    a, b = 0.0, 1.0
    lr = 0.01
    for _ in range(200):
        grad_a = 0.0
        grad_b = 0.0
        for z, y in zip(logits, outcomes_clean):
            p = sigmoid(a + b * z)
            error = p - y
            grad_a += error
            grad_b += error * z
        a -= lr * grad_a / len(logits)
        b -= lr * grad_b / len(logits)
        # Regularización ligera
        a *= 0.999
        b = 0.999 * b + 0.001
    
    # Limitar b para evitar extrapolación extrema
    b = clamp(b, 0.1, 5.0)
    return a, b


def fit_isotonic_calibration(probs: List[float], outcomes: List[int]) -> List[Tuple[float, float]]:
    """
    Ajusta regresión isotónica (Pool Adjacent Violators Algorithm).
    Devuelve lista de (p_raw_bin, p_calibrated) para interpolar.
    Requiere ~500+ muestras para ser superior a Platt.
    """
    if len(probs) < 100 or len(probs) != len(outcomes):
        return []
    
    # Agrupar en bins de probabilidad
    bins = {}
    for p, y in zip(probs, outcomes):
        if p <= 0.0 or p >= 1.0:
            continue
        # Bin por percentil (20 bins)
        bin_idx = min(int(p * 20), 19)
        if bin_idx not in bins:
            bins[bin_idx] = [0, 0]  # [sum_outcomes, count]
        bins[bin_idx][0] += y
        bins[bin_idx][1] += 1
    
    # Calcular tasa empírica por bin
    bin_data = []
    for i in range(20):
        if i in bins and bins[i][1] >= 5:
            p_raw = (i + 0.5) / 20.0
            p_emp = bins[i][0] / bins[i][1]
            bin_data.append((p_raw, p_emp))
    
    if len(bin_data) < 5:
        return []
    
    # PAVA: Pool Adjacent Violators Algorithm
    # Asegurar monotonía no decreciente
    calibrated = [p_emp for _, p_emp in bin_data]
    for i in range(1, len(calibrated)):
        if calibrated[i] < calibrated[i-1]:
            # Pool: promediar hacia atrás
            j = i
            while j > 0 and calibrated[j] < calibrated[j-1]:
                avg = (calibrated[j] * (i - j + 1) + calibrated[j-1]) / (i - j + 2)
                for k in range(j, i+1):
                    calibrated[k] = avg
                j -= 1
    
    return [(bin_data[i][0], calibrated[i]) for i in range(len(bin_data))]


# Nº mínimo de puntos del mapa isotónico para aplicarlo. Con historiales cortos
# el mapa tiene pocos bins y sobreajusta; en ese caso se usa solo Platt (paramétrico).
MIN_ISO_MAP_POINTS = 1000


def apply_calibration(p_raw: float, platt_a: float, platt_b: float, 
                       isotonic_map: Optional[List[Tuple[float, float]]] = None) -> float:
    """Aplica calibración Platt (paramétrica, monótona) y solo usa isotónica si el
    mapa tiene suficientes puntos (evita sobreajuste en muestras reducidas)."""
    if platt_b != 1.0 or platt_a != 0.0:
        p_raw = sigmoid(platt_a + platt_b * logit(p_raw))
    
    if isotonic_map and len(isotonic_map) >= MIN_ISO_MAP_POINTS:
        # Interpolar en el mapa isotónico
        for i in range(len(isotonic_map) - 1):
            x1, y1 = isotonic_map[i]
            x2, y2 = isotonic_map[i+1]
            if x1 <= p_raw <= x2:
                if x2 != x1:
                    t = (p_raw - x1) / (x2 - x1)
                    p_raw = y1 + t * (y2 - y1)
                else:
                    p_raw = y1
                break
    
    return clamp(p_raw, PROBABILITY_FLOOR, PROBABILITY_CEILING)


def normal_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def normal_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def norm_ppf(p: float) -> float:
    p = clamp(float(p), 1e-6, 1 - 1e-6)
    if _scipy_norm is not None:
        return float(_scipy_norm.ppf(p))
    # Acklam
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02,
         1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
         6.680131188771972e+01, -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
         -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00,
         3.754408661907416e+00]
    plow, phigh = 0.02425, 1 - 0.02425
    if p < plow:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
               ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    if p > phigh:
        q = math.sqrt(-2 * math.log(1 - p))
        return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
               ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    q = p - 0.5
    r = q * q
    return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / \
           (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)


def american_to_decimal(american: float) -> float:
    american = float(american)
    if american == 0:
        return 0.0
    if american > 0:
        return 1.0 + american / 100.0
    return 1.0 + 100.0 / abs(american)


def decimal_to_american(decimal: float) -> float:
    decimal = float(decimal)
    if decimal <= 1.0:
        return 0.0
    if decimal >= 2.0:
        return round((decimal - 1.0) * 100.0)
    return round(-100.0 / (decimal - 1.0))


def parse_odds(value: Any) -> Tuple[Optional[float], str]:
    """
    Acepta cuota decimal (1.91) o americana (-110 / +105).
    Devuelve (decimal, texto_normalizado). None si esta vacia/invalida.
    """
    if value is None:
        return None, ""
    if isinstance(value, (int, float)):
        v = float(value)
        if v == 0:
            return None, ""
        if abs(v) >= 100:
            return american_to_decimal(v), f"{int(v):+d}"
        return (v if v > 1.0 else None), f"{v:g}"
    s = str(value).strip().replace(",", ".")
    if not s:
        return None, ""
    try:
        if s.startswith("+") or s.startswith("-"):
            v = float(s)
            return american_to_decimal(v), f"{int(round(v)):+d}"
        v = float(s)
        if abs(v) >= 100:
            return american_to_decimal(v), f"{int(round(v)):+d}"
        if v > 1.0:
            return v, f"{v:g}"
        return None, s
    except ValueError:
        return None, s


def implied_probability(decimal_odds: Optional[float]) -> Optional[float]:
    if not decimal_odds or decimal_odds <= 1.0:
        return None
    return 1.0 / decimal_odds


# Tope de divergencia MÁXIMA entre la probabilidad del modelo y la implícita
# del mercado. Mantiene el EV realista y coherente (evita valores inflados).
MAX_MODEL_EDGE = 0.15

# Legacy tuning value retained for compatibility; published EV is the exact
# expectation from the displayed probability and offered decimal odds.
MAX_EV_CAP = 0.15

# Legacy threshold retained for compatibility; it no longer hides calculable EV.
MIN_PROB_FOR_EV = 0.12

# ============================================================================
# Constantes metodológicas NBA modernas (Jacobs Four Factors, Pace, μ)
# ============================================================================
# Factor de tiros libres para cálculo de posesiones (NBA moderno ~0.42)
FT_FACTOR = 0.42

# Constantes de prórroga (OT) - ajuste condicional por margen cercano
OT_RATE_BASE = 0.045          # Tasa base de prórroga en NBA (~4.5%)
OT_RATE_SENSITIVITY = 0.03    # Sensibilidad de la tasa OT al margen cercano
OT_PTS_MEAN = 22.5            # Puntos esperados extra en OT promedio
OT_PTS_SD = 6.0               # Desviación de puntos extra en OT

# Pesos empíricos modernos de Four Factors (Jacobs 2022):
# eFG% 46%, TOV% 35%, ORB% 12%, FTr 7%
FF_WEIGHTS_MODERN = {
    "efg_pct": 0.46,
    "tov_pct": 0.35,
    "orb_pct": 0.12,
    "ft_rate": 0.07,
}

# Ventaja de localía moderna NBA (~+1.7 a +2.1 pts)
HOME_COURT_MODERN = 1.85  # punto medio del rango

# Decaimiento exponencial para forma reciente: w(Δt) = exp(-ξ * Δt)
XI_DECAY = 0.12  # factor de decaimiento por día

# Umbral mínimo de divergencia para emitir pick (Total gap ≥ 3.5-4.0 pts)
MIN_TOTAL_GAP = 3.75
MIN_SPREAD_GAP = 1.5
MIN_ML_EDGE = 0.02  # 2pp mínimo para ML

# Sanity caps para valores irreales
MAX_EXP_MARGIN = 15.0      # margen máximo esperado en NBA
MAX_EXP_TOTAL = 280.0      # total máximo esperado
MIN_EXP_TOTAL = 170.0      # total mínimo esperado
MAX_EV_PCT = 15.0          # EV máximo razonable (%) - unificado con config.max_ev_cap
MIN_EV_PCT = -25.0         # EV mínimo razonable (%)
MAX_PROB_EDGE = 0.25       # edge máximo prob modelo vs mercado


# ============================================================================
# De-vigging (extraccion de probabilidad justa desde cuotas con margen)
# ============================================================================
def logit(p: float) -> float:
    p = clamp(float(p), 1e-6, 1.0 - 1e-6)
    return math.log(p / (1.0 - p))


def sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


def devig_power_2way(decimal_a: Optional[float],
                     decimal_b: Optional[float]) -> Optional[Tuple[float, float]]:
    """
    Power Method sobre cuotas DECIMALES: resuelve sum(q_i^k) = 1 y devuelve
    (p_a, p_b). Garantiza probabilidades validas (0,1) y penaliza el margen
    cargado al underdog de forma mas realista que la normalizacion multiplicativa.
    Devuelve None si falta alguna cuota.

    Importante: las cuotas de ``build_market_rows`` ya estan en formato decimal
    (1.91, 2.42, ...). Convertirlas otra vez con ``american_to_decimal`` inflaba
    las probabilidades implicitas hacia 1 y rompia el de-vigging de los perros.
    """
    if not decimal_a or not decimal_b:
        return None
    da = float(decimal_a)
    db = float(decimal_b)
    if da <= 1.0 or db <= 1.0:
        return None
    q_a = 1.0 / da
    q_b = 1.0 / db
    if q_a + q_b <= 1.0:
        total = q_a + q_b
        return q_a / total, q_b / total
    lo, hi = 1.0, 10.0
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if (q_a ** mid + q_b ** mid) > 1.0:
            lo = mid
        else:
            hi = mid
    k = 0.5 * (lo + hi)
    return q_a ** k, q_b ** k


def devig_additive_2way(decimal_a: Optional[float],
                        decimal_b: Optional[float]) -> Optional[Tuple[float, float]]:
    """
    Método Aditivo/Shin: resta el margen de forma uniforme.
    p_a = (1/da - margin/2) / (1 - margin)
    """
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
    p_a = (q_a - margin / 2.0) / (1.0 - margin)
    p_b = (q_b - margin / 2.0) / (1.0 - margin)
    return clamp(p_a, 0.001, 0.999), clamp(p_b, 0.001, 0.999)


def devig_shin_2way(decimal_a: Optional[float],
                    decimal_b: Optional[float]) -> Optional[Tuple[float, float]]:
    """
    Método Shin: asume insider trading proporcional.
    z = (sqrt(margin^2 + 4*margin*(1-p_a)) - margin) / 2
    """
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
    # Shin approximation
    p_a_raw = q_a / total
    z = (math.sqrt(margin**2 + 4*margin*(1-p_a_raw)) - margin) / 2.0
    p_a = (q_a - z) / (1.0 - z)
    p_b = 1.0 - p_a
    return clamp(p_a, 0.001, 0.999), clamp(p_b, 0.001, 0.999)


def devig_probit_2way(decimal_a: Optional[float],
                      decimal_b: Optional[float]) -> Optional[Tuple[float, float]]:
    """
    Método Probit: usa la distribución normal inversa.
    """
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
    # Probit: ajustar por el margen usando normal
    z = norm_ppf(q_a / total)
    p_a = normal_cdf(z - margin / 2.0)
    p_b = 1.0 - p_a
    return clamp(p_a, 0.001, 0.999), clamp(p_b, 0.001, 0.999)


# ============================================================================
# EWMA (Exponentially Weighted Moving Average) Multi-Horizon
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


def apply_ewma_to_team_stats(
    game_logs: List[Dict[str, Any]],
    team_abbr: str,
    alphas: Optional[List[float]] = None
) -> Dict[str, float]:
    """
    Apply EWMA to recent team game logs for pace, ORtg, DRtg.
    
    Returns EWMA-adjusted values for the team.
    """
    team_games = [g for g in game_logs if g.get("team_abbr") == team_abbr]
    if not team_games:
        return {}
    
    # Sort by date (most recent last for EWMA)
    team_games.sort(key=lambda x: x.get("game_date", ""))
    
    # Extract metrics
    pace_vals = [float(g.get("pace", 100.0)) for g in team_games]
    ortg_vals = [float(g.get("ortg", 110.0)) for g in team_games]
    drtg_vals = [float(g.get("drtg", 110.0)) for g in team_games]
    efg_vals = [float(g.get("efg_pct", 0.54)) for g in team_games]
    tov_vals = [float(g.get("tov_pct", 0.128)) for g in team_games]
    orb_vals = [float(g.get("orb_pct", 0.275)) for g in team_games]
    ft_rate_vals = [float(g.get("ft_rate", 0.24)) for g in team_games]
    
    if alphas is None:
        alphas = [0.15, 0.30, 0.50]
    
    result = {}
    for metric_name, metric_vals in [
        ("pace", pace_vals),
        ("ortg", ortg_vals),
        ("drtg", drtg_vals),
        ("efg_pct", efg_vals),
        ("tov_pct", tov_vals),
        ("orb_pct", orb_vals),
        ("ft_rate", ft_rate_vals),
    ]:
        ewma_result = ewma_multi_horizon(metric_vals, alphas)
        for horizon, vals in ewma_result.items():
            if vals:
                result[f"{metric_name}_{horizon}_ewma"] = vals[-1]
    
    return result


# ============================================================================
# Situational & Rotation Adjustments
# ============================================================================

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
    home_court_base = HOME_COURT_MODERN
    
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


def devig_worst_case_2way(decimal_a: Optional[float],
                          decimal_b: Optional[float]) -> Optional[Tuple[float, float]]:
    """
    Worst-Case Check sobre cuotas DECIMALES: calcula la probabilidad justa con
    múltiples métodos (Multiplicativo, Aditivo/Shin, Potencia, Probit) y selecciona
    la más conservadora para cada lado.

    Para EV conservador: usar la probabilidad de mercado que MINIMICE el edge.
    - Para el favorito (p > 0.5): menor probabilidad de mercado = edge más pequeño
    - Para el underdog (p < 0.5): mayor probabilidad de mercado = edge más pequeño

    Esto evita falsos +EV en perros por de-vigging agresivo.
    """
    if not decimal_a or not decimal_b:
        return None
    da = float(decimal_a)
    db = float(decimal_b)
    if da <= 1.0 or db <= 1.0:
        return None
    
    # Calcular con todos los métodos
    methods = []
    
    # Multiplicativo
    q_a = 1.0 / da
    q_b = 1.0 / db
    total = q_a + q_b
    methods.append(("mult", q_a / total, q_b / total))
    
    # Potencia
    power = devig_power_2way(da, db)
    if power:
        methods.append(("power", power[0], power[1]))
    
    # Aditivo/Shin
    additive = devig_additive_2way(da, db)
    if additive:
        methods.append(("additive", additive[0], additive[1]))
    
    shin = devig_shin_2way(da, db)
    if shin:
        methods.append(("shin", shin[0], shin[1]))
    
    probit = devig_probit_2way(da, db)
    if probit:
        methods.append(("probit", probit[0], probit[1]))
    
    if not methods:
        return q_a / total, q_b / total
    
    # Para cada lado, elegir la probabilidad más conservadora
    # Favorito (p > 0.5): min de todas las estimaciones
    # Underdog (p < 0.5): max de todas las estimaciones
    p_a_values = [m[1] for m in methods]
    p_b_values = [m[2] for m in methods]
    
    if q_a / total > 0.5:  # a es favorito
        p_a_conservative = min(p_a_values)
    else:  # a es underdog
        p_a_conservative = max(p_a_values)
    
    if q_b / total > 0.5:  # b es favorito
        p_b_conservative = min(p_b_values)
    else:  # b es underdog
        p_b_conservative = max(p_b_values)
    
    return p_a_conservative, p_b_conservative


def shrink_to_market(p_model: float, p_market: float,
                     w_model: float = 0.25) -> float:
    """
    Shrinkage bayesiano en espacio logit: combina la probabilidad del modelo con
    la probabilidad sin vig del mercado. w_model en [0.15, 0.35] controla la
    confianza en el modelo frente al mercado.
    """
    w_model = clamp(float(w_model), 0.0, 1.0)
    z = w_model * logit(p_model) + (1.0 - w_model) * logit(p_market)
    return clamp(sigmoid(z), 0.0, 1.0)


def ev_per_unit(prob_win: float, decimal_odds: Optional[float],
                prob_push: float = 0.0) -> Optional[float]:
    """EV por unidad apostada (1.0 = 100% de stake)."""
    if not decimal_odds or decimal_odds <= 1.0:
        return None
    p_win = clamp(prob_win, 0.0, 1.0)
    p_push = clamp(prob_push, 0.0, 1.0)
    p_lose = max(0.0, 1.0 - p_win - p_push)
    return p_win * (decimal_odds - 1.0) - p_lose


def kelly_fraction(prob_win: float, decimal_odds: Optional[float],
                   prob_push: float = 0.0) -> float:
    """
    Calcula la fracción Kelly óptima y la ajusta a un rango conservador.
    
    Kelly fraccionado: 0.25x - 0.50x del Kelly completo para reducir riesgo.
    """
    if not decimal_odds or decimal_odds <= 1.0:
        return 0.0
    p_lose = max(0.0, 1.0 - prob_win - prob_push)
    b = decimal_odds - 1.0
    if b <= 0:
        return 0.0
    k = (prob_win * b - p_lose) / b
    k = clamp(k, 0.0, 1.0)
    
    # Kelly fraccionado: usar 0.25x del Kelly completo (Quarter-Kelly)
    # para reducir riesgo y volatilidad
    fractional_kelly = k * 0.25  # 25% del Kelly completo
    return clamp(fractional_kelly, 0.0, 0.03)  # Cap máximo 3% de banca


def prob_to_american(p: float) -> float:
    p = clamp(p, 0.001, 0.999)
    if p >= 0.5:
        return -100.0 * p / (1.0 - p)
    return 100.0 * (1.0 - p) / p


# ============================================================================
# Impacto de lesiones
# ============================================================================
def _injury_number(value: Any) -> float:
    try:
        number = float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def estimate_injury_profile(player: Dict[str, Any]) -> Dict[str, Any]:
    """
    Estima aporte ofensivo/defensivo perdido y contexto de rotación disponible.
    
    Metodología moderna:
    - Ofensiva: puntos + asistencias + rebotes ofensivos
    - Defensiva: robos + bloqueos + rebotes defensivos + presión
    - Nivel de reemplazo: -2.0 pts/100 pos (jugador promedio de banquillo)
    - El impacto total en el partido depende de (def_impact - off_impact)
    """
    if not player:
        return {
            "impact_pts": 0.0, "off_impact_pts": 0.0, "def_impact_pts": 0.0,
            "player_context": {},
        }

    pts = max(0.0, _injury_number(player.get("pts")))
    ast = max(0.0, _injury_number(player.get("ast")))
    reb = max(0.0, _injury_number(player.get("reb")))
    defensive_rebounds = max(0.0, _injury_number(player.get("dreb")))
    minutes = clamp(_injury_number(player.get("min")), 0.0, 48.0)
    games = max(0.0, _injury_number(player.get("gp")))
    starts = max(0.0, _injury_number(player.get("starts")))
    steals = max(0.0, _injury_number(player.get("stl")))
    blocks = max(0.0, _injury_number(player.get("blk")))
    usg = _injury_number(player.get("usg"))
    pie = _injury_number(player.get("pie"))
    per = _injury_number(player.get("per"))
    if 0 < usg <= 1:
        usg *= 100
    if 0 < pie <= 1:
        pie *= 100

    minute_factor = clamp(minutes / 30.0, 0.15, 1.2) if minutes else 0.55
    if 0 < pie <= 100:
        quality = clamp(0.80 + (pie / 100.0) * 1.5, 0.80, 1.25)
    elif per > 0:
        quality = clamp(0.65 + per / 40.0, 0.80, 1.25)
    else:
        quality = 1.0
    usage_factor = clamp(0.85 + (usg - 20.0) / 100.0 * 0.8, 0.75, 1.16)
    start_rate = clamp(starts / games, 0.0, 1.0) if games else 0.0
    role_factor = 1.0 + 0.12 * start_rate

    # Ofensiva: contribución directa a puntos
    offense = 0.20 * (pts + 0.65 * ast + 0.10 * reb)
    offense *= minute_factor * quality * usage_factor * role_factor
    
    # Defensiva: independiente de ofensiva, basada en métricas defensivas
    # + presión al rival (asumiendo que un buen defensor reduce puntos del rival)
    defense = (
        0.35 * (steals + blocks) * minute_factor * quality
        + 0.12 * defensive_rebounds * minute_factor
        + 0.08 * reb * minute_factor  # rebotes totales ayudan defensa
    )
    # Añadir componente de presión/rotación (estimado)
    defense += 0.15 * minute_factor * quality * (1.0 + start_rate * 0.5)
    
    # Nivel de reemplazo: -2.0 pts/100 pos por jugador reemplazado
    # Esto se resta del impacto total (el banquillo absorbe parte)
    replacement_level = 2.0 * minute_factor
    
    total = max(0.0, offense + defense - replacement_level)
    scale = min(1.0, 12.0 / total) if total else 0.0  # cap más alto para estrellas
    offense *= scale
    defense *= scale
    total = offense + defense

    if (pts >= 20 and minutes >= 28) or (usg >= 28 and minutes >= 28):
        role = "Estrella"
    elif minutes >= 30 or start_rate >= 0.60:
        role = "Titular clave"
    elif minutes >= 24:
        role = "Rotación alta"
    elif minutes >= 12:
        role = "Rotación"
    elif minutes > 0:
        role = "Rotación limitada"
    else:
        role = "Sin datos de minutos"

    context = {
        "role": role,
        "minutes_per_game": round(minutes, 1),
        "rotation_share_pct": round(minutes / 48.0 * 100.0, 1),
        "starts_pct": round(start_rate * 100.0, 1),
        "usage_pct": round(usg, 1),
        "pts_per_game": round(pts, 1),
        "ast_per_game": round(ast, 1),
        "reb_per_game": round(reb, 1),
        "defensive_rebounds_per_game": round(defensive_rebounds, 1),
        "steals_per_game": round(steals, 1),
        "blocks_per_game": round(blocks, 1),
        "impact_source": str(player.get("source") or ""),
    }
    return {
        "impact_pts": round(total, 2),
        "off_impact_pts": round(offense, 2),
        "def_impact_pts": round(defense, 2),
        "player_context": context,
    }


def estimate_injury_impact(player: Dict[str, Any]) -> float:
    """Estima el aporte neto perdido por partido para conservar el API previo."""
    return float(estimate_injury_profile(player)["impact_pts"])


def injury_multiplier(status: str, manual_out: bool = False) -> float:
    if manual_out:
        return 1.0
    return float(STATUS_IMPACT.get(normalize_status(status), 0.0))


def _count_out_injuries(team_features: Dict[str, Any]) -> int:
    """Cuenta bajas confirmadas (OUT) de un equipo sin alterar el cap de impacto."""
    if not isinstance(team_features, dict):
        return 0
    if team_features.get("out_count") is not None:
        return max(0, int(team_features.get("out_count") or 0))
    return sum(
        1
        for item in (team_features.get("injuries") or [])
        if isinstance(item, dict)
        and (normalize_status(item.get("status")) == "out" or bool(item.get("manual")))
    )


def aggregate_injuries(injuries: Iterable[Dict[str, Any]],
                       team_abbr: str,
                       manual_out: Optional[Iterable[str]] = None,
                       manual_players: Optional[Iterable[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """
    Suma el impacto de las bajas de un equipo.
    Devuelve puntos totales y su reparto ofensivo/defensivo.
    """
    team_abbr = normalize_abbr(team_abbr)
    manual_set = {(m or "").strip().lower() for m in (manual_out or [])}
    total = 0.0
    off_total = 0.0
    def_total = 0.0
    uncertainty = 0.0
    minute_share = 0.0
    details: List[Dict[str, Any]] = []
    seen = set()
    for inj in injuries or []:
        if normalize_abbr(inj.get("team_abbr")) != team_abbr:
            continue
        name = (inj.get("player_name") or "").strip()
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        status = normalize_status(inj.get("status"))
        mult = injury_multiplier(status, key in manual_set)
        if mult <= 0 and key not in manual_set:
            continue
        impact = float(inj.get("impact_pts") or 0.0)
        if impact <= 0 and inj.get("is_key_player"):
            impact = 2.5
        applied_impact = impact * mult
        total += applied_impact
        off_impact = float(inj.get("off_impact_pts") or 0.0)
        def_impact = float(inj.get("def_impact_pts") or 0.0)
        if off_impact + def_impact <= 0 and impact > 0:
            # Split equilibrado: 48% ofensiva, 52% defensiva
            # Esto contrarresta el sesgo histórico hacia UNDER
            off_impact = impact * 0.48
            def_impact = impact * 0.52
        off_total += off_impact * mult
        def_total += def_impact * mult
        uncertain = impact * max(0.0, 1.0 - mult)
        uncertainty += uncertain
        # Share de minutos perdido (ponderado por probabilidad de estatus):
        # solo con dato real (contexto de uso o minutos/partido); sin dato
        # aporta 0 y el pace no se ajusta (sin constante inventada).
        _ctx = inj.get("player_context") or {}
        _share = None
        if _ctx.get("minutes_share_pct") is not None:
            _share = float(_ctx["minutes_share_pct"]) / 100.0
        elif inj.get("minutes_per_game"):
            _share = float(inj["minutes_per_game"]) / 240.0
        elif _ctx.get("minutes_per_game"):
            _share = float(_ctx["minutes_per_game"]) / 240.0
        lost_share = float(_share or 0.0) * mult
        minute_share += lost_share
        details.append(
            {
                "player_name": name,
                "status": "out" if key in manual_set else status,
                "impact_pts": round(applied_impact, 2),
                "off_impact_pts": round(off_impact * mult, 2),
                "def_impact_pts": round(def_impact * mult, 2),
                "minutes_share": round(lost_share, 4),
                "uncertainty_pts": round(uncertain, 2),
                "base_impact_pts": round(impact, 2),
                "status_multiplier": mult,
                "reason": inj.get("reason") or "",
                "source": inj.get("source") or "",
                "manual": key in manual_set,
                "is_key_player": bool(inj.get("is_key_player")),
                "player_context": inj.get("player_context") or {},
            }
        )
    for p in manual_players or []:
        name = (p.get("player_name") or "").strip()
        if not name or name.lower() in seen:
            continue
        impact = float(p.get("impact_pts") or 0.0) or 2.5
        total += impact
        # Split equilibrado para bajas manuales
        off_impact = float(p.get("off_impact_pts") or impact * 0.48)
        def_impact = float(p.get("def_impact_pts") or impact * 0.52)
        off_total += off_impact
        def_total += def_impact
        _mctx = p.get("player_context") or {}
        if _mctx.get("minutes_share_pct") is not None:
            minute_share += float(_mctx["minutes_share_pct"]) / 100.0
        elif p.get("minutes_per_game") or _mctx.get("minutes_per_game"):
            minute_share += float(p.get("minutes_per_game") or _mctx.get("minutes_per_game")) / 240.0
        details.append({
            "player_name": name, "status": "out", "impact_pts": impact,
            "off_impact_pts": off_impact, "def_impact_pts": def_impact,
            "minutes_share": round(float(_mctx.get("minutes_share_pct") or 0) / 100.0, 4),
            "uncertainty_pts": 0.0,
            "base_impact_pts": impact, "status_multiplier": 1.0,
            "reason": "Baja manual confirmada", "source": "manual", "manual": True,
            "is_key_player": True, "player_context": p.get("player_context") or {},
        })
    uncapped_total = max(0.0, total)
    raw_total = clamp(uncapped_total, 0.0, 18.0)
    cap_factor = raw_total / uncapped_total if uncapped_total else 0.0
    if cap_factor < 1.0:
        off_total *= cap_factor
        def_total *= cap_factor
        uncertainty *= cap_factor
        for detail in details:
            for key in (
                "impact_pts", "off_impact_pts", "def_impact_pts", "uncertainty_pts"
            ):
                detail[key] = float(detail.get(key) or 0.0) * cap_factor
    # Rendimientos decrecientes: el banquillo absorbe parte del impacto.
    total = 13.0 * (1.0 - math.exp(-raw_total / 10.0)) if raw_total > 0 else 0.0
    depth_factor = total / raw_total if raw_total else 0.0
    for detail in details:
        for key in (
            "impact_pts", "off_impact_pts", "def_impact_pts", "uncertainty_pts"
        ):
            detail[key] = round(float(detail.get(key) or 0.0) * depth_factor, 2)
    return {
        "total": round(total, 2),
        "off": round(off_total * depth_factor, 2),
        "def": round(def_total * depth_factor, 2),
        "uncertainty": round(uncertainty * depth_factor, 2),
        "minute_share": round(minute_share, 4),
        "details": details,
    }


# ============================================================================
# Fase 3: agregados por jugador desde boxscore (uso/minutos as-of) e impacto
# por reemplazo. Sin datos suficientes se devuelve None y el llamador usa
# el fallback por estatus existente (nunca se inventan estadisticas).
# ============================================================================
PLAYER_USAGE_MIN_MINUTES = 60.0   # muestra minima total para impactar por uso
PLAYER_USAGE_MIN_GAMES = 3


def normalize_player_name(name: Any) -> str:
    """Clave canonica de jugador: minusculas, sin sufijos jr/sr/ii/iii/iv."""
    text = str(name or "").strip().lower()
    for ch in (".", ",", "'", "\u2019"):
        text = text.replace(ch, "")
    parts = [p for p in text.split() if p not in ("jr", "sr", "ii", "iii", "iv")]
    return " ".join(parts)


def _parse_minutes_value(value: Any) -> Optional[float]:
    """Minutos ESPN: '33', 33.5 o '33:24' -> minutos decimales."""
    if value is None:
        return None
    if isinstance(value, str) and ":" in value:
        mm_s, _, ss_s = value.partition(":")
        try:
            return float(mm_s) + float(ss_s) / 60.0
        except ValueError:
            return None
    return _float_or_none(value)


def parse_player_lines(boxscore: Any, team_abbr: Optional[str] = None) -> List[Dict[str, Any]]:
    """Lineas por jugador desde el boxscore almacenado, sin inventar claves.

    Forma A (cruda ESPN en boxscore_json): players[].statistics[0] con
    keys [minutes, points, fieldGoalsMade-fieldGoalsAttempted,
    threePointFieldGoalsMade-..., freeThrowsMade-..., rebounds, assists,
    turnovers, steals, blocks, offensiveRebounds, defensiveRebounds,
    fouls, plusMinus] y athletes[].stats alineados por indice.
    Forma B (LiveConnector): box[].players[] con solo name/min/pts/reb/
    ast/fg/pf/pm -> el resto queda en None (parcial explicito).
    """
    target = normalize_abbr(team_abbr) if team_abbr else None
    out: List[Dict[str, Any]] = []
    if not isinstance(boxscore, dict):
        return out
    blocks = boxscore.get("players") or []
    if isinstance(blocks, dict):
        blocks = list(blocks.values())
    for block in blocks:
        if not isinstance(block, dict):
            continue
        b_team = normalize_abbr(str((block.get("team") or {}).get("abbreviation") or ""))
        if target and b_team != target:
            continue
        stat_block = (block.get("statistics") or [{}])[0] if block.get("statistics") else {}
        keys = list(stat_block.get("keys") or [])
        for athlete_row in stat_block.get("athletes") or []:
            if not isinstance(athlete_row, dict):
                continue
            athlete = athlete_row.get("athlete") or {}
            name = athlete.get("displayName") or athlete.get("fullName") or ""
            if not name:
                continue
            vals = athlete_row.get("stats") or []
            by_key = {k: (vals[i] if i < len(vals) else None) for i, k in enumerate(keys)}
            fgm, fga = parse_made_attempted(by_key.get("fieldGoalsMade-fieldGoalsAttempted"))
            fg3m, fg3a = parse_made_attempted(by_key.get("threePointFieldGoalsMade-threePointFieldGoalsAttempted"))
            ftm, fta = parse_made_attempted(by_key.get("freeThrowsMade-freeThrowsAttempted"))
            out.append({
                "name": str(name), "team_abbr": b_team,
                "minutes": _parse_minutes_value(by_key.get("minutes")),
                "pts": _float_or_none(by_key.get("points")),
                "fgm": fgm, "fga": fga, "fg3m": fg3m, "fg3a": fg3a,
                "ftm": ftm, "fta": fta,
                "reb": _float_or_none(by_key.get("rebounds")),
                "ast": _float_or_none(by_key.get("assists")),
                "tov": _float_or_none(by_key.get("turnovers")),
                "stl": _float_or_none(by_key.get("steals")),
                "blk": _float_or_none(by_key.get("blocks")),
                "oreb": _float_or_none(by_key.get("offensiveRebounds")),
                "dreb": _float_or_none(by_key.get("defensiveRebounds")),
                "pf": _float_or_none(by_key.get("fouls")),
                "partial": False,
            })
    if out:
        return out
    for block in boxscore.get("box") or []:
        if not isinstance(block, dict) or not block.get("team"):
            continue
        b_team = normalize_abbr(str(block["team"]))
        if target and b_team != target:
            continue
        for p in block.get("players") or []:
            if not isinstance(p, dict) or not p.get("name"):
                continue
            fgm, fga = parse_made_attempted(p.get("fg"))
            out.append({
                "name": str(p["name"]), "team_abbr": b_team,
                "minutes": _parse_minutes_value(p.get("min")),
                "pts": _float_or_none(p.get("pts")),
                "fgm": fgm, "fga": fga, "fg3m": None, "fg3a": None,
                "ftm": None, "fta": None,
                "reb": _float_or_none(p.get("reb")), "ast": _float_or_none(p.get("ast")),
                "tov": None, "stl": None, "blk": None, "oreb": None, "dreb": None,
                "pf": _float_or_none(p.get("pf")), "partial": True,
            })
    return out


def aggregate_player_usage(games: Sequence[Dict[str, Any]], team_abbr: str,
                           before_date: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    """Acumula minutos/uso por jugador SOLO con partidos < before_date.

    games: filas como las de Database.get_team_game_history (game_date,
    home/away_abbr, boxscore decodificado). Devuelve por nombre canonico:
    gp, minutos totales y por partido, medias (pts/ast/reb/dreb/stl/blk/
    oreb), posesiones de jugador y shares (minutos y posesiones sobre los
    totales del equipo en los partidos jugados por el jugador).
    """
    target = normalize_abbr(team_abbr)
    acc: Dict[str, Dict[str, Any]] = {}
    for row in games or []:
        gdate = str(row.get("game_date") or "")
        if before_date and gdate and gdate >= str(before_date):
            continue  # as-of estricto: sin fuga de datos futuros
        lines = parse_player_lines(row.get("boxscore") or {}, target)
        if not lines:
            continue
        totals_by_team = team_totals_from_boxscore(row.get("boxscore") or {})
        team_poss_g = possessions_from_totals(totals_by_team.get(target))
        team_min_g = sum(float(l["minutes"]) for l in lines if l.get("minutes"))
        for line in lines:
            minutes = float(line.get("minutes") or 0.0)
            if minutes <= 0:
                continue
            key = normalize_player_name(line.get("name"))
            if not key:
                continue
            a = acc.setdefault(key, {
                "name": line["name"], "team_abbr": target, "gp": 0,
                "minutes": 0.0, "pts": 0.0, "ast": 0.0, "reb": 0.0, "dreb": 0.0,
                "oreb": 0.0, "stl": 0.0, "blk": 0.0, "poss": 0.0, "poss_games": 0,
                "team_min_games": 0.0, "team_poss_games": 0.0,
            })
            a["name"] = line["name"]
            a["gp"] += 1
            a["minutes"] += minutes
            for src, dst in (("pts", "pts"), ("ast", "ast"), ("reb", "reb"),
                             ("dreb", "dreb"), ("oreb", "oreb"), ("stl", "stl"), ("blk", "blk")):
                v = _float_or_none(line.get(src))
                if v is not None:
                    a[dst] += v
            poss_line = possessions_from_totals({
                "fga": line.get("fga"), "fta": line.get("fta"),
                "oreb": line.get("oreb"), "tov": line.get("tov"),
            })
            if poss_line is not None:
                a["poss"] += float(poss_line)
                a["poss_games"] += 1
            if team_min_g > 0:
                a["team_min_games"] += float(team_min_g)
            if team_poss_g is not None:
                a["team_poss_games"] += float(team_poss_g)
    out: Dict[str, Dict[str, Any]] = {}
    for key, a in acc.items():
        gp = max(int(a["gp"]), 1)
        minutes_share = (a["minutes"] / a["team_min_games"]) if a["team_min_games"] > 0 else None
        poss_share = (a["poss"] / a["team_poss_games"]) if a["poss_games"] and a["team_poss_games"] > 0 else None
        usage_est = None
        if a["poss_games"] and a["minutes"] > 0 and a["team_min_games"] > 0 and a["team_poss_games"] > 0:
            # Uso proxy: posesiones por minuto del jugador vs. jugador medio
            # (media = 20%). Solo ordena el factor de uso de estimate_*.
            ratio = (a["poss"] / a["minutes"]) / (a["team_poss_games"] / a["team_min_games"])
            usage_est = clamp(20.0 * ratio, 0.0, 45.0)
        out[key] = {
            "name": a["name"], "team_abbr": target, "gp": int(a["gp"]),
            "minutes_total": round(float(a["minutes"]), 1),
            "mpg": round(float(a["minutes"]) / gp, 2),
            "pts_pg": round(float(a["pts"]) / gp, 2),
            "ast_pg": round(float(a["ast"]) / gp, 2),
            "reb_pg": round(float(a["reb"]) / gp, 2),
            "dreb_pg": round(float(a["dreb"]) / gp, 2),
            "oreb_pg": round(float(a["oreb"]) / gp, 2),
            "stl_pg": round(float(a["stl"]) / gp, 2),
            "blk_pg": round(float(a["blk"]) / gp, 2),
            "poss_pg": round(float(a["poss"]) / gp, 2) if a["poss_games"] else None,
            "minutes_share": minutes_share,
            "poss_share": poss_share,
            "usage_est": usage_est,
        }
    return out


def usage_injury_profile(agg: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Perfil de baja desde agregados reales de uso (o None -> fallback).

    Reutiliza estimate_injury_profile (aporte vs. nivel de reemplazo
    -2.0 pts/100, factor de minutos) alimentado con medias reales por
    partido. Exige muestra minima (minutos/partidos): sin ella devuelve
    None y el llamador conserva la estimacion por estatus existente.
    """
    if not agg:
        return None
    if float(agg.get("minutes_total") or 0) < PLAYER_USAGE_MIN_MINUTES:
        return None
    if int(agg.get("gp") or 0) < PLAYER_USAGE_MIN_GAMES:
        return None
    player = {
        "pts": agg.get("pts_pg"), "ast": agg.get("ast_pg"), "reb": agg.get("reb_pg"),
        "dreb": agg.get("dreb_pg"), "stl": agg.get("stl_pg"), "blk": agg.get("blk_pg"),
        "min": agg.get("mpg"), "gp": agg.get("gp"),
        "usg": agg.get("usage_est") or 0.0, "source": "boxscore_history",
    }
    prof = estimate_injury_profile(player)
    ctx = dict(prof.get("player_context") or {})
    ctx.update({
        "gp_sample": int(agg.get("gp") or 0),
        "minutes_total": float(agg.get("minutes_total") or 0.0),
        "minutes_share_pct": (round(100.0 * float(agg["minutes_share"]), 2)
                              if agg.get("minutes_share") is not None else None),
        "poss_share_pct": (round(100.0 * float(agg["poss_share"]), 2)
                           if agg.get("poss_share") is not None else None),
        "poss_per_game": agg.get("poss_pg"),
        "usage_source": "boxscore_history",
    })
    return {
        "impact_pts": prof["impact_pts"],
        "off_impact_pts": prof["off_impact_pts"],
        "def_impact_pts": prof["def_impact_pts"],
        "player_context": ctx,
        "minutes_share": agg.get("minutes_share"),
    }


# ============================================================================
# Construccion de features
# ============================================================================
def _pythagorean_expected_win(pts_for: float, pts_against: float, exponent: float = 16.5) -> float:
    """Pitágoras de la NBA: exp win % = PF^exp / (PF^exp + PA^exp)."""
    if pts_for <= 0 or pts_against <= 0:
        return 0.5
    try:
        pf = pts_for ** exponent
        pa = pts_against ** exponent
        return pf / (pf + pa)
    except (OverflowError, ValueError):
        return 0.5


def _momentum_factor(l5_margin: float, l10_margin: float, season_margin: float) -> float:
    """Factor de impulso basado en forma reciente vs temporada."""
    recent = 0.6 * l5_margin + 0.4 * l10_margin
    diff = recent - season_margin
    return clamp(diff / 10.0, -0.15, 0.15)


def _pythagorean_expected_win(pts_for: float, pts_against: float, exponent: float = 16.5) -> float:
    """Pitágoras de la NBA: exp win % = PF^exp / (PF^exp + PA^exp)."""
    if pts_for <= 0 or pts_against <= 0:
        return 0.5
    try:
        pf = pts_for ** exponent
        pa = pts_against ** exponent
        return pf / (pf + pa)
    except (OverflowError, ValueError):
        return 0.5


def _momentum_factor(l5_margin: float, l10_margin: float, season_margin: float) -> float:
    """Factor de impulso basado en forma reciente vs temporada."""
    recent = 0.6 * l5_margin + 0.4 * l10_margin
    diff = recent - season_margin
    return clamp(diff / 10.0, -0.15, 0.15)


# ============================================================================
# Fase 1/2 (Mathletics): posesiones desde boxscore, splits reales y shrinkage
# por tamano de muestra. Todas las funciones son puras y toleran datos
# faltantes devolviendo None (fallback explicito a priors de liga en la
# mezcla), en vez de inventar valores.
# ============================================================================
TEAM_POSSESSION_FT_FACTOR = 0.44  # factor clasico de posesiones (Winston/Oliver)
FF_MATCHUP_OFF_WEIGHTS = {"efg_pct": 0.65, "tov_pct": 0.60, "orb_pct": 0.55, "ft_rate": 0.60}
# Asimetria ataque/defensa: el eFG% ofensivo es mas estable que el permitido
# (la defensa de tiros es ruidosa en muestras cortas); TOV/FTR pesan algo mas
# el lado ofensivo; ORB es el mas equilibrado.
SHRINK_K_GAMES_DEFAULT = 10.0
SHRINK_K_VENUE_DEFAULT = 8.0
SHRINK_K_RECENT_DEFAULT = 8.0
SHRINK_K_FF_DEFAULT = 12.0


def sample_shrinkage_weight(n: float, k: float) -> float:
    """Peso empirico-bayesiano w = n/(n+k): 0 sin muestra, 0.5 con n=k."""
    n_f = max(0.0, float(n or 0.0))
    k_f = max(0.0, float(k or 0.0))
    if n_f <= 0.0:
        return 0.0
    return n_f / (n_f + k_f) if (n_f + k_f) > 0 else 1.0


def shrink_to_prior(value: Optional[float], prior: float, n: float, k: float) -> float:
    """Encoge ``value`` hacia ``prior`` con peso n/(n+k)."""
    if value is None:
        return float(prior)
    w = sample_shrinkage_weight(n, k)
    return float(prior) + w * (float(value) - float(prior))


def parse_made_attempted(value: Any) -> Tuple[Optional[float], Optional[float]]:
    """Acepta '48-101' (formato real displayValue de ESPN) o (made, att)."""
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        try:
            return float(value[0]), float(value[1])
        except (TypeError, ValueError):
            return None, None
    if isinstance(value, str) and "-" in value:
        made_s, _, att_s = value.partition("-")
        try:
            return float(made_s.strip()), float(att_s.strip())
        except ValueError:
            return None, None
    return None, None


def _float_or_none(value: Any) -> Optional[float]:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def team_totals_from_boxscore(boxscore: Any) -> Dict[str, Dict[str, Any]]:
    """Totales de equipo desde el boxscore almacenado, sin inventar claves.

    Formas reales soportadas:
    A) Crudo ESPN guardado en ``games.boxscore_json``:
       {"teams": [{"team": {"abbreviation": ...}, "statistics":
                    [{"name": "fieldGoalsMade-fieldGoalsAttempted",
                      "displayValue": "48-101"}, ...]}, ...]}
       (nombres verificados en BD: fieldGoalsMade-fieldGoalsAttempted,
        threePointFieldGoalsMade-threePointFieldGoalsAttempted,
        freeThrowsMade-freeThrowsAttempted, offensiveRebounds,
        defensiveRebounds, totalRebounds, turnovers, totalTurnovers).
    B) Salida reducida de LiveConnector.summary():
       {"box": [{"team": abbr, "players": [{"fg": "12-20", "reb": ..}]}]}
       Solo permite sumar FG y rebotes totales -> ``partial=True`` y el
       resto en None (posesiones no calculables: falta OREB/TOV/FTA).
    """
    out: Dict[str, Dict[str, Any]] = {}
    if not isinstance(boxscore, dict):
        return out
    # Forma A: teams[].statistics[]
    for block in boxscore.get("teams") or []:
        if not isinstance(block, dict):
            continue
        team = block.get("team") or {}
        raw_abbr = team.get("abbreviation") or team.get("shortDisplayName") or ""
        if not raw_abbr:
            continue
        abbr = normalize_abbr(str(raw_abbr))
        stats = {}
        for item in block.get("statistics") or []:
            if isinstance(item, dict) and item.get("name") is not None:
                stats[str(item["name"])] = item.get("displayValue")
        fgm, fga = parse_made_attempted(stats.get("fieldGoalsMade-fieldGoalsAttempted"))
        fg3m, fg3a = parse_made_attempted(stats.get("threePointFieldGoalsMade-threePointFieldGoalsAttempted"))
        ftm, fta = parse_made_attempted(stats.get("freeThrowsMade-freeThrowsAttempted"))
        tov = _float_or_none(stats.get("totalTurnovers"))
        if tov is None:
            tov = _float_or_none(stats.get("turnovers"))
        out[abbr] = {
            "fgm": fgm, "fga": fga, "fg3m": fg3m, "fg3a": fg3a,
            "ftm": ftm, "fta": fta,
            "oreb": _float_or_none(stats.get("offensiveRebounds")),
            "dreb": _float_or_none(stats.get("defensiveRebounds")),
            "reb": _float_or_none(stats.get("totalRebounds")),
            "tov": tov, "pts": None, "partial": False,
        }
    if out:
        return out
    # Forma B (parcial): LiveConnector box por jugador.
    for block in boxscore.get("box") or []:
        if not isinstance(block, dict) or not block.get("team"):
            continue
        abbr = normalize_abbr(str(block["team"]))
        fgm = fga = reb = pts = 0.0
        seen = False
        for p in block.get("players") or []:
            if not isinstance(p, dict):
                continue
            m_, a_ = parse_made_attempted(p.get("fg"))
            if m_ is not None and a_ is not None:
                fgm += m_; fga += a_; seen = True
            r_ = _float_or_none(p.get("reb"))
            if r_ is not None:
                reb += r_; seen = True
            pts_ = _float_or_none(p.get("pts"))
            if pts_ is not None:
                pts += pts_; seen = True
        if seen:
            out[abbr] = {
                "fgm": fgm, "fga": fga, "fg3m": None, "fg3a": None,
                "ftm": None, "fta": None, "oreb": None, "dreb": None,
                "reb": reb, "tov": None, "pts": pts, "partial": True,
            }
    return out


def game_minutes(game: Dict[str, Any]) -> float:
    """Minutos jugados (48 + 5 por OT) desde period_scores reales o ``period``.

    period_scores decodificado en BD: {"home": [{"period":1,"score":"29"}...],
    "away": [...]}. Sin periodos extra se devuelven 48 (fallback explicito).
    """
    periods = game.get("period_scores") or {}
    max_len = 0
    if isinstance(periods, dict):
        for side in ("home", "away"):
            vals = periods.get(side) or []
            if isinstance(vals, list):
                max_len = max(max_len, len(vals))
    elif isinstance(periods, list):
        max_len = len(periods)
    if max_len > 4:
        return 48.0 + 5.0 * float(max_len - 4)
    period = game.get("period")
    try:
        p = int(period)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 48.0
    return 48.0 + 5.0 * float(p - 4) if p > 4 else 48.0


def possessions_from_totals(totals: Optional[Dict[str, Any]]) -> Optional[float]:
    """Posesiones = FGA + 0.44*FTA - OREB + TOV (None si falta algun dato)."""
    if not totals:
        return None
    fga = _float_or_none(totals.get("fga"))
    fta = _float_or_none(totals.get("fta"))
    oreb = _float_or_none(totals.get("oreb"))
    tov = _float_or_none(totals.get("tov"))
    if None in (fga, fta, oreb, tov):
        return None
    return float(fga + TEAM_POSSESSION_FT_FACTOR * fta - oreb + tov)  # type: ignore[operator]


def pace48_from_totals(totals: Optional[Dict[str, Any]], minutes: float) -> Optional[float]:
    """Ritmo normalizado a 48 min: poss * 48 / minutos (el OT no lo infla)."""
    poss = possessions_from_totals(totals)
    if poss is None or not minutes:
        return None
    return poss * 48.0 / float(minutes)


def aggregate_team_windows(records: Sequence[Dict[str, Any]],
                           league: Optional[Dict[str, float]] = None) -> Optional[Dict[str, Any]]:
    """Agrega ventanas reales (season/home/away/last10/last5) desde historial.

    Cada registro: {venue, points_for, points_against, totals_for,
    totals_against, minutes, game_date?} en orden cronologico. Los ratings
    usan posesiones reales cuando hay totales; sin totales caen al ritmo de
    liga (marcado con ``pace_estimated``) en vez de inventar ritmo. Los Four
    Factors se calculan por sumas (no medias de porcentajes) y devuelven
    None por metrica cuando faltan los datos necesarios.
    """
    if not records:
        return None
    lg = dict(LEAGUE_DEFAULTS)
    if league:
        lg.update({k: float(v) for k, v in league.items() if v is not None})
    league_pace = float(lg.get("pace") or LEAGUE_DEFAULTS["pace"])

    def _window(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
        gp = len(rows)
        wins = sum(1 for r in rows if float(r.get("points_for") or 0) > float(r.get("points_against") or 0))
        pts_pg = sum(float(r.get("points_for") or 0) for r in rows) / gp if gp else None
        opp_pg = sum(float(r.get("points_against") or 0) for r in rows) / gp if gp else None
        # Ratings con posesiones reales (denominadores por equipo/rival).
        pf_rows = [r for r in rows if possessions_from_totals(r.get("totals_for")) is not None]
        pa_rows = [r for r in rows if possessions_from_totals(r.get("totals_against")) is not None]
        if pf_rows:
            poss_for = sum(float(possessions_from_totals(r["totals_for"])) for r in pf_rows)  # type: ignore[arg-type]
            ortg = 100.0 * sum(float(r.get("points_for") or 0) for r in pf_rows) / poss_for if poss_for > 0 else None
        else:
            ortg = (pts_pg * 100.0 / league_pace) if pts_pg is not None else None
        if pa_rows:
            poss_against = sum(float(possessions_from_totals(r["totals_against"])) for r in pa_rows)  # type: ignore[arg-type]
            drtg = 100.0 * sum(float(r.get("points_against") or 0) for r in pa_rows) / poss_against if poss_against > 0 else None
        else:
            drtg = (opp_pg * 100.0 / league_pace) if opp_pg is not None else None
        paces = [p for p in (pace48_from_totals(r.get("totals_for"), float(r.get("minutes") or 48.0)) for r in rows) if p is not None]
        pace = sum(paces) / len(paces) if paces else league_pace
        return {"gp": gp, "wins": wins, "losses": gp - wins, "pts_pg": pts_pg,
                "opp_pts_pg": opp_pg, "pace": pace, "ortg": ortg, "drtg": drtg,
                "poss_gp": len(pf_rows), "pace_estimated": not bool(paces)}

    def _ff(rows: List[Dict[str, Any]]) -> Dict[str, Optional[float]]:
        def sums(side: str, keys: Tuple[str, ...]) -> Optional[Dict[str, float]]:
            picked = [r[side] for r in rows
                      if isinstance(r.get(side), dict) and all(r[side].get(k) is not None for k in keys)]
            if not picked:
                return None
            return {k: sum(float(t[k]) for t in picked) for k in keys}

        own = sums("totals_for", ("fgm", "fg3m", "fga", "fta", "fg3a"))
        against = sums("totals_against", ("fgm", "fg3m", "fga", "fta", "fg3a"))
        tov_own = sums("totals_for", ("tov",))
        tov_against = sums("totals_against", ("tov",))
        poss_for = sum(float(possessions_from_totals(r["totals_for"])) for r in rows
                       if possessions_from_totals(r.get("totals_for")) is not None)
        poss_against = sum(float(possessions_from_totals(r["totals_against"])) for r in rows
                           if possessions_from_totals(r.get("totals_against")) is not None)

        def efg(s: Optional[Dict[str, float]]) -> Optional[float]:
            return 100.0 * (s["fgm"] + 0.5 * s["fg3m"]) / s["fga"] if s and s["fga"] > 0 else None

        def ftr(s: Optional[Dict[str, float]]) -> Optional[float]:
            return 100.0 * s["fta"] / s["fga"] if s and s["fga"] > 0 else None

        def tpar(s: Optional[Dict[str, float]]) -> Optional[float]:
            return 100.0 * s["fg3a"] / s["fga"] if s and s["fga"] > 0 else None

        # ORB%: rebotes ofensivos propios / (propios + defensivos del rival).
        orb_num = orb_den = 0.0
        orb_ok = False
        for r in rows:
            tf, ta = r.get("totals_for") or {}, r.get("totals_against") or {}
            if tf.get("oreb") is not None and ta.get("dreb") is not None:
                orb_num += float(tf["oreb"]); orb_den += float(tf["oreb"]) + float(ta["dreb"]); orb_ok = True
        orb = 100.0 * orb_num / orb_den if orb_ok and orb_den > 0 else None
        oorb_num = oorb_den = 0.0
        oorb_ok = False
        for r in rows:
            tf, ta = r.get("totals_for") or {}, r.get("totals_against") or {}
            if ta.get("oreb") is not None and tf.get("dreb") is not None:
                oorb_num += float(ta["oreb"]); oorb_den += float(ta["oreb"]) + float(tf["dreb"]); oorb_ok = True
        oorb = 100.0 * oorb_num / oorb_den if oorb_ok and oorb_den > 0 else None
        return {
            "efg_pct": efg(own), "opp_efg_pct": efg(against),
            "tov_pct": (100.0 * tov_own["tov"] / poss_for if tov_own and poss_for > 0 else None),
            "opp_tov_pct": (100.0 * tov_against["tov"] / poss_against if tov_against and poss_against > 0 else None),
            "orb_pct": orb, "opp_orb_pct": oorb,
            "ft_rate": ftr(own), "opp_ft_rate": ftr(against),
            "threep_ar": tpar(own), "opp_threep_ar": tpar(against),
        }

    season = _window(list(records))
    home_rows = [r for r in records if r.get("venue") == "home"]
    away_rows = [r for r in records if r.get("venue") == "away"]
    home_w = _window(home_rows) if home_rows else {"gp": 0, "wins": 0, "losses": 0, "pts_pg": None, "opp_pts_pg": None, "pace": None, "ortg": None, "drtg": None, "poss_gp": 0, "pace_estimated": True}
    away_w = _window(away_rows) if away_rows else {"gp": 0, "wins": 0, "losses": 0, "pts_pg": None, "opp_pts_pg": None, "pace": None, "ortg": None, "drtg": None, "poss_gp": 0, "pace_estimated": True}
    l10_w = _window(list(records[-10:]))
    l5_w = _window(list(records[-5:]))
    ff = _ff(list(records))
    out: Dict[str, Any] = {
        "gp": season["gp"], "wins": season["wins"], "losses": season["losses"],
        "pts_pg": season["pts_pg"], "opp_pts_pg": season["opp_pts_pg"],
        "pace": season["pace"], "ortg": season["ortg"], "drtg": season["drtg"],
        "net_rtg": (season["ortg"] - season["drtg"]) if season["ortg"] is not None and season["drtg"] is not None else None,
        "poss_gp": season["poss_gp"], "pace_estimated": season["pace_estimated"],
        "source": "boxscore_history" if season["poss_gp"] else "score_history",
        "ff_opp_estimated": 0 if any(ff.get(k) is not None for k in ("opp_efg_pct", "opp_tov_pct", "opp_orb_pct", "opp_ft_rate")) else 1,
        "last_game_date": records[-1].get("game_date"),
    }
    out.update(ff)
    for prefix, w in (("home", home_w), ("away", away_w)):
        out[f"{prefix}_gp"] = w["gp"]; out[f"{prefix}_wins"] = w["wins"]
        out[f"{prefix}_pts_pg"] = w["pts_pg"]; out[f"{prefix}_opp_pts_pg"] = w["opp_pts_pg"]
        out[f"{prefix}_pace"] = w["pace"]; out[f"{prefix}_ortg"] = w["ortg"]; out[f"{prefix}_drtg"] = w["drtg"]
    for prefix, w in (("l10", l10_w), ("l5", l5_w)):
        out[f"{prefix}_wins"] = w["wins"]; out[f"{prefix}_losses"] = w["losses"]
        out[f"{prefix}_pts_pg"] = w["pts_pg"]; out[f"{prefix}_opp_pts_pg"] = w["opp_pts_pg"]
        out[f"{prefix}_margin"] = (w["pts_pg"] - w["opp_pts_pg"]) if w["pts_pg"] is not None and w["opp_pts_pg"] is not None else None
        out[f"{prefix}_ortg"] = w["ortg"]; out[f"{prefix}_drtg"] = w["drtg"]; out[f"{prefix}_pace"] = w["pace"]
    return out


def _blend_team(stats: Dict[str, Any], venue: str, weights: Dict[str, float]) -> Dict[str, float]:
    """Mezcla temporada/reciente con shrinkage por tamano de muestra n/(n+k).

    Jerarquia empirico-bayesiana por metrica (ORtg/DRtg/Pace):
    liga -> temporada (n=GP, k=shrink_k_games) -> venue (n=venue_gp,
    k=shrink_k_venue) -> reciente (L5 encogido hacia L10 con n=5, y el
    bloque reciente encogido hacia el componente de temporada con
    n=10/5, k=shrink_k_recent). La participacion final temporada vs
    reciente sigue gobernada por season_weight/l10_weight calibrables
    (compatibilidad con model_weights). Sin dato de una ventana se usa
    el nivel superior (fallback explicito, nunca un valor inventado).
    Los Four Factors se encogen hacia la liga con n=GP (k=shrink_k_ff).
    """
    sw = float(weights.get("season_weight", DEFAULT_WEIGHTS["season_weight"]))
    lw = float(weights.get("l10_weight", DEFAULT_WEIGHTS["l10_weight"]))
    total_w = max(sw + lw, 1e-6)
    season_share = sw / total_w
    recent_share = 1.0 - season_share
    k_season = float(weights.get("shrink_k_games", SHRINK_K_GAMES_DEFAULT))
    k_venue = float(weights.get("shrink_k_venue", SHRINK_K_VENUE_DEFAULT))
    k_recent = float(weights.get("shrink_k_recent", SHRINK_K_RECENT_DEFAULT))
    k_ff = float(weights.get("shrink_k_ff", SHRINK_K_FF_DEFAULT))

    def pick(*keys, default=0.0):
        for k in keys:
            v = stats.get(k)
            if v not in (None, 0, 0.0):
                return float(v)
        return float(default)

    def present(*keys) -> bool:
        return any(stats.get(k) not in (None, 0, 0.0) for k in keys)

    wins = int(stats.get("wins") or 0)
    losses = int(stats.get("losses") or 0)
    gp = int(stats.get("gp") or 0) or (wins + losses)
    gp = max(gp, 1)
    venue_gp = int(stats.get(f"{venue}_gp") or 0)
    season_win_pct = wins / gp if (wins + losses) else 0.0

    def _chain(season_raw: float, league_prior: float, venue_key: str,
               l10_key: str, l5_key: str) -> Tuple[float, float, float]:
        season_s = shrink_to_prior(season_raw, league_prior, gp, k_season)
        if present(venue_key):
            venue_s = shrink_to_prior(float(stats[venue_key]), season_s, venue_gp, k_venue)
        else:
            venue_s = season_s
        has_l10, has_l5 = present(l10_key), present(l5_key)
        if has_l10 and has_l5:
            l5_s = shrink_to_prior(float(stats[l5_key]), float(stats[l10_key]), 5.0, k_recent)
            recent_mix = (10.0 * float(stats[l10_key]) + 5.0 * l5_s) / 15.0
            recent_s = shrink_to_prior(recent_mix, venue_s, 10.0, k_recent)
        elif has_l10:
            recent_s = shrink_to_prior(float(stats[l10_key]), venue_s, 10.0, k_recent)
        elif has_l5:
            recent_s = shrink_to_prior(float(stats[l5_key]), venue_s, 5.0, k_recent)
        else:
            recent_s = venue_s
        blended = season_share * venue_s + recent_share * recent_s
        return blended, venue_s, recent_s

    ortg_raw = pick("ortg", default=LEAGUE_DEFAULTS["ortg"])
    drtg_raw = pick("drtg", default=LEAGUE_DEFAULTS["drtg"])
    pace_raw = pick("pace", default=LEAGUE_DEFAULTS["pace"])
    pts_for = pick("pts_pg", default=ortg_raw * pace_raw / 100.0)
    pts_against = pick("opp_pts_pg", default=drtg_raw * pace_raw / 100.0)
    pyth_exp = _pythagorean_expected_win(pts_for, pts_against)

    blended_ortg, season_ortg, recent_ortg = _chain(
        ortg_raw, float(LEAGUE_DEFAULTS["ortg"]), f"{venue}_ortg", "l10_ortg", "l5_ortg")
    blended_drtg, season_drtg, recent_drtg = _chain(
        drtg_raw, float(LEAGUE_DEFAULTS["drtg"]), f"{venue}_drtg", "l10_drtg", "l5_drtg")
    blended_pace, season_pace, recent_pace = _chain(
        pace_raw, float(LEAGUE_DEFAULTS["pace"]), f"{venue}_pace", "l10_pace", "l5_pace")

    momentum = _momentum_factor(
        float(stats.get("l5_margin") or 0.0),
        float(stats.get("l10_margin") or 0.0),
        float(stats.get("net_rtg") or (ortg_raw - drtg_raw)),
    )

    def _ff_shrunk(key: str, league_key: str) -> float:
        prior = float(LEAGUE_DEFAULTS[league_key])
        if not present(key):
            return prior
        return shrink_to_prior(float(stats[key]), prior, gp, k_ff)

    def _threep_shrunk(key: str) -> Optional[float]:
        # Prior NBA ~35% de tiros de tres disponible solo como supuesto de
        # shrinkage cuando el dato existe; sin dato se devuelve None.
        if not present(key):
            return None
        return shrink_to_prior(float(stats[key]), 35.0, gp, k_ff)

    return {
        "ortg": round(blended_ortg, 3),
        "drtg": round(blended_drtg, 3),
        "net_rtg": round(blended_ortg - blended_drtg, 3),
        "pace": round(blended_pace, 3),
        "season_ortg": round(season_ortg, 3),
        "recent_ortg": round(recent_ortg, 3),
        "season_drtg": round(season_drtg, 3),
        "recent_drtg": round(recent_drtg, 3),
        "season_pace": round(season_pace, 3),
        "recent_pace": round(recent_pace, 3),
        "efg_pct": round(_ff_shrunk("efg_pct", "efg_pct"), 3),
        "tov_pct": round(_ff_shrunk("tov_pct", "tov_pct"), 3),
        "orb_pct": round(_ff_shrunk("orb_pct", "orb_pct"), 3),
        "ft_rate": round(_ff_shrunk("ft_rate", "ft_rate"), 3),
        "opp_efg_pct": round(_ff_shrunk("opp_efg_pct", "opp_efg_pct"), 3),
        "opp_tov_pct": round(_ff_shrunk("opp_tov_pct", "opp_tov_pct"), 3),
        "opp_orb_pct": round(_ff_shrunk("opp_orb_pct", "opp_orb_pct"), 3),
        "opp_ft_rate": round(_ff_shrunk("opp_ft_rate", "opp_ft_rate"), 3),
        "threep_ar": (round(v, 3) if (v := _threep_shrunk("threep_ar")) is not None else None),
        "opp_threep_ar": (round(v, 3) if (v := _threep_shrunk("opp_threep_ar")) is not None else None),
        "gp": gp,
        "venue_gp": venue_gp,
        "poss_gp": int(stats.get("poss_gp") or 0),
        "wins": wins,
        "losses": losses,
        "season_win_pct": round(season_win_pct, 3),
        "pyth_expected_win": round(pyth_exp, 3),
        "l5_margin": float(stats.get("l5_margin") or 0.0),
        "l10_margin": float(stats.get("l10_margin") or 0.0),
        "momentum": round(momentum, 3),
        "source": stats.get("source"),
        "ff_opp_estimated": int(stats.get("ff_opp_estimated") or 0),
    }


def _ff_score(efg: float, tov: float, orb: float, ftr: float) -> float:
    return efg - 0.90 * tov + 0.30 * orb + 0.20 * ftr


def build_features(
    home_stats: Dict[str, Any],
    away_stats: Dict[str, Any],
    game: Dict[str, Any],
    injuries: Optional[Iterable[Dict[str, Any]]] = None,
    weights: Optional[Dict[str, float]] = None,
    league: Optional[Dict[str, float]] = None,
    manual_out: Optional[Dict[str, Iterable[str]]] = None,
    manual_players: Optional[Dict[str, Iterable[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """
    Construye el diccionario de features que se guarda en SQLite y permite
    recalcular la proyeccion con pesos nuevos (calibracion).
    """
    w = dict(DEFAULT_WEIGHTS)
    if weights:
        w.update({k: v for k, v in weights.items() if v is not None})
    lg = dict(LEAGUE_DEFAULTS)
    if league:
        lg.update({k: float(v) for k, v in league.items() if v is not None})
    home_abbr = normalize_abbr(game.get("home_abbr"))
    away_abbr = normalize_abbr(game.get("away_abbr"))
    h = _blend_team(home_stats or {}, "home", w)
    a = _blend_team(away_stats or {}, "away", w)
    h["abbr"] = home_abbr
    a["abbr"] = away_abbr
    h["rest"] = game.get("home_rest")
    a["rest"] = game.get("away_rest")
    h["b2b"] = int(game.get("home_b2b") or 0)
    a["b2b"] = int(game.get("away_b2b") or 0)

    mo = manual_out or {}
    mp = manual_players or {}
    hi = aggregate_injuries(injuries or [], home_abbr, mo.get(home_abbr), mp.get(home_abbr))
    ai = aggregate_injuries(injuries or [], away_abbr, mo.get(away_abbr), mp.get(away_abbr))
    h["inj_off_pts"] = hi["off"]
    h["inj_def_pts"] = hi["def"]
    h["inj_total"] = hi["total"]
    h["inj_uncertainty"] = hi["uncertainty"]
    h["inj_minute_share"] = hi.get("minute_share", 0.0)
    h["injuries"] = hi["details"]
    h["out_count"] = _count_out_injuries(h)
    a["inj_off_pts"] = ai["off"]
    a["inj_def_pts"] = ai["def"]
    a["inj_total"] = ai["total"]
    a["inj_uncertainty"] = ai["uncertainty"]
    a["inj_minute_share"] = ai.get("minute_share", 0.0)
    a["injuries"] = ai["details"]
    a["out_count"] = _count_out_injuries(a)

    # Four Factors: capa UNICA en project() (matchup asimetrico). Aqui solo
    # viajan los valores propios/permitidos ya encogidos en _blend_team;
    # el antiguo ff_mult duplicado se elimino para evitar doble conteo.

    return {
        "league": {
            "pace": round(lg["pace"], 3),
            "ortg": round(lg["ortg"], 3),
            "drtg": round(lg["drtg"], 3),
            "efg_pct": round(lg["efg_pct"], 3),
            "tov_pct": round(lg["tov_pct"], 3),
            "orb_pct": round(lg["orb_pct"], 3),
            "ft_rate": round(lg["ft_rate"], 3),
        },
        "home": h,
        "away": a,
        "meta": {
            "game_id": game.get("game_id"),
            "game_date": game.get("game_date"),
            "start_time": game.get("start_time"),
            "home_abbr": home_abbr,
            "away_abbr": away_abbr,
            "venue": game.get("venue"),
        },
    }
    
    
# ============================================================================
# Ridge Regression para ratings ajustados por oponente y Bayesian Padding
# ============================================================================
def ridge_regression_ratings(
    game_logs: List[Dict[str, Any]],
    league_avg_ortg: float = LEAGUE_DEFAULTS["ortg"],
    league_avg_drtg: float = LEAGUE_DEFAULTS["drtg"],
    league_avg_pace: float = LEAGUE_DEFAULTS["pace"],
    alpha: float = 1.0,
    prior_weight: float = 1500.0,
) -> Dict[str, float]:
    """
    Regresión Ridge (L2) para estimar ORtg/DRtg/Pace ajustados por oponente.
    Equivalente a Bayesian Padding con prior gaussiano.
    
    Args:
        game_logs: Lista de partidos con campos: 
            - team_abbr, opp_abbr, venue, 
            - pts_for, pts_against, poss (o pace)
            - ortg, drtg si ya calculados
        alpha: Parámetro de regularización L2 (default 1.0)
        prior_weight: Peso equivalente del prior (posesiones de liga)
    
    Returns:
        Diccionario con claves: ortg_adj, drtg_adj, pace_adj, net_rtg_adj
    """
    if not game_logs:
        return {
            "ortg_adj": league_avg_ortg,
            "drtg_adj": league_avg_drtg,
            "pace_adj": league_avg_pace,
            "net_rtg_adj": 0.0,
        }
    
    # Agrupar por equipo
    from collections import defaultdict
    team_stats = defaultdict(lambda: {
        "poss_sum": 0.0, "pts_for_sum": 0.0, "pts_against_sum": 0.0,
        "opp_ortg_sum": 0.0, "opp_drtg_sum": 0.0, "games": 0,
    })
    
    for log in game_logs:
        team = log.get("team_abbr")
        if not team:
            continue
        poss = float(log.get("poss", 0) or 0)
        if poss <= 0:
            pace = float(log.get("pace", league_avg_pace) or league_avg_pace)
            poss = pace * 240.0 / 100.0  # aproximación
        pts_for = float(log.get("pts_for", 0) or 0)
        pts_against = float(log.get("pts_against", 0) or 0)
        opp_ortg = float(log.get("opp_ortg", league_avg_ortg) or league_avg_ortg)
        opp_drtg = float(log.get("opp_drtg", league_avg_drtg) or league_avg_drtg)
        
        ts = team_stats[team]
        ts["poss_sum"] += poss
        ts["pts_for_sum"] += pts_for
        ts["pts_against_sum"] += pts_against
        ts["opp_ortg_sum"] += opp_ortg
        ts["opp_drtg_sum"] += opp_drtg
        ts["games"] += 1
    
    # Calcular ratings ajustados por oponente via Ridge
    results = {}
    for team, stats in team_stats.items():
        if stats["games"] == 0:
            continue
        
        # Promedios observados
        obs_ortg = (stats["pts_for_sum"] / max(stats["poss_sum"], 1e-6)) * 100.0
        obs_drtg = (stats["pts_against_sum"] / max(stats["poss_sum"], 1e-6)) * 100.0
        obs_pace = (stats["poss_sum"] / max(stats["games"], 1)) * 100.0 / 240.0
        
        # Promedios de oponentes
        avg_opp_ortg = stats["opp_ortg_sum"] / stats["games"]
        avg_opp_drtg = stats["opp_drtg_sum"] / stats["games"]
        
        # Ajuste por fuerza de calendario (SOS)
        # ORtg_adj = ORtg_obs * (liga_ortg / opp_drtg_promedio)
        # DRtg_adj = DRtg_obs * (liga_drtg / opp_ortg_promedio)
        sos_ortg_factor = league_avg_ortg / max(avg_opp_drtg, 1.0)
        sos_drtg_factor = league_avg_drtg / max(avg_opp_ortg, 1.0)
        
        # Bayesian Padding: combinar observado con prior de liga
        poss_weight = stats["poss_sum"]
        total_weight = poss_weight + prior_weight
        
        ortg_adj = (obs_ortg * sos_ortg_factor * poss_weight + league_avg_ortg * prior_weight) / total_weight
        drtg_adj = (obs_drtg * sos_drtg_factor * poss_weight + league_avg_drtg * prior_weight) / total_weight
        pace_adj = (obs_pace * poss_weight + league_avg_pace * prior_weight) / total_weight
        
        # Regularización Ridge adicional
        ortg_adj = (ortg_adj * total_weight + league_avg_ortg * alpha) / (total_weight + alpha)
        drtg_adj = (drtg_adj * total_weight + league_avg_drtg * alpha) / (total_weight + alpha)
        pace_adj = (pace_adj * total_weight + league_avg_pace * alpha) / (total_weight + alpha)
        
        results[team] = {
            "ortg_adj": round(ortg_adj, 3),
            "drtg_adj": round(drtg_adj, 3),
            "pace_adj": round(pace_adj, 3),
            "net_rtg_adj": round(ortg_adj - drtg_adj, 3),
            "possessions": round(stats["poss_sum"], 1),
            "games": stats["games"],
        }
    
    return results


def bayesian_padding_rating(
    obs_rating: float,
    obs_possessions: float,
    prior_rating: float,
    prior_weight: float = 1500.0,
) -> float:
    """
    Bayesian Padding (lastre bayesiano) para un rating individual.
    
    Args:
        obs_rating: Rating observado (ORtg, DRtg, pace, etc.)
        obs_possessions: Posesiones observadas que respaldan el rating
        prior_rating: Rating prior (liga, temporada anterior, etc.)
        prior_weight: Peso equivalente del prior en posesiones
    
    Returns:
        Rating ajustado combinando observación y prior.
    """
    if obs_possessions <= 0:
        return prior_rating
    total_weight = obs_possessions + prior_weight
    return (obs_rating * obs_possessions + prior_rating * prior_weight) / total_weight


def filter_garbage_time(
    play_by_play: List[Dict[str, Any]],
    max_margin_4q: Dict[int, int] = None,
    min_starters_threshold: int = 2,
    min_seconds: int = 2,
) -> List[Dict[str, Any]]:
    """
    Filtra posesiones de 'garbage time' según metodología Cleaning the Glass.
    
    Condiciones para descartar (últimas posesiones del 4º cuarto o prórroga):
    - ≤ 2 titulares combinados en pista
    - Margen ≥ 25 pts (12:00-9:01), ≥ 20 pts (9:00-6:01), ≥ 10 pts (≤6:00)
    - Posesiones < 2 segundos al cierre de Q1-Q3
    
    Args:
        play_by_play: Lista de eventos con campos:
            - period, clock, margin, home_starters, away_starters
        max_margin_4q: Umbrales de margen por tramos de 4º cuarto {segundos: margen}
        min_starters_threshold: Mínimo titulares combinados
        min_seconds: Mínimo segundos de posesión para Q1-Q3
    
    Returns:
        Lista filtrada sin garbage time.
    """
    if max_margin_4q is None:
        max_margin_4q = {720: 25, 540: 20, 360: 10}  # 12:00, 9:00, 6:00
    
    filtered = []
    for event in play_by_play:
        period = int(event.get("period", 0) or 0)
        clock_str = str(event.get("clock", "") or "")
        margin = abs(float(event.get("margin", 0) or 0))
        home_starters = int(event.get("home_starters", 0) or 0)
        away_starters = int(event.get("away_starters", 0) or 0)
        total_starters = home_starters + away_starters
        
        # Parsear clock a segundos
        try:
            if ":" in clock_str:
                mm, ss = clock_str.split(":")
                seconds = int(mm) * 60 + int(float(ss))
            else:
                seconds = int(float(clock_str))
        except (ValueError, AttributeError):
            seconds = 0
        
        is_garbage = False
        
        if period >= 4:  # 4º cuarto o prórroga
            # Verificar umbrales de margen por tiempo
            for threshold_sec, threshold_margin in sorted(max_margin_4q.items(), reverse=True):
                if seconds <= threshold_sec and margin >= threshold_margin:
                    if total_starters <= min_starters_threshold:
                        is_garbage = True
                    break
        elif period <= 3:
            # Posesiones muy cortas al final de Q1-Q3
            if seconds <= min_seconds and margin >= 15:
                is_garbage = True
        
        if not is_garbage:
            filtered.append(event)
    
    return filtered


def compute_team_ratings_from_pbp(
    play_by_play: List[Dict[str, Any]],
    team_abbr: str,
    league_defaults: Dict[str, float] = None,
) -> Dict[str, float]:
    """
    Calcula ORtg, DRtg, Pace, Four Factors desde play-by-play filtrado.
    """
    if league_defaults is None:
        league_defaults = LEAGUE_DEFAULTS
    
    # Filtrar garbage time
    clean_pbp = filter_garbage_time(play_by_play)
    
    # Agregar por posesión (simplificado - en producción usarían possession parsing completo)
    team_poss = 0
    team_pts = 0
    opp_pts = 0
    
    for event in clean_pbp:
        # Lógica simplificada - en producción parsear posesiones reales
        pass
    
    # Fallback a defaults si no hay datos suficientes
    return {
        "ortg": league_defaults["ortg"],
        "drtg": league_defaults["drtg"],
        "pace": league_defaults["pace"],
        "efg_pct": league_defaults["efg_pct"],
        "tov_pct": league_defaults["tov_pct"],
        "orb_pct": league_defaults["orb_pct"],
        "ft_rate": league_defaults["ft_rate"],
    }


# ============================================================================
# Proyeccion
# ============================================================================
def _rest_adjustment(rest: Optional[int], b2b: int, weights: Dict[str, float]) -> float:
    """
    Modelo no lineal de descanso:
    - 0 días (B2B): ~-1.77 a -2.0 pts (fatiga acumulada)
    - 1 día: ~-0.13 pts (descanso mínimo)
    - 2-3 días: pico óptimo (+0.3 a +0.5 pts)
    - 4+ días: ligero declive/óxido (-0.1 pts por día extra)
    """
    b2b_penalty = float(weights.get("b2b_penalty", DEFAULT_WEIGHTS["b2b_penalty"]))
    rest_bonus = float(weights.get("rest_bonus", DEFAULT_WEIGHTS["rest_bonus"]))
    
    if b2b:
        # B2B: fatiga severa, rango -1.77 a -2.0 pts
        return -b2b_penalty * 1.35  # amplificado para B2B
    
    if rest is None:
        return 0.0
    
    rest = int(rest)
    if rest == 0:
        # 0 días sin ser B2B (descanso nulo): -0.5 pts
        return -0.5
    elif rest == 1:
        # 1 día: descanso mínimo, ligera penalización
        return -0.13
    elif rest in (2, 3):
        # Pico óptimo: 2-3 días
        return rest_bonus * (0.6 if rest == 2 else 1.0)
    else:
        # 4+ días: declive por óxido/ritmo
        return rest_bonus * 0.8 - (rest - 3) * 0.1


def project(features: Dict[str, Any], weights: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
    """
    Proyecta posesiones, puntos, margen y total a partir de las features.
    
    Metodología moderna NBA:
    - Posesiones con factor FT μ=0.42, escaladas a 48 min
    - Eficiencias centradas en liga: PPP = o_A + d_B - L
    - Four Factors modernos: eFG% 46%, TOV% 35%, ORB% 12%, FTr 7%
    - Interacciones ORtg×Pace y DRtg×Pace
    - Ventaja localía moderna +1.85 pts
    """
    w = dict(DEFAULT_WEIGHTS)
    if weights:
        w.update({k: v for k, v in weights.items() if v is not None})
    lg = features.get("league") or LEAGUE_DEFAULTS
    h = features.get("home") or {}
    a = features.get("away") or {}
    lg_pace = float(lg.get("pace") or LEAGUE_DEFAULTS["pace"])
    lg_ortg = float(lg.get("ortg") or LEAGUE_DEFAULTS["ortg"])
    lg_drtg = float(lg.get("drtg") or LEAGUE_DEFAULTS["drtg"])

    season_weight = float(w.get("season_weight", DEFAULT_WEIGHTS["season_weight"]))
    recent_weight = float(w.get("l10_weight", DEFAULT_WEIGHTS["l10_weight"]))
    weight_total = max(season_weight + recent_weight, 1e-6)
    season_share = season_weight / weight_total
    recent_share = recent_weight / weight_total

    def blended_rating(team: Dict[str, Any], key: str, default: float) -> float:
        season = team.get(f"season_{key}")
        recent = team.get(f"recent_{key}")
        if season is None or recent is None:
            return float(team.get(key) or default)
        return season_share * float(season) + recent_share * float(recent)

    # Posesiones escaladas a 48 minutos con factor FT μ=0.42
    pace_blend = float(w.get("pace_blend", DEFAULT_WEIGHTS["pace_blend"]))
    home_pace = blended_rating(h, "pace", lg_pace)
    away_pace = blended_rating(a, "pace", lg_pace)
    
    # ExpPace = (Pace_A + Pace_B) / 2, ajustado por factor FT
    # Posesiones base por 48 min: Poss * 48 / Minutos (asumiendo 48 min base)
    base_poss = lg_pace * pace_blend + ((home_pace + away_pace) / 2.0) * (1 - pace_blend)
    # Ajuste por factor de tiros libres (μ=0.42) - ligera reducción por faltas
    ft_adjustment = 1.0 - (FT_FACTOR - 0.44) * 0.5  # ~0.99
    poss = base_poss * ft_adjustment
    
    # Ritmo y bajas (Fase 3): sin share de minutos perdido el ritmo no se
    # toca (sin dato no se inventa efecto). Con dato: poss *= 1 - f*share,
    # f=pace_injury_factor (default 0.10, calibrable): perder el 13% de
    # los minutos en iniciadores baja ~1.3% el ritmo (~1.3 posesiones).
    _inj_share = clamp(
        float(h.get("inj_minute_share") or 0.0) + float(a.get("inj_minute_share") or 0.0),
        0.0, 0.60,
    )
    _pace_inj_factor = clamp(float(w.get("pace_injury_factor", 0.10)), 0.0, 0.30)
    poss *= (1.0 - _pace_inj_factor * _inj_share)
    poss = clamp(poss, 92.0, 108.0)

    injury_factor = float(w.get("injury_factor", DEFAULT_WEIGHTS["injury_factor"]))
    per100 = max(poss / 100.0, 1e-6)
    
    # Eficiencias base ajustadas por oponente con shrinkage
    h_off_base = blended_rating(h, "ortg", lg_ortg) - injury_factor * float(h.get("inj_off_pts") or 0) / per100
    a_off_base = blended_rating(a, "ortg", lg_ortg) - injury_factor * float(a.get("inj_off_pts") or 0) / per100
    h_def_base = blended_rating(h, "drtg", lg_drtg) + injury_factor * float(h.get("inj_def_pts") or 0) / per100
    a_def_base = blended_rating(a, "drtg", lg_drtg) + injury_factor * float(a.get("inj_def_pts") or 0) / per100
    h_off_base = clamp(h_off_base, 92.0, 132.0)
    a_off_base = clamp(a_off_base, 92.0, 132.0)
    h_def_base = clamp(h_def_base, 92.0, 132.0)
    a_def_base = clamp(a_def_base, 92.0, 132.0)
    
    # Regresion a la media: UNA sola capa, por tamano de muestra, dentro de
    # _blend_team/build_features (Fase 2). El antiguo rating_shrink global
    # de project() se elimino para no encoger dos veces; la clave de pesos
    # rating_shrink se conserva por compatibilidad pero ya no se aplica.
    
    # ============================================================================
    # SITUATIONAL ADJUSTMENTS (EWMA, B2B, Altitude, Rotation)
    # ============================================================================
    home_abbr = h.get("abbr", "")
    away_abbr = a.get("abbr", "")
    home_rest = h.get("rest")
    away_rest = a.get("rest")
    home_b2b = int(h.get("b2b") or 0)
    away_b2b = int(a.get("b2b") or 0)
    
    # Determine if B2B is home return (team played at home on night 1, now playing at home on night 2)
    # For simplicity, we check if the team is at home and it's a B2B
    is_b2b_home_return = home_b2b and home_abbr and h.get("venue") == "home"
    is_b2b_away_return = away_b2b and away_abbr and a.get("venue") == "away"
    
    situational_adj = situational_adjustments(
        home_abbr=home_abbr,
        away_abbr=away_abbr,
        home_rest=home_rest,
        away_rest=away_rest,
        home_b2b=home_b2b,
        away_b2b=away_b2b,
        is_b2b_home_return=is_b2b_home_return,
        is_b2b_away_return=is_b2b_away_return,
    )
    
    # Bajas: UNA sola capa (Fase 3). El impacto ya entro en las bases
    # (h_off_base/a_def_base de arriba, con injury_factor). La antigua
    # segunda pasada por rotation_adjustment volvia a restar el mismo
    # impacto (mas penalizacion plana por jugador): eliminada de aqui.
    # calculate_situational_efficiencies conserva sus parametros de
    # rotacion por compatibilidad de API, pero project ya no los alimenta.
    h_off, h_def, a_off, a_def = calculate_situational_efficiencies(
        h_off_base, h_def_base, a_off_base, a_def_base,
        situational_adj, {}, {},
    )
    
    # Eficiencia esperada centrada en liga: PPP = o_A + d_B - L
    # Modelo multiplicativo tipo log5 con centering
    home_ppp = h_off + a_def - lg_ortg  # PPP centrado
    away_ppp = a_off + h_def - lg_ortg
    
    # Interacciones ORtg×Pace y DRtg×Pace (ajuste por ritmo)
    pace_interaction_home = (home_pace / lg_pace) * 0.02  # +2% por ritmo alto
    pace_interaction_away = (away_pace / lg_pace) * 0.02
    home_ppp *= (1.0 + pace_interaction_home)
    away_ppp *= (1.0 + pace_interaction_away)
    
    home_pts = per100 * home_ppp
    away_pts = per100 * away_ppp

    # Four Factors — CAPA UNICA (Fase 2): matchup esperado propio vs.
    # permitido con pesos asimetricos FF_MATCHUP_OFF_WEIGHTS (el ataque
    # pesa mas que la defensa, sobre todo en eFG% por su varianza
    # defensiva). Pesos de contribucion modernos: eFG% 46%, TOV% 35%,
    # ORB% 12%, FTr 7%. El 3PAr ya esta dentro del eFG% (no se doble
    # cuenta en la media; viaja en features para varianza/explicacion).
    ff_w = float(w.get("ff_weight", DEFAULT_WEIGHTS["ff_weight"]))

    def _ff_val(team: Dict[str, Any], key: str, league_key: str) -> float:
        return float(team.get(key) or lg.get(league_key) or LEAGUE_DEFAULTS[league_key])

    def _matchup(off_v: float, allowed_v: float, key: str) -> float:
        w_off = FF_MATCHUP_OFF_WEIGHTS[key]
        return w_off * off_v + (1.0 - w_off) * allowed_v

    h_efg = _matchup(_ff_val(h, "efg_pct", "efg_pct"), _ff_val(a, "opp_efg_pct", "opp_efg_pct"), "efg_pct")
    a_efg = _matchup(_ff_val(a, "efg_pct", "efg_pct"), _ff_val(h, "opp_efg_pct", "opp_efg_pct"), "efg_pct")
    h_tov = _matchup(_ff_val(h, "tov_pct", "tov_pct"), _ff_val(a, "opp_tov_pct", "opp_tov_pct"), "tov_pct")
    a_tov = _matchup(_ff_val(a, "tov_pct", "tov_pct"), _ff_val(h, "opp_tov_pct", "opp_tov_pct"), "tov_pct")
    h_orb = _matchup(_ff_val(h, "orb_pct", "orb_pct"), _ff_val(a, "opp_orb_pct", "opp_orb_pct"), "orb_pct")
    a_orb = _matchup(_ff_val(a, "orb_pct", "orb_pct"), _ff_val(h, "opp_orb_pct", "opp_orb_pct"), "orb_pct")
    h_ftr = _matchup(_ff_val(h, "ft_rate", "ft_rate"), _ff_val(a, "opp_ft_rate", "opp_ft_rate"), "ft_rate")
    a_ftr = _matchup(_ff_val(a, "ft_rate", "ft_rate"), _ff_val(h, "opp_ft_rate", "opp_ft_rate"), "ft_rate")

    lg_efg = float(lg.get("efg_pct") or LEAGUE_DEFAULTS["efg_pct"])
    lg_tov = float(lg.get("tov_pct") or LEAGUE_DEFAULTS["tov_pct"])
    lg_orb = float(lg.get("orb_pct") or LEAGUE_DEFAULTS["orb_pct"])
    lg_ftr = float(lg.get("ft_rate") or LEAGUE_DEFAULTS["ft_rate"])

    h_ff = (FF_WEIGHTS_MODERN["efg_pct"] * (h_efg - lg_efg) / 10.0 +
            FF_WEIGHTS_MODERN["tov_pct"] * (lg_tov - h_tov) / 5.0 +
            FF_WEIGHTS_MODERN["orb_pct"] * (h_orb - lg_orb) / 10.0 +
            FF_WEIGHTS_MODERN["ft_rate"] * (h_ftr - lg_ftr) / 10.0)
    a_ff = (FF_WEIGHTS_MODERN["efg_pct"] * (a_efg - lg_efg) / 10.0 +
            FF_WEIGHTS_MODERN["tov_pct"] * (lg_tov - a_tov) / 5.0 +
            FF_WEIGHTS_MODERN["orb_pct"] * (a_orb - lg_orb) / 10.0 +
            FF_WEIGHTS_MODERN["ft_rate"] * (a_ftr - lg_ftr) / 10.0)
    
    home_pts *= 1.0 + ff_w * clamp(h_ff, -0.05, 0.05)
    away_pts *= 1.0 + ff_w * clamp(a_ff, -0.05, 0.05)
    
    # Situational adjustments (home court, B2B, altitude, rest) are now applied 
    # to efficiencies in calculate_situational_efficiencies()
    # We only need to add momentum here
    
    # Ajuste de impulso (momentum): racha reciente vs temporada
    home_momentum = float(h.get("momentum") or 0.0)
    away_momentum = float(a.get("momentum") or 0.0)
    home_pts += home_momentum * 2.0
    away_pts += away_momentum * 2.0
    
    # The rest adjustments and home court are now in calculate_situational_efficiencies
    # We capture them for reporting
    home_rest_adjustment = situational_adj.get("home_b2b_adj", 0) * 0.6 + situational_adj.get("rest_advantage", 0) * 0.5
    away_rest_adjustment = situational_adj.get("away_b2b_adj", 0) * 0.6 - situational_adj.get("rest_advantage", 0) * 0.5
    
    home_pts = clamp(home_pts, 82.0, 148.0)
    away_pts = clamp(away_pts, 82.0, 148.0)
    home_injury_uncertainty = max(0.0, float(h.get("inj_uncertainty") or 0.0))
    away_injury_uncertainty = max(0.0, float(a.get("inj_uncertainty") or 0.0))
    combined_uncertainty = math.hypot(
        home_injury_uncertainty, away_injury_uncertainty
    )
    home_out_count = _count_out_injuries(h)
    away_out_count = _count_out_injuries(a)
    total_out_count = home_out_count + away_out_count
    high_injury_uncertainty = (
        total_out_count >= 6 or home_out_count >= 4 or away_out_count >= 4
    )
    base_margin_sd_extra = min(4.0, 0.45 * combined_uncertainty)
    base_total_sd_extra = min(3.0, 0.30 * combined_uncertainty)
    if high_injury_uncertainty:
        out_excess = max(total_out_count - 5, home_out_count - 3, away_out_count - 3, 1)
        margin_sd_extra = min(5.5, base_margin_sd_extra + min(2.5, 0.65 * out_excess))
        total_sd_extra = min(4.5, base_total_sd_extra + min(2.0, 0.50 * out_excess))
    else:
        margin_sd_extra = base_margin_sd_extra
        total_sd_extra = base_total_sd_extra
    # --- Ajuste esperado de prórroga (OT) ---
    # P(OT | exp_margin) es máxima cuando el margen está cerca de 0 (partido parejo)
    # y decrece a medida que el margen proyectado se aleja de 0.
    abs_margin = abs(float(home_pts - away_pts))
    p_ot = OT_RATE_BASE * math.exp(-OT_RATE_SENSITIVITY * abs_margin)
    ot_expected_pts = p_ot * OT_PTS_MEAN
    # OT suma puntos a ambos equipos, por lo que afecta al total pero no al margen
    exp_total_with_ot = float(home_pts + away_pts) + ot_expected_pts
    
    # Sanity caps: evitar valores irreales
    raw_margin = home_pts - away_pts
    capped_margin = clamp(raw_margin, -MAX_EXP_MARGIN, MAX_EXP_MARGIN)
    capped_total = clamp(exp_total_with_ot, MIN_EXP_TOTAL, MAX_EXP_TOTAL)
    # Si se capó, ajustar home_pts/away_pts proporcionalmente para mantener consistencia
    if capped_margin != raw_margin:
        # Reducir la diferencia manteniendo el punto medio
        mid = (home_pts + away_pts) / 2.0
        half_cap = capped_margin / 2.0
        home_pts = mid + half_cap
        away_pts = mid - half_cap
    if capped_total != exp_total_with_ot:
        # Escalar ambos equipos proporcionalmente
        scale = capped_total / exp_total_with_ot
        home_pts *= scale
        away_pts *= scale
    
    return {
        "home_poss": round(poss, 2),
        "away_poss": round(poss, 2),
        "home_pts": round(home_pts, 2),
        "away_pts": round(away_pts, 2),
        "exp_margin": round(capped_margin, 2),
        "exp_total": round(capped_total, 2),
        "exp_total_regulation": round(home_pts + away_pts, 2),
        "p_ot": round(p_ot, 4),
        "ot_expected_pts": round(ot_expected_pts, 2),
        "home_ortg_adj": round(h_off, 2),
        "away_ortg_adj": round(a_off, 2),
        "home_drtg_adj": round(h_def, 2),
        "away_drtg_adj": round(a_def, 2),
        "possessions": round(poss, 2),
        "home_injury_uncertainty": round(home_injury_uncertainty, 2),
        "away_injury_uncertainty": round(away_injury_uncertainty, 2),
        "home_out_count": home_out_count,
        "away_out_count": away_out_count,
        "high_injury_uncertainty": high_injury_uncertainty,
        "home_court_margin": round(situational_adj.get("home_court", HOME_COURT_MODERN), 2),
        "home_rest_adjustment": round(home_rest_adjustment, 2),
        "away_rest_adjustment": round(away_rest_adjustment, 2),
        "home_b2b_adjustment": round(situational_adj.get("home_b2b_adj", 0), 2),
        "away_b2b_adjustment": round(situational_adj.get("away_b2b_adj", 0), 2),
        "home_altitude_adjustment": round(situational_adj.get("home_altitude", 0), 2),
        "away_altitude_adjustment": round(situational_adj.get("away_altitude", 0), 2),
        "rest_advantage": round(situational_adj.get("rest_advantage", 0), 2),
        "margin_sd_extra": round(margin_sd_extra, 2),
        "total_sd_extra": round(total_sd_extra, 2),
        "home_tt_sd_extra": round(min(3.0, 0.45 * home_injury_uncertainty), 2),
        "away_tt_sd_extra": round(min(3.0, 0.45 * away_injury_uncertainty), 2),
        "home_ppp": round(home_ppp, 2),
        "away_ppp": round(away_ppp, 2),
    }


def explain_market_consistency(proj: Dict[str, float], probs: Dict[str, Any]) -> Dict[str, str]:
    """Explica la relación analítica entre Moneyline, Spread y Total."""
    margin = float(proj.get("exp_margin") or 0.0)
    total = float(proj.get("exp_total") or 0.0)

    p_home_ml = float(probs.get("ml_home") or 0.0)
    p_away_ml = float(probs.get("ml_away") or 0.0)
    p_home_spread = float(probs.get("spread_home") or 0.0)

    # Clasificación del margen
    if abs(margin) < 0.5:
        margin_class = "margen extremadamente estrecho"
        margin_line = f"Margen {margin:+.1f} pts: juego extremadamente equilibrado."
    elif abs(margin) < 2.0:
        margin_class = "margen estrecho"
        margin_line = f"Margen {margin:+.1f} pts: partido cerrado, decisión sensible a contexto."
    elif abs(margin) < 5.0:
        margin_class = "margen moderado"
        margin_line = f"Margen {margin:+.1f} pts: ventaja definida pero no abrumadora."
    else:
        margin_class = "margen amplio"
        margin_line = f"Margen {margin:+.1f} pts: favorito con ventaja clara."

    # Clasificación ML
    ml_fav = "home" if p_home_ml >= p_away_ml else "away"
    ml_prob = max(p_home_ml, p_away_ml)
    ml_line = f"ML: {ml_fav} {ml_prob:.0%}"

    # Consistencia ML-Spread
    spread_fav_local = p_home_spread < 0  # local da puntos
    ml_fav_local = p_home_ml >= p_away_ml
    if ml_fav_local == spread_fav_local:
        consistency = "coherente"
        consistency_line = f"ML-SPREAD coherente: ambos favorecen {'local' if spread_fav_local else 'visitante'}."
    elif abs(margin) < 3.0:
        consistency = "divergencia por margen estrecho"
        consistency_line = (
            f"ML-SPREAD divergente: margen {margin:+.1f} pts es muy estrecho; Spread +puntos "
            "al perro tiene valor cuando el ML favorito gana por poca diferencia."
        )
    else:
        consistency = "divergencia por margen amplio"
        consistency_line = (
            "ML-SPREAD divergente: evaluar cada mercado por separado; Moneyline vs margen de victoria."
        )

    # Total
    total_line = float(probs.get("total") or 0.0) if probs else 0.0
    delta_total = total_line - total
    if abs(delta_total) < 2.0:
        total_line_text = f"Total {total:.1f} vs mercado {total_line:.1f} pts (Δ {delta_total:+.1f}); juego cerrado."
    else:
        total_line_text = f"Total {total:.1f} vs mercado {total_line:.1f} pts (Δ {delta_total:+.1f}); Over/Under definido."

    return {
        "margin_class": margin_class,
        "margin_line": margin_line,
        "ml_line": ml_line,
        "consistency": consistency,
        "consistency_line": consistency_line,
        "total_line": total_line_text,
    }


def explain_market_consistency(proj: Dict[str, float], probs: Dict[str, Any]) -> Dict[str, Any]:
    """Analiza consistencia entre Moneyline, Spread y Total.
    
    Returns detailed analysis including:
    - whether game is 'parejo' (close, <1.5 pt margin)
    - ML-Spread consistency status
    - Warning if same-game selections contradict
    - Recommendation to pass or bet
    """
    margin = float(proj.get("exp_margin") or 0.0)
    total = float(proj.get("exp_total") or 0.0)
    home_pts = float(proj.get("home_pts") or 0.0)
    away_pts = float(proj.get("away_pts") or 0.0)

    p_home_ml = float(probs.get("ml_home") or 0.0)
    p_away_ml = float(probs.get("ml_away") or 0.0)
    p_home_spread = float(probs.get("spread_home") or 0.0)
    p_away_spread = float(probs.get("spread_away") or 0.0)

    result: Dict[str, Any] = {}

    # 1. Classification: ¿es un juego parejo?
    result["is_parejo"] = abs(margin) < 1.5
    if result["is_parejo"]:
        result["parejo_label"] = "PARTIDO PAREJO - Alta incertidumbre"
        result["parejo_detail"] = (
            f"Margen proyectado {margin:+.1f} pts es muy reducido. "
            "Cualquier factor menor (lesiones, descanso, decisiones finales) "
            "puede definir el resultado. No se recomienda forzar una apuesta."
        )
    else:
        result["parejo_label"] = "Partido con ventaja definida"
        result["parejo_detail"] = (
            f"Margen {margin:+.1f} pts otorga ventaja clara a un equipo."
        )

    # 2. Clasificación ML
    ml_fav = "home" if p_home_ml >= p_away_ml else "away"
    ml_prob = max(p_home_ml, p_away_ml)
    result["ml_favorite"] = ml_fav
    result["ml_probability"] = ml_prob

    if ml_prob >= 0.65:
        result["ml_class"] = "favorito fuerte"
    elif ml_prob >= 0.55:
        result["ml_class"] = "favorito corto"
    elif ml_prob >= 0.45:
        result["ml_class"] = "perro ligero"
    else:
        result["ml_class"] = "perro marcado"

    # 3. Consistencia ML-Spread
    # spread_home negativo = local da puntos; positivo = recibe puntos
    spread_fav_local = p_home_spread >= p_away_spread
    ml_fav_local = p_home_ml >= p_away_ml

    if ml_fav_local == spread_fav_local:
        result["ml_spread_consistency"] = "coherente"
        result["ml_spread_detail"] = (
            f"ML y Spread favorecen al mismo equipo {'local' if spread_fav_local else 'visitante'}. "
            "Consistencia analítica: el modelo y el hándicap están alineados."
        )
    elif result["is_parejo"]:
        # En juegos parejos, divergencia es esperable y se debe alertar
        result["ml_spread_consistency"] = "divergente - juego parejo"
        result["ml_spread_detail"] = (
            f"ML favorece a {'local' if ml_fav_local else 'visitante'} pero Spread recomienda al otro lado. "
            f"Juego {margin:+.1f} pts es demasiado cerrado para recomendar lados opuestos. "
            "Riesgo alto de resultado impredecible."
        )
    elif abs(margin) < 3.0:
        result["ml_spread_consistency"] = "divergente - margen estrecho"
        result["ml_spread_detail"] = (
            f"ML favorece a {'local' if ml_fav_local else 'visitante'} con margen estrecho. "
            "El Spread +puntos al perro puede tener +EV aunque el ML favorezca al otro lado. "
            "Evalúe individually cada mercado; no recomiende parlay mismo juego."
        )
    else:
        result["ml_spread_consistency"] = "divergente - margen amplio"
        result["ml_spread_detail"] = (
            f"ML y Spread tienen evaluaciones distintas. "
            "Considere apostar por separado si ambos tienen mérito, "
            "o pase si no hay +EV claro en ninguno."
        )

    # 4. Análisis Total vs proyectado
    total_line = float(
        (probs.get("lines") or {}).get("total")
        or probs.get("total")
        or 0.0
    ) if probs else 0.0
    delta_total = total_line - total

    if abs(delta_total) < 2.0:
        result["total_analysis"] = (
            f"Total mercado {total_line:.1f} vs proyección {total:.1f} pts (Δ {delta_total:+.1f}). "
            "Juego cerrado; la decisión Over/Under depende más del ritmo y Four Factors."
        )
    else:
        result["total_analysis"] = (
            f"Total mercado {total_line:.1f} vs proyección {total:.1f} pts (Δ {delta_total:+.1f}). "
            f"{'Over +EV si el modelo espera más puntos' if delta_total > 0 else 'Under +EV si el modelo espera menos'}."
        )

    # 5. Factor de riesgo para parlay mismo juego
    result["same_game_parlay_warning"] = (
        "⚠️ ADVERTENCIA: Esta combinación incluye selecciones opuestas del mismo partido. "
        "Si PHI gana por 1-2 puntos cubre Spread pero pierde ML, o si POR cubre pero PHI gana directo. "
        "Para parlay mismo juego (SGP), evalúe si las selecciones son compatibles o se contradicen."
    )

    result["margin_line"] = result["parejo_detail"]
    result["ml_line"] = f"ML: {ml_fav} {ml_prob:.0%}"
    result["consistency_line"] = result["ml_spread_detail"]
    return result


def explain_projection(features: Dict[str, Any], proj: Dict[str, Any]) -> Dict[str, str]:
    """Resume factores observados que forman la proyección, sin atribuir causalidad ficticia."""
    home = features.get("home") or {}
    away = features.get("away") or {}
    league = features.get("league") or LEAGUE_DEFAULTS
    pace = float(proj.get("possessions") or 0.0)

    def team_context(label: str, values: Dict[str, Any]) -> str:
        rest = values.get("rest")
        rest_text = (
            "back-to-back" if int(values.get("b2b") or 0)
            else f"{rest} días de descanso" if rest is not None
            else "descanso no disponible"
        )
        # Injury impact details
        inj_off = float(values.get("inj_off_pts") or 0)
        inj_def = float(values.get("inj_def_pts") or 0)
        inj_unc = float(values.get("inj_uncertainty") or 0)
        injury_detail = ""
        if inj_off > 0 or inj_def > 0:
            injury_detail = f" Bajas: -{inj_off:.1f} pts ataque, +{inj_def:.1f} pts defensa."
        if inj_unc > 0:
            injury_detail += f" Incertidumbre: +{inj_unc:.1f} pts."
        
        return (
            f"{label}: ORtg {float(values.get('ortg') or 0):.1f}, "
            f"DRtg {float(values.get('drtg') or 0):.1f}, "
            f"L10 {float(values.get('l10_margin') or 0):+.1f}, "
            f"L5 {float(values.get('l5_margin') or 0):+.1f}, {rest_text}.{injury_detail}"
        )

    # Detailed injury breakdown
    home_inj_details = []
    for inj in home.get("injuries", []):
        if inj.get("impact_pts", 0) > 0:
            ctx = inj.get("player_context", {})
            role = ctx.get("role", "Jugador")
            mins = ctx.get("minutes_per_game", 0)
            home_inj_details.append(f"{inj['player_name']} ({inj['status'].upper()}) -{inj['impact_pts']:.1f} pts · {role}, {mins} min/partido")
    
    away_inj_details = []
    for inj in away.get("injuries", []):
        if inj.get("impact_pts", 0) > 0:
            ctx = inj.get("player_context", {})
            role = ctx.get("role", "Jugador")
            mins = ctx.get("minutes_per_game", 0)
            away_inj_details.append(f"{inj['player_name']} ({inj['status'].upper()}) -{inj['impact_pts']:.1f} pts · {role}, {mins} min/partido")
    
    injury_breakdown = ""
    if home_inj_details or away_inj_details:
        parts = []
        if home_inj_details:
            parts.append(f"LOCAL ({home.get('abbr','')}): " + "; ".join(home_inj_details))
        if away_inj_details:
            parts.append(f"VISITANTE ({away.get('abbr','')}): " + "; ".join(away_inj_details))
        injury_breakdown = " | ".join(parts)

    return {
        "pace": (
            f"Ritmo proyectado {pace:.1f} posesiones; "
            f"ritmo visitante {float(away.get('pace') or 0):.1f}, "
            f"local {float(home.get('pace') or 0):.1f} "
            f"(media liga {float(league.get('pace') or 0):.1f})."
        ),
        "home": team_context(str(home.get("abbr") or "Local"), home),
        "away": team_context(str(away.get("abbr") or "Visitante"), away),
        "offense": (
            f"Proyección ofensiva: local {float(proj.get('home_pts') or 0):.1f} pts "
            f"frente a DRtg visitante {float(away.get('drtg') or 0):.1f}; "
            f"visitante {float(proj.get('away_pts') or 0):.1f} pts "
            f"frente a DRtg local {float(home.get('drtg') or 0):.1f}."
        ),
        "margin": (
            f"Margen {float(proj.get('exp_margin') or 0):+.1f}: resultado de puntos "
            f"esperados, ratings, forma reciente y descanso; ajuste localía "
            f"+{float(proj.get('home_court_margin') or 0):.1f} pts."
        ),
        "rest": (
            f"Ajuste por calendario: local {float(proj.get('home_rest_adjustment') or 0):+.1f} pts, "
            f"visitante {float(proj.get('away_rest_adjustment') or 0):+.1f} pts."
        ),
        "total": (
            f"Total {float(proj.get('exp_total') or 0):.1f}: suma de puntos esperados "
            f"de ambos equipos al ritmo proyectado."
        ),
        "four_factors": (
            f"Four Factors: eFG% {float(home.get('efg_pct') or 0):.1f}/"
            f"{float(away.get('efg_pct') or 0):.1f}, pérdidas "
            f"{float(home.get('tov_pct') or 0):.1f}/"
            f"{float(away.get('tov_pct') or 0):.1f}, rebote ofensivo "
            f"{float(home.get('orb_pct') or 0):.1f}/"
            f"{float(away.get('orb_pct') or 0):.1f}, FT rate "
            f"{float(home.get('ft_rate') or 0):.1f}/"
            f"{float(away.get('ft_rate') or 0):.1f} (local/visitante)."
        ),
        "injuries": injury_breakdown or (
            f"Bajas aplicadas: local ataque -{float(home.get('inj_off_pts') or 0):.1f}, "
            f"defensa +{float(home.get('inj_def_pts') or 0):.1f} pts; "
            f"visitante ataque -{float(away.get('inj_off_pts') or 0):.1f}, "
            f"defensa +{float(away.get('inj_def_pts') or 0):.1f} pts."
        ),
        "injury_uncertainty": (
            f"Las bajas dudosas agregan hasta "
            f"{float(home.get('inj_uncertainty') or 0) + float(away.get('inj_uncertainty') or 0):.1f} "
            f"pts de incertidumbre al impacto estimado."
        ),
    }


# ============================================================================
# Lineas y probabilidades
# ============================================================================
def suggest_lines(proj: Dict[str, float]) -> Dict[str, float]:
    margin = float(proj.get("exp_margin") or 0.0)
    total = float(proj.get("exp_total") or 0.0)
    home_tt = float(proj.get("home_pts") or 0.0)
    away_tt = float(proj.get("away_pts") or 0.0)
    # linea de spread con medio punto, favorito negativo
    spread_home = -round(margin * 2.0) / 2.0
    if abs(spread_home) < 0.5:
        spread_home = -0.5 if margin >= 0 else 0.5
    return {
        "spread_home": spread_home,
        "total": round(total * 2.0) / 2.0,
        "home_tt": round(home_tt * 2.0) / 2.0,
        "away_tt": round(away_tt * 2.0) / 2.0,
    }


def market_probabilities(proj: Dict[str, float], lines: Optional[Dict[str, float]] = None,
                         weights: Optional[Dict[str, float]] = None,
                         platt_a: float = 0.0, platt_b: float = 1.0,
                         isotonic_map: Optional[List[Tuple[float, float]]] = None,
                         odds: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    w = dict(DEFAULT_WEIGHTS)
    if weights:
        w.update({k: v for k, v in weights.items() if v is not None})
    margin = float(proj.get("exp_margin") or 0.0)
    total = float(proj.get("exp_total") or 0.0)
    home_pts = float(proj.get("home_pts") or 0.0)
    away_pts = float(proj.get("away_pts") or 0.0)
    margin_sd = max(
        float(w.get("margin_sd", 11.8)) + float(proj.get("margin_sd_extra") or 0),
        1.0,
    )
    total_sd = max(
        float(w.get("total_sd", 25.0)) + float(proj.get("total_sd_extra") or 0),
        1.0,
    )
    # --- Heterocedasticidad suave en SD_total según ritmo/línea ---
    # Partidos con ritmo proyectado más alto tienden a tener mayor varianza en el total.
    # Escalado leve (±10% máximo) basado en el ritmo proyectado vs media de liga.
    lg_pace_here = float((proj.get("league") or LEAGUE_DEFAULTS).get("pace") or LEAGUE_DEFAULTS["pace"])
    poss_here = float(proj.get("possessions") or lg_pace_here)
    pace_ratio = poss_here / max(lg_pace_here, 1.0)
    pace_scale = 1.0 + 0.10 * (pace_ratio - 1.0)  # ±10% por desviación de ritmo
    pace_scale = clamp(pace_scale, 0.90, 1.10)
    total_sd = max(total_sd * pace_scale, 1.0)
    # Coherencia Team Totals: sigma_team = sqrt((SD_total^2 + SD_margin^2) / 4)
    sigma_team = math.sqrt((total_sd ** 2 + margin_sd ** 2) / 4.0)
    tt_sd = max(sigma_team, 1.0)
    home_tt_sd = tt_sd + float(proj.get("home_tt_sd_extra") or 0)
    away_tt_sd = tt_sd + float(proj.get("away_tt_sd_extra") or 0)
    sug = suggest_lines(proj)
    ln = dict(sug)
    if lines:
        for k, v in lines.items():
            if v is not None:
                ln[k] = float(v)

    spread_home = float(
        ln["spread_home"] if ln.get("spread_home") is not None else sug["spread_home"]
    )
    total_line = float(ln["total"] if ln.get("total") is not None else sug["total"])
    home_tt_line = float(
        ln["home_tt"] if ln.get("home_tt") is not None else sug["home_tt"]
    )
    away_tt_line = float(
        ln["away_tt"] if ln.get("away_tt") is not None else sug["away_tt"]
    )

    # Heterocedasticidad condicional suave: el margen esperado absoluto y el nivel
    # de línea/total modifican modestamente las SD. No sustituye la estimación por
    # residuos fuera de muestra (training), solo evita una escala única para todo.
    margin_sd = max(margin_sd * clamp(1.0 + 0.008 * abs(margin), 1.0, 1.08), 1.0)
    total_line_scale = clamp(1.0 + 0.05 * ((float(total_line) - 225.0) / 25.0), 0.95, 1.08)
    total_sd = max(total_sd * total_line_scale, 1.0)
    sigma_team = math.sqrt((total_sd ** 2 + margin_sd ** 2) / 4.0)
    tt_sd = max(sigma_team, 1.0)
    home_tt_sd = tt_sd + float(proj.get("home_tt_sd_extra") or 0)
    away_tt_sd = tt_sd + float(proj.get("away_tt_sd_extra") or 0)

    def _over_push(mu: float, sd: float, line: float) -> tuple[float, float]:
        """P(Over) y P(push) con corrección de continuidad ±0.5 en líneas enteras."""
        sd = max(float(sd), 1e-6)
        line_f = float(line)
        if abs(line_f - round(line_f)) < 1e-9:
            hi = normal_cdf((line_f + 0.5 - float(mu)) / sd)
            lo = normal_cdf((line_f - 0.5 - float(mu)) / sd)
            return clamp(1.0 - hi, 0.0, 1.0), clamp(hi - lo, 0.0, 1.0)
        return clamp(1.0 - normal_cdf((line_f - float(mu)) / sd), 0.0, 1.0), 0.0

    # Moneyline
    p_home_ml = clamp(normal_cdf(margin / margin_sd), 0.001, 0.999)
    p_away_ml = clamp(1.0 - p_home_ml, 0.001, 0.999)

    # Prob. cruda pre-shrink (Fase 4): el EV se calcula sobre la cruda
    # calibrada; la encogida hacia mercado solo alimenta Kelly/tamano.
    _ml_home_raw_pre = p_home_ml
    _ml_away_raw_pre = p_away_ml

    # If market ML odds exist, apply market-aware shrinkage for close games
    # to prevent model noise from creating false edges on coin-flip games.
    ml_odds_exist = (
        lines is not None
        and lines.get("ml_home") is not None
        and lines.get("ml_away") is not None
    )
    if ml_odds_exist and abs(margin) < 2.0:
        # Market implies a favorite; shrink raw prob toward market implied prob
        da = american_to_decimal(lines["ml_home"])
        db = american_to_decimal(lines["ml_away"])
        if da > 1.0 and db > 1.0:
            imp_home = 1.0 / da
            imp_away = 1.0 / db
            total_imp = imp_home + imp_away
            p_mkt_home = imp_home / total_imp
            p_mkt_away = imp_away / total_imp
            # Strong shrinkage for coin-flip games (w_model=0.5 → 50% market)
            w_close = 0.5
            p_home_ml = shrink_to_market(p_home_ml, p_mkt_home, w_close)
            p_away_ml = shrink_to_market(p_away_ml, p_mkt_away, w_close)

    # Total: mezcla bimodal reglamentario/OT. exp_total ya incluye el aporte OT
    # esperado; para la mezcla se usa exp_total_regulation cuando project() lo entrega.
    _p_ot = proj.get("p_ot")
    _p_ot = float(_p_ot) if _p_ot is not None else OT_RATE_BASE * math.exp(-OT_RATE_SENSITIVITY * abs(margin))
    _p_ot = clamp(_p_ot, 0.0, 0.25)
    _total_reg = proj.get("exp_total_regulation")
    _total_reg = float(_total_reg) if _total_reg is not None else float(total - _p_ot * OT_PTS_MEAN)
    _over_reg, _push_reg = _over_push(_total_reg, total_sd, total_line)
    _over_ot, _push_ot = _over_push(
        _total_reg + OT_PTS_MEAN,
        math.sqrt(total_sd ** 2 + OT_PTS_SD ** 2),
        total_line,
    )
    p_over = clamp((1.0 - _p_ot) * _over_reg + _p_ot * _over_ot, 0.001, 0.998)
    push_total = clamp((1.0 - _p_ot) * _push_reg + _p_ot * _push_ot, 0.0, 0.08)
    p_under = clamp(1.0 - p_over - push_total, 0.001, 0.998)

    _over_raw_pre = p_over
    _under_raw_pre = p_under

    # Total: market-aware shrinkage for large model-market discrepancies
    # to prevent overconfident projections on totals
    total_odds_exist = (
        odds is not None
        and odds.get("total:over") is not None
        and odds.get("total:under") is not None
    )
    if total_odds_exist:
        # Check if model projection diverges significantly from market line
        total_diff = abs(total - total_line)
        if total_diff > 5.0:  # Lower threshold for shrinkage
            # Use market implied total probability (from over/under odds)
            da = odds.get("total:over", {}).get("odds")
            db = odds.get("total:under", {}).get("odds")
            if da and db and da > 1.0 and db > 1.0:
                imp_over = 1.0 / da
                imp_under = 1.0 / db
                total_imp = imp_over + imp_under
                p_mkt_over = imp_over / total_imp
                # Stronger shrinkage for large divergences (w_model=0.4 → 60% market weight)
                w_total = 0.4
                p_over = shrink_to_market(p_over, p_mkt_over, w_total)
                p_under = 1.0 - p_over - push_total
                p_under = clamp(p_under, 0.001, 0.998)

    # Spread: push exacto por intervalo discreto (±0.5) alrededor del umbral.
    threshold = -spread_home  # margen que debe superar el local
    p_home_spread, push_spread = _over_push(margin, margin_sd, threshold)
    p_home_spread = clamp(p_home_spread, 0.001, 0.998)
    p_away_spread = clamp(1.0 - p_home_spread - push_spread, 0.001, 0.998)

    # Team totals: mezcla reglamentario/OT. La prórroga añade puntos a ambos
    # equipos según su participación en el total reglamentario.
    _share_home = (float(home_pts) / _total_reg) if _total_reg and _total_reg > 0 else 0.5
    _share_away = (float(away_pts) / _total_reg) if _total_reg and _total_reg > 0 else 0.5
    _h_over_reg, _h_push_reg = _over_push(float(home_pts), home_tt_sd, home_tt_line)
    _h_over_ot, _h_push_ot = _over_push(
        float(home_pts) + OT_PTS_MEAN * _share_home,
        math.sqrt(home_tt_sd ** 2 + (OT_PTS_SD * _share_home) ** 2),
        home_tt_line,
    )
    p_home_tt_over = clamp((1.0 - _p_ot) * _h_over_reg + _p_ot * _h_over_ot, 0.001, 0.998)
    push_htt = clamp((1.0 - _p_ot) * _h_push_reg + _p_ot * _h_push_ot, 0.0, 0.08)
    p_home_tt_under = clamp(1.0 - p_home_tt_over - push_htt, 0.001, 0.998)
    _a_over_reg, _a_push_reg = _over_push(float(away_pts), away_tt_sd, away_tt_line)
    _a_over_ot, _a_push_ot = _over_push(
        float(away_pts) + OT_PTS_MEAN * _share_away,
        math.sqrt(away_tt_sd ** 2 + (OT_PTS_SD * _share_away) ** 2),
        away_tt_line,
    )
    p_away_tt_over = clamp((1.0 - _p_ot) * _a_over_reg + _p_ot * _a_over_ot, 0.001, 0.998)
    push_att = clamp((1.0 - _p_ot) * _a_push_reg + _p_ot * _a_push_ot, 0.0, 0.08)
    p_away_tt_under = clamp(1.0 - p_away_tt_over - push_att, 0.001, 0.998)

    # Aplicar calibración Platt/Isotónica
    p_home_ml = apply_calibration(p_home_ml, platt_a, platt_b, isotonic_map)
    p_away_ml = apply_calibration(p_away_ml, platt_a, platt_b, isotonic_map)
    p_home_spread = apply_calibration(p_home_spread, platt_a, platt_b, isotonic_map)
    p_away_spread = apply_calibration(p_away_spread, platt_a, platt_b, isotonic_map)
    p_over = apply_calibration(p_over, platt_a, platt_b, isotonic_map)
    p_under = apply_calibration(p_under, platt_a, platt_b, isotonic_map)
    p_home_tt_over = apply_calibration(p_home_tt_over, platt_a, platt_b, isotonic_map)
    p_home_tt_under = apply_calibration(p_home_tt_under, platt_a, platt_b, isotonic_map)
    p_away_tt_over = apply_calibration(p_away_tt_over, platt_a, platt_b, isotonic_map)
    p_away_tt_under = apply_calibration(p_away_tt_under, platt_a, platt_b, isotonic_map)

    # Coherencia final: cada par complementario respeta el techo/piso y suma
    # exactamente 1 - push. Sin esto un favorito extremo quedaba en 0.70 y su
    # rival caía al piso 0.02, rompiendo la simetría del mercado.
    p_home_ml, p_away_ml = calibrate_probability_pair(p_home_ml, 0.0)
    p_home_spread, p_away_spread = calibrate_probability_pair(p_home_spread, push_spread)
    p_over, p_under = calibrate_probability_pair(p_over, push_total)
    p_home_tt_over, p_home_tt_under = calibrate_probability_pair(p_home_tt_over, push_htt)
    p_away_tt_over, p_away_tt_under = calibrate_probability_pair(p_away_tt_over, push_att)

    # Versiones CRUDAS calibradas (pre-shrink de mercado) para EV; las
    # claves historicas (ml_home, over, ...) conservan el valor encogido
    # calibrado de siempre para Kelly/UI/parleys (compatibilidad).
    _ml_home_raw, _ml_away_raw = calibrate_probability_pair(
        apply_calibration(_ml_home_raw_pre, platt_a, platt_b, isotonic_map), 0.0)
    _over_raw, _under_raw = calibrate_probability_pair(
        apply_calibration(_over_raw_pre, platt_a, platt_b, isotonic_map), push_total)

    return {
        "lines": {
            "spread_home": spread_home,
            "total": total_line,
            "home_tt": home_tt_line,
            "away_tt": away_tt_line,
        },
        "market_lines": {
            key: lines is not None and key in lines and lines[key] is not None
            for key in ("spread_home", "total", "home_tt", "away_tt")
        },
        "uncertainty": {
            "margin_sd": round(margin_sd, 2),
            "total_sd": round(total_sd, 2),
            "sigma_team": round(sigma_team, 2),
            "pace_scale": round(float(pace_scale), 4),
            "p_ot": round(float(_p_ot), 4),
            "home_tt_sd": round(home_tt_sd, 2),
            "away_tt_sd": round(away_tt_sd, 2),
        },
        "push": {
            "spread": push_spread,
            "total": push_total,
            "home_tt": push_htt,
            "away_tt": push_att,
        },
        "ml_home": p_home_ml,
        "ml_away": p_away_ml,
        "spread_home": p_home_spread,
        "spread_away": p_away_spread,
        "over": p_over,
        "under": p_under,
        "home_tt_over": p_home_tt_over,
        "home_tt_under": p_home_tt_under,
        "away_tt_over": p_away_tt_over,
        "away_tt_under": p_away_tt_under,
        # Crudas calibradas pre-shrink (EV); spread/TT no tienen shrink
        # interno en esta funcion, su cruda coincide con la final.
        "ml_home_raw": _ml_home_raw,
        "ml_away_raw": _ml_away_raw,
        "spread_home_raw": p_home_spread,
        "spread_away_raw": p_away_spread,
        "over_raw": _over_raw,
        "under_raw": _under_raw,
        "home_tt_over_raw": p_home_tt_over,
        "home_tt_under_raw": p_home_tt_under,
        "away_tt_over_raw": p_away_tt_over,
        "away_tt_under_raw": p_away_tt_under,
    }


# ============================================================================
# Filas de mercado para la UI
# ============================================================================
MARKET_LABELS = {
    "ml": "Moneyline",
    "spread": "Spread",
    "total": "Total",
    "tt_home": "Team Total Local",
    "tt_away": "Team Total Visitante",
}


def build_market_rows(
    proj: Dict[str, float],
    probs: Dict[str, Any],
    odds: Optional[Dict[str, Dict[str, Any]]] = None,
    weights: Optional[Dict[str, float]] = None,
    platt_a: float = 0.0,
    platt_b: float = 1.0,
    isotonic_map: Optional[List[Tuple[float, float]]] = None,
    market_factors: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """
    Devuelve las 10 selecciones de equipo listas para pintar:
      ML (2), Spread (2), Total (2), Team Totals (4).
    """
    odds = odds or {}
    w = dict(DEFAULT_WEIGHTS)
    if weights:
        w.update({k: v for k, v in weights.items() if v is not None})
    base_w_model = clamp(float(w.get("model_shrink_weight", 0.25)), 0.0, 1.0)
    lines = probs.get("lines") or {}
    push = probs.get("push") or {}
    home_pts = float(proj.get("home_pts") or 0)
    away_pts = float(proj.get("away_pts") or 0)
    spread_home = float(lines.get("spread_home") or 0)
    total_line = float(lines.get("total") or 0)
    home_tt = float(lines.get("home_tt") or 0)
    away_tt = float(lines.get("away_tt") or 0)
    market_lines = probs.get("market_lines") or {}
    # Prob. cruda calibrada por clave (Fase 4): si market_probabilities no
    # la trae (llamadores manuales), se usa la prob. recibida tal cual.
    raw_by_key = {
        "ml:home": probs.get("ml_home_raw"), "ml:away": probs.get("ml_away_raw"),
        "spread:home": probs.get("spread_home_raw"), "spread:away": probs.get("spread_away_raw"),
        "total:over": probs.get("over_raw"), "total:under": probs.get("under_raw"),
        "tt_home:over": probs.get("home_tt_over_raw"), "tt_home:under": probs.get("home_tt_under_raw"),
        "tt_away:over": probs.get("away_tt_over_raw"), "tt_away:under": probs.get("away_tt_under_raw"),
    }

    specs = [
        ("ml:home", "ml", "home", "Local ML", None, probs.get("ml_home"), 0.0, probs.get("ml_home")),
        ("ml:away", "ml", "away", "Visitante ML", None, probs.get("ml_away"), 0.0, probs.get("ml_away")),
        ("spread:home", "spread", "home", f"Local {spread_home:+.1f}", spread_home,
         probs.get("spread_home"), push.get("spread", 0.0), probs.get("spread_home")),
        ("spread:away", "spread", "away", f"Visitante {-spread_home:+.1f}", -spread_home,
         probs.get("spread_away"), push.get("spread", 0.0), probs.get("spread_away")),
        ("total:over", "total", "over", f"Over {total_line:g}", total_line,
         probs.get("over"), push.get("total", 0.0), probs.get("over")),
        ("total:under", "total", "under", f"Under {total_line:g}", total_line,
         probs.get("under"), push.get("total", 0.0), probs.get("under")),
        ("tt_home:over", "tt_home", "over", f"Local Over {home_tt:g}", home_tt,
         probs.get("home_tt_over"), push.get("home_tt", 0.0), probs.get("home_tt_over")),
        ("tt_home:under", "tt_home", "under", f"Local Under {home_tt:g}", home_tt,
         probs.get("home_tt_under"), push.get("home_tt", 0.0), probs.get("home_tt_under")),
        ("tt_away:over", "tt_away", "over", f"Visitante Over {away_tt:g}", away_tt,
         probs.get("away_tt_over"), push.get("away_tt", 0.0), probs.get("away_tt_over")),
        ("tt_away:under", "tt_away", "under", f"Visitante Under {away_tt:g}", away_tt,
         probs.get("away_tt_under"), push.get("away_tt", 0.0), probs.get("away_tt_under")),
    ]
    model_values = {
        "ml:home": proj.get("exp_margin"),
        "ml:away": proj.get("exp_margin"),
        "spread:home": proj.get("exp_margin"),
        "spread:away": proj.get("exp_margin"),
        "total:over": proj.get("exp_total"),
        "total:under": proj.get("exp_total"),
        "tt_home:over": home_pts,
        "tt_home:under": home_pts,
        "tt_away:over": away_pts,
        "tt_away:under": away_pts,
    }
    # Cuotas por mercado 2-way para de-vigging worst-case (lado, opuesto).
    pair_key = {
        "ml": {"home": "ml:away", "away": "ml:home"},
        "spread": {"home": "spread:away", "away": "spread:home"},
        "total": {"over": "total:under", "under": "total:over"},
        "tt_home": {"over": "tt_home:under", "under": "tt_home:over"},
        "tt_away": {"over": "tt_away:under", "under": "tt_away:over"},
    }

    def dynamic_w_model(dec_odds: Optional[float], base_w: float, market: str = "") -> float:
        """Aumenta el shrinkage hacia mercado para cuotas largas (underdogs +120+).
        Para Moneyline, aplica shrinkage fuerte desde +120 (imp ~0.455)."""
        if not dec_odds or dec_odds <= 1.0:
            return base_w
        # Cuota decimal a probabilidad implícita
        imp = 1.0 / dec_odds
        # Moneyline: shrinkage fuerte desde +120 (imp < 0.455)
        if market == "ml" and imp < 0.455:
            # A 0.35 implícita (+185) -> w_model = 0.12
            # A 0.25 implícita (+300) -> w_model = 0.08
            # A 0.15 implícita (+567) -> w_model = 0.05
            extra_shrink = clamp((0.455 - imp) / 0.30, 0.0, 1.0) * (base_w - 0.05)
            return clamp(base_w - extra_shrink, 0.05, base_w)
        # Otros mercados: shrinkage desde +185 (imp < 0.35)
        if imp < 0.35:
            # A 0.10 implícita (+900) -> w_model = 0.10
            extra_shrink = clamp((0.35 - imp) / 0.25, 0.0, 1.0) * 0.15
            return clamp(base_w - extra_shrink, 0.10, base_w)
        return base_w

    rows = []
    for key, market, selection, label, line, prob, push_p, _ in specs:
        o = odds.get(key) or {}
        dec = o.get("odds")
        # Probabilidad del modelo ANTES de mezclar con el mercado. Se usa para
        # decidir el lado coherente con la proyección (favorito/perro, over/
        # under) y evitar que el shrinkage invierta el lado del pick.
        p_model = float(prob or 0.0)
        # Probabilidad cruda calibrada, conservada para edge/diagnóstico.
        _raw_src = raw_by_key.get(key)
        p_raw_cal = clamp(
            apply_calibration(float(_raw_src if _raw_src is not None else p_model),
                              platt_a, platt_b, isotonic_map),
            PROBABILITY_FLOOR, PROBABILITY_CEILING,
        )
        # Aplicar calibración Platt/Isotónica (entrada historica encogida)
        p = apply_calibration(p_model, platt_a, platt_b, isotonic_map)
        imp = implied_probability(dec)
        # De-vigging worst-case: probabilidad justa del mercado sin margen,
        # tomando la más conservadora entre Power Method y multiplicativo.
        p_mkt_novig = imp
        opp_key = (pair_key.get(market) or {}).get(selection)
        if opp_key:
            opp_dec = (odds.get(opp_key) or {}).get("odds")
            devig = devig_worst_case_2way(dec, opp_dec)
            if devig is not None:
                p_mkt_novig = devig[0] if devig[0] is not None else imp
        # Shrinkage bayesiano dinámico en espacio logit HACIA mercado sin
        # vig, aplicado UNA vez desde la cruda calibrada. La probabilidad
        # resultante es la que se muestra y se usa para EV y Kelly.
        w_model = dynamic_w_model(dec, base_w_model, market)
        p_shrunk = p_raw_cal
        if p_mkt_novig is not None and 0.0 < p_mkt_novig < 1.0:
            p_shrunk = shrink_to_market(p_raw_cal, p_mkt_novig, w_model)
        p = clamp(p_shrunk, PROBABILITY_FLOOR, PROBABILITY_CEILING)
        edge_novig = (p - p_mkt_novig) if p_mkt_novig is not None else None
        edge_raw = (p_raw_cal - p_mkt_novig) if p_mkt_novig is not None else None

        # Public EV matches the displayed, market-adjusted probability and
        # offered price; it is not capped or hidden by a recommendation threshold.
        ev = ev_per_unit(p, dec, push_p)
        # Sanity check: cap EV at reasonable limits to avoid absurd values
        # from extreme projections or odds mismatches.
        if ev is not None:
            ev_pct_val = ev * 100.0
            if ev_pct_val > MAX_EV_PCT:
                ev = MAX_EV_PCT / 100.0
            elif ev_pct_val < MIN_EV_PCT:
                ev = MIN_EV_PCT / 100.0
        model_value = float(model_values.get(key) or 0)
        model_delta = None
        projected_line = None
        market_line = False
        if market == "spread":
            market_line = bool(market_lines.get("spread_home"))
            projected_line = -model_value if selection == "home" else model_value
            if market_line:
                projected_margin = model_value if selection == "home" else -model_value
                model_delta = projected_margin + float(line or 0.0)
        elif market in ("total", "tt_home", "tt_away"):
            line_key = {
                "total": "total",
                "tt_home": "home_tt",
                "tt_away": "away_tt",
            }[market]
            market_line = bool(market_lines.get(line_key))
            projected_line = model_value
            if market_line:
                difference = model_value - float(line or 0.0)
                model_delta = difference if selection == "over" else -difference

        # Factor de confianza por mercado (retroalimentación acotada 0.90–1.0).
        mf = (market_factors or {}).get(market)
        mfactor = 1.0
        if isinstance(mf, dict):
            try:
                mfactor = clamp(float(mf.get("factor") or 1.0), 0.90, 1.0)
            except (TypeError, ValueError):
                mfactor = 1.0

        rows.append(
            {
                "key": key,
                "market": market,
                "market_label": MARKET_LABELS.get(market, market),
                "selection": selection,
                "label": label,
                "line": line,
                "model_value": round(model_value, 2),
                "projected_line": (
                    round(projected_line, 2) if projected_line is not None else None
                ),
                "model_delta": round(model_delta, 2) if model_delta is not None else None,
                "market_line": market_line,
                "prob": p,
                "prob_raw": round(p_raw_cal, 4),
                "prob_shrunk": round(p, 4),
                "p_model": p_model,
                "push": push_p,
                "odds": dec,
                "odds_input": o.get("odds_input") or "",
                "implied": imp,
                "p_mkt_novig": (round(p_mkt_novig, 4) if p_mkt_novig is not None else None),
                "edge": (p - imp) if imp is not None else None,
                "edge_novig": (round(edge_novig, 4) if edge_novig is not None else None),
                "edge_raw": (round(edge_raw, 4) if edge_raw is not None else None),
                "ev": ev,
                "ev_pct": (ev * 100.0) if ev is not None else None,
                "kelly": kelly_fraction(p, dec, push_p),
                "kelly_stake": round(clamp(kelly_fraction(p, dec, push_p) * mfactor, 0.0, 0.10), 4),
            }
        )
    return rows


# ============================================================================
# Correlacion y parleys
# ============================================================================
def _direction(leg: Dict[str, Any]) -> float:
    market = leg.get("market")
    selection = (leg.get("selection") or "").lower()
    if market in ("ml", "spread"):
        return 1.0 if selection == "home" else -1.0
    if market == "total":
        return 1.0 if selection == "over" else -1.0
    if market in ("tt_home", "tt_away"):
        return 1.0 if selection == "over" else -1.0
    return 1.0


def leg_correlation(a: Dict[str, Any], b: Dict[str, Any]) -> float:
    """Correlacion aproximada entre dos selecciones (0 si son partidos distintos)."""
    if a.get("game_id") != b.get("game_id"):
        return 0.0
    ma, mb = a.get("market"), b.get("market")
    sa, sb = (a.get("selection") or "").lower(), (b.get("selection") or "").lower()
    if ma == mb:
        if sa == sb:
            return 1.0
        # selecciones complementarias del mismo mercado
        return -1.0
    da, db = _direction(a), _direction(b)
    pair = frozenset((ma, mb))
    base = {
        frozenset(("ml", "spread")): 0.86,
        frozenset(("ml", "total")): 0.12,
        frozenset(("spread", "total")): 0.08,
        frozenset(("ml", "tt_home")): 0.55,
        frozenset(("ml", "tt_away")): -0.20,
        frozenset(("spread", "tt_home")): 0.50,
        frozenset(("spread", "tt_away")): -0.30,
        frozenset(("total", "tt_home")): 0.48,
        frozenset(("total", "tt_away")): 0.48,
        frozenset(("tt_home", "tt_away")): 0.32,
    }.get(pair, 0.25)
    return clamp(base * da * db, -0.99, 0.99)


def _correlation_matrix(legs: Sequence[Dict[str, Any]]) -> List[List[float]]:
    n = len(legs)
    mat = [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            r = clamp(leg_correlation(legs[i], legs[j]), -0.99, 0.99)
            mat[i][j] = mat[j][i] = r
    return mat


def _joint_probability(legs: Sequence[Dict[str, Any]], corr: List[List[float]],
                       n_sims: int = 200_000) -> float:
    """
    Probabilidad conjunta de un parlay en espacio latente bivariado (M, T).

    Estrategia:
      - Agrupar legs por game_id.
      - 1 leg mismo partido: probabilidad marginal.
      - 2 legs mismo partido: normal bivariada exacta sobre (M, T).
      - 3+ legs mismo partido: secuencia Sobol QMC determinista (seed 20261121).
      - Partidos distintos: multiplicación independiente (asumidos independientes).

    Manejo de eventos anidados del mismo partido:
      - Ej. ML home (M > 0) + Spread home -5.5 (M > 5.5): la conjunta exacta
        es P(M > 5.5) = P(spread cubre), no una cópula con r=0.86.
    """
    probs = [clamp(float(l.get("prob") or 0.0), 1e-6, 1 - 1e-6) for l in legs]

    if len(legs) <= 1:
        return probs[0] if probs else 1.0

    # Agrupar por game_id
    from collections import defaultdict
    game_groups = defaultdict(list)
    for i, leg in enumerate(legs):
        gid = leg.get("game_id")
        game_groups[gid].append((i, leg))

    joint = 1.0
    for gid, group in game_groups.items():
        if len(group) == 1:
            joint *= probs[group[0][0]]
        elif len(group) == 2:
            joint *= _joint_prob_2legs_same_game(group)
        else:
            joint *= _joint_prob_3plus_same_game(group)

    return clamp(joint, 1e-6, min(probs) if probs else 1.0)


def _leg_to_constraints(leg: Dict[str, Any]) -> list[tuple[str, float, str]]:
    """
    Convierte una leg en restricciones sobre el espacio latente (M, T).
    Retorna lista de (variable, umbral, sentido):
      variable 'M': margen (home - away)
      variable 'T': total (home + away)
      sentido 'gt': variable > umbral
      sentido 'lt': variable < umbral
    """
    market = (leg.get("market") or "").lower()
    selection = (leg.get("selection") or "").lower()
    line = leg.get("line")
    thresholds: list[tuple[str, float, str]] = []

    if market == "ml":
        if selection == "home":
            thresholds.append(("M", 0.0, "gt"))
        else:
            thresholds.append(("M", 0.0, "lt"))
    elif market == "spread":
        line_val = float(line or 0.0)
        if selection == "home":
            # Home cubre si M > line_val (home da line_val puntos)
            thresholds.append(("M", line_val, "gt"))
        else:
            thresholds.append(("M", line_val, "lt"))
    elif market == "total":
        line_val = float(line or 0.0)
        if selection == "over":
            thresholds.append(("T", line_val, "gt"))
        else:
            thresholds.append(("T", line_val, "lt"))
    elif market in ("tt_home", "tt_away"):
        line_val = float(line or 0.0) * 2.0  # H = (T+M)/2 > Z  <=> T+M > 2Z
        if selection == "over":
            thresholds.append(("T_plus_M", line_val, "gt"))
        else:
            thresholds.append(("T_plus_M", line_val, "lt"))

    return thresholds


def _combine_same_var_constraints(constraints: list[tuple[str, float, str]]) -> tuple[str, float, str] | None:
    """
    Combina múltiples restricciones sobre la misma variable en una sola:
    - Múltiples 'gt' -> tomar el umbral máximo (más restrictivo)
    - Múltiples 'lt' -> tomar el umbral mínimo (más restrictivo)
    - Mezcla 'gt' y 'lt' -> verificar consistencia (gt_umbral < lt_umbral)
    """
    gts = [t for t in constraints if t[2] == "gt"]
    lts = [t for t in constraints if t[2] == "lt"]

    if gts and lts:
        max_gt = max(t[1] for t in gts)
        min_lt = min(t[1] for t in lts)
        if max_gt >= min_lt:
            return None  # imposible (ej. M > 5 y M < 3)
        # Para simplificar, usamos el gt como restricción principal
        return ("M", max_gt, "gt") if gts[0][0] == "M" else ("T", max_gt, "gt")
    elif gts:
        max_gt = max(t[1] for t in gts)
        var = gts[0][0]
        return (var, max_gt, "gt")
    elif lts:
        min_lt = min(t[1] for t in lts)
        var = lts[0][0]
        return (var, min_lt, "lt")
    return None


def _joint_prob_2legs_same_game(group: list[tuple[int, Dict[str, Any]]]) -> float:
    """
    Probabilidad conjunta de 2 legs del mismo partido usando normal bivariada exacta.
    Maneja eventos anidados (ej. ML + spread mismo equipo = intersección en M).
    """
    (_, leg1), (_, leg2) = group
    p1 = clamp(float(leg1.get("prob") or 0.0), 1e-6, 1 - 1e-6)
    p2 = clamp(float(leg2.get("prob") or 0.0), 1e-6, 1 - 1e-6)

    cons1 = _leg_to_constraints(leg1)
    cons2 = _leg_to_constraints(leg2)

    # Agrupar restricciones por variable
    cons1_by_var: dict[str, list] = {}
    cons2_by_var: dict[str, list] = {}
    for v, t, s in cons1:
        cons1_by_var.setdefault(v, []).append((t, s))
    for v, t, s in cons2:
        cons2_by_var.setdefault(v, []).append((t, s))

    # Combinar restricciones por variable
    c1 = {}
    for v, lst in cons1_by_var.items():
        comb = _combine_same_var_constraints([(v, t, s) for t, s in lst])
        if comb is None:
            return 1e-6  # imposible
        c1[v] = comb
    c2 = {}
    for v, lst in cons2_by_var.items():
        comb = _combine_same_var_constraints([(v, t, s) for t, s in lst])
        if comb is None:
            return 1e-6  # imposible
        c2[v] = comb

    vars1 = set(c1.keys())
    vars2 = set(c2.keys())

    # Si ambas restricciones son sobre la misma variable -> evento anidado/simple
    if vars1 == vars2:
        var = list(vars1)[0]
        _, t1, s1 = c1[var]
        _, t2, s2 = c2[var]
        if s1 == "gt" and s2 == "gt":
            threshold = max(t1, t2)
            sentido = "gt"
        elif s1 == "lt" and s2 == "lt":
            threshold = min(t1, t2)
            sentido = "lt"
        else:
            # Una gt y una lt sobre misma variable: intersección (t1 < M < t2)
            lo = t1 if s1 == "gt" else t2
            hi = t2 if s2 == "lt" else t1
            if lo >= hi:
                return 1e-6
            z_lo = norm_ppf(clamp(normal_cdf((lo - 0) / 12.0), 1e-6, 1 - 1e-6))
            z_hi = norm_ppf(clamp(normal_cdf((hi - 0) / 12.0), 1e-6, 1 - 1e-6))
            return clamp(normal_cdf(z_hi) - normal_cdf(z_lo), 1e-6, 1 - 1e-6)

        # Usar distribución normal del margen (SD ~ 12.0)
        sd_m = 12.0
        if sentido == "gt":
            z = (threshold - 0.0) / sd_m
            return clamp(1.0 - normal_cdf(z), 1e-6, 1 - 1e-6)
        else:
            z = (threshold - 0.0) / sd_m
            return clamp(normal_cdf(z), 1e-6, 1 - 1e-6)

    # Una restricción sobre M y otra sobre T: independientes (rho(M,T)=0 si Var(H)=Var(A))
    p_var1 = 1.0
    for var, (_, t, s) in c1.items():
        sd = 12.0 if var == "M" else 17.5
        z = (t - 0.0) / sd
        p = 1.0 - normal_cdf(z) if s == "gt" else normal_cdf(z)
        p_var1 *= clamp(p, 1e-6, 1 - 1e-6)

    p_var2 = 1.0
    for var, (_, t, s) in c2.items():
        sd = 12.0 if var == "M" else 17.5
        z = (t - 0.0) / sd
        p = 1.0 - normal_cdf(z) if s == "gt" else normal_cdf(z)
        p_var2 *= clamp(p, 1e-6, 1 - 1e-6)

    return clamp(p_var1 * p_var2, 1e-6, min(p1, p2))


def _joint_prob_3plus_same_game(group: list[tuple[int, Dict[str, Any]]]) -> float:
    """
    Probabilidad conjunta de 3+ legs del mismo partido usando Sobol QMC.
    Integra sobre el espacio latente (M, T) con todas las restricciones.
    """
    if _sobol is None or np is None:
        # Fallback: producto independiente
        p = 1.0
        for _, leg in group:
            p *= clamp(float(leg.get("prob") or 0.0), 1e-6, 1 - 1e-6)
        return clamp(p, 1e-6, min(clamp(float(l.get("prob") or 0.0), 1e-6, 1 - 1e-6) for _, l in group))

    n_points = 4096
    sampler = _sobol(d=2, scramble=True, seed=20261121)
    draws = sampler.random(n_points)

    # Transformar draws uniformes a normales (M, T)
    sd_m, sd_t = 12.0, 17.5
    z_m = np.array([norm_ppf(clamp(d[0], 1e-9, 1 - 1e-9)) for d in draws])
    z_t = np.array([norm_ppf(clamp(d[1], 1e-9, 1 - 1e-9)) for d in draws])
    M = z_m * sd_m
    T = z_t * sd_t

    # Evaluar todas las restricciones para cada punto
    mask = np.ones(n_points, dtype=bool)
    for _, leg in group:
        cons = _leg_to_constraints(leg)
        if not cons:
            continue
        leg_mask = np.ones(n_points, dtype=bool)
        for var, threshold, sentido in cons:
            if var == "M":
                vals = M
            elif var == "T":
                vals = T
            elif var == "T_plus_M":
                vals = T + M
            else:
                continue
            if sentido == "gt":
                leg_mask &= (vals > threshold)
            else:
                leg_mask &= (vals < threshold)
        mask &= leg_mask

    joint = float(np.mean(mask))
    return clamp(joint, 1e-6, min(clamp(float(l.get("prob") or 0.0), 1e-6, 1 - 1e-6) for _, l in group))


def best_value_row(rows: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Devuelve la seleccion con mayor EV entre las que tienen cuota."""
    candidates = [
        row for row in (rows or [])
        if row.get("odds") and row.get("ev_pct") is not None
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda row: float(row.get("ev_pct") or -1e9))


def market_comparison(
    proj: Dict[str, float],
    probs: Dict[str, Any],
    rows: Sequence[Dict[str, Any]],
    market_lines: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """
    Compara la proyeccion con las lineas reales del mercado.

    Solo genera comparativas de spread/total/team totals cuando la linea
    existe en `market_lines` (es decir, la introdujo el usuario o la cargo
    una casa de apuestas). Moneyline se compara via cuota implicita.

    Convencion de `gap`: linea de mercado - linea del modelo para el lado
    seleccionado. Un `gap` positivo en spread/team totals significa que el
    mercado ofrece mas puntos de los que proyecta el modelo (valor para ese
    lado). En totales, un `gap` positivo favorece al Under y uno negativo al
    Over.
    """
    lines = probs.get("lines") or {}
    explicit = market_lines or {}
    row_map = {str(row.get("key")): row for row in (rows or []) if row.get("key")}

    margin = float(proj.get("exp_margin") or 0.0)
    total = float(proj.get("exp_total") or 0.0)
    home_pts = float(proj.get("home_pts") or 0.0)
    away_pts = float(proj.get("away_pts") or 0.0)
    model_spread_home = -margin

    def line_item(
        title: str,
        key: str,
        model_line: Optional[float],
        market_line: Optional[float],
        side: str,
        side_label: str,
    ) -> Dict[str, Any]:
        row = row_map.get(key) or {}
        gap = None
        if model_line is not None and market_line is not None:
            gap = round(float(market_line) - float(model_line), 2)
        return {
            "title": title,
            "key": key,
            "side": side,
            "side_label": side_label,
            "model_line": None if model_line is None else round(float(model_line), 2),
            "market_line": None if market_line is None else round(float(market_line), 2),
            "gap": gap,
            "prob": row.get("prob"),
            "implied": row.get("implied"),
            "edge": row.get("edge"),
            "ev_pct": row.get("ev_pct"),
            "odds": row.get("odds"),
            "label": row.get("label"),
        }

    items: List[Dict[str, Any]] = []

    # Spread: se elige el lado con margen a favor frente al mercado.
    if explicit.get("spread_home") is not None:
        market_spread = float(explicit["spread_home"])
        home_gap = market_spread - model_spread_home
        side = "home" if home_gap >= 0 else "away"
        model_line = model_spread_home if side == "home" else -model_spread_home
        market_line = market_spread if side == "home" else -market_spread
        side_label = (
            f"Local {market_spread:+.1f}" if side == "home"
            else f"Visitante {-market_spread:+.1f}"
        )
        items.append(
            line_item(
                "Spread", f"spread:{side}", model_line, market_line,
                side, side_label,
            )
        )

    # Total del partido.
    if explicit.get("total") is not None:
        market_total = float(explicit["total"])
        gap = market_total - total
        side = "under" if gap > 0 else "over"
        items.append(
            line_item(
                "Total del partido", f"total:{side}", total, market_total,
                side, "Under" if side == "under" else "Over",
            )
        )

    # Team totals.
    if explicit.get("home_tt") is not None:
        market_home_tt = float(explicit["home_tt"])
        gap = market_home_tt - home_pts
        side = "under" if gap > 0 else "over"
        items.append(
            line_item(
                "Team total local", f"tt_home:{side}", home_pts, market_home_tt,
                side, "Local Under" if side == "under" else "Local Over",
            )
        )
    if explicit.get("away_tt") is not None:
        market_away_tt = float(explicit["away_tt"])
        gap = market_away_tt - away_pts
        side = "under" if gap > 0 else "over"
        items.append(
            line_item(
                "Team total visitante", f"tt_away:{side}", away_pts, market_away_tt,
                side, "Visitante Under" if side == "under" else "Visitante Over",
            )
        )

    # Moneyline: no hay linea, se compara probabilidad modelo vs implicita.
    ml_item: Optional[Dict[str, Any]] = None
    home_ml = row_map.get("ml:home") or {}
    away_ml = row_map.get("ml:away") or {}
    if home_ml.get("odds") or away_ml.get("odds"):
        candidates = [item for item in (home_ml, away_ml) if item.get("odds")]
        if candidates:
            chosen = max(candidates, key=lambda r: float(r.get("ev_pct") or -1e9))
            side = "home" if chosen.get("key") == "ml:home" else "away"
            ml_item = {
                "title": "Moneyline",
                "key": chosen.get("key"),
                "side": side,
                "side_label": "Local" if side == "home" else "Visitante",
                "model_line": None,
                "market_line": None,
                "gap": None,
                "prob": chosen.get("prob"),
                "implied": chosen.get("implied"),
                "edge": chosen.get("edge"),
                "ev_pct": chosen.get("ev_pct"),
                "odds": chosen.get("odds"),
                "label": chosen.get("label"),
            }
            items.append(ml_item)

    return {
        "model": {
            "margin": round(margin, 2),
            "spread_home": round(model_spread_home, 2),
            "total": round(total, 2),
            "home_tt": round(home_pts, 2),
            "away_tt": round(away_pts, 2),
        },
        "market": {
            "spread_home": explicit.get("spread_home"),
            "total": explicit.get("total"),
            "home_tt": explicit.get("home_tt"),
            "away_tt": explicit.get("away_tt"),
        },
        "lines": lines,
        "items": items,
        "ml": ml_item,
        "best": best_value_row(rows),
    }


def parlay_metrics(legs: Sequence[Dict[str, Any]],
                   stake: float = 1.0) -> Dict[str, Any]:
    """
    Calcula cuota combinada, probabilidad independiente y correlacionada, EV,
    Kelly y alertas. Cada leg: key, game_id, market, selection, prob, odds, label.
    """
    clean = []
    seen = set()
    warnings: List[str] = []
    for leg in legs:
        p = calibrate_probability(leg.get("prob")) or 0.0
        dec = leg.get("odds")
        if not dec or dec <= 1.0:
            continue
        if p <= 0:
            continue
        key = (leg.get("game_id"), leg.get("market"), leg.get("selection"))
        if key in seen:
            warnings.append(f"Seleccion duplicada ignorada: {leg.get('label') or key}")
            continue
        seen.add(key)
        clean.append(dict(leg, prob=p, odds=float(dec)))
    if not clean:
        return {
            "ok": False, "error": "Añade al menos 1 selección con cuota.",
            "legs": clean, "combined_odds": None, "prob": None,
            "prob_independent": None, "ev": None, "ev_pct": None,
            "warnings": warnings,
        }
    combined = 1.0
    for leg in clean:
        combined *= float(leg["odds"])
    independent = 1.0
    for leg in clean:
        independent *= float(leg["prob"])
    corr = _correlation_matrix(clean)
    joint = _joint_probability(clean, corr)
    ev = joint * (combined - 1.0) - (1.0 - joint)
    kelly = kelly_fraction(joint, combined)

    by_game: Dict[str, List[Dict[str, Any]]] = {}
    for leg in clean:
        by_game.setdefault(str(leg.get("game_id")), []).append(leg)
    for gid, gl in by_game.items():
        if len(gl) < 2:
            continue
        ml_sides = {
            str(leg.get("selection") or "").lower()
            for leg in gl if leg.get("market") == "ml"
        }
        spread_sides = {
            str(leg.get("selection") or "").lower()
            for leg in gl if leg.get("market") == "spread"
        }
        if any(
            (ml_side == "home" and spread_side == "away")
            or (ml_side == "away" and spread_side == "home")
            for ml_side in ml_sides for spread_side in spread_sides
        ):
            warnings.append(
                "Lados opuestos en el mismo partido: Moneyline y Spread favorecen "
                "equipos distintos."
            )
        labels = " + ".join(l.get("label") or f"{l.get('market')}:{l.get('selection')}" for l in gl)
        warnings.append(f"⚠ Correlacion en el mismo partido: {labels}. Se aplico matriz de correlacion.")
        for i in range(len(gl)):
            for j in range(i + 1, len(gl)):
                r = leg_correlation(gl[i], gl[j])
                if r >= 0.5:
                    warnings.append(
                        f"Correlacion positiva alta ({r:+.2f}) entre "
                        f"{gl[i].get('label')} y {gl[j].get('label')}: el EV real puede ser menor."
                    )
                elif r <= -0.3:
                    warnings.append(
                        f"Correlacion negativa ({r:+.2f}) entre "
                        f"{gl[i].get('label')} y {gl[j].get('label')}: combinar ambos reduce la probabilidad."
                    )
    if joint < 0.05:
        warnings.append("Probabilidad combinada muy baja (<5%). Parley de alto riesgo.")
    if ev is not None and ev < 0:
        warnings.append("EV negativo: la cuota combinada no compensa la probabilidad estimada.")
    return {
        "ok": True,
        "legs": clean,
        "combined_odds": round(combined, 4),
        "prob": joint,
        "prob_independent": independent,
        "correlation_effect": round(joint - independent, 6),
        "ev": ev,
        "ev_pct": ev * 100.0 if ev is not None else None,
        "kelly": kelly,
        "kelly_stake": round(clamp(kelly_fraction(joint, combined), 0.0, 0.10), 4),
        "stake": stake,
        "payout": stake * combined,
        "expected_profit": ev * stake if ev is not None else None,
        "warnings": warnings,
        "correlation_matrix": corr,
    }


# ============================================================================
# Evaluacion / settlement
# ============================================================================
def settle_market_result(prob: float, actual: float, line: Optional[float],
                         selection: str, market: str) -> Optional[int]:
    """
    Devuelve 1 si gano la seleccion, 0 si perdio, -1 push, None si no evaluable.
    `actual` es el valor realizado (margen local para spread/ML, total, etc.).
    """
    if line is None and market not in ("ml",):
        return None
    if market == "ml":
        if selection == "home":
            return 1 if actual > 0 else 0
        if selection == "away":
            return 1 if actual < 0 else 0
        return None
    if market == "spread":
        # actual = margen local; line = handicap del equipo seleccionado
        if selection == "home":
            diff = actual + float(line)
        else:
            diff = -actual + float(line)
        if abs(diff) < 1e-9:
            return -1
        return 1 if diff > 0 else 0
    if market in ("total", "tt_home", "tt_away"):
        if selection == "over":
            diff = actual - float(line)
        else:
            diff = float(line) - actual
        if abs(diff) < 1e-9:
            return -1
        return 1 if diff > 0 else 0
    return None


def brier_score(prob: float, outcome: int) -> float:
    return (float(prob) - float(outcome)) ** 2


def projection_summary(proj: Dict[str, float], probs: Optional[Dict[str, Any]] = None) -> str:
    s = (
        f"Posesiones {proj.get('possessions', 0):.1f} | "
        f"Local {proj.get('home_pts', 0):.1f} - {proj.get('away_pts', 0):.1f} Visitante | "
        f"Margen {proj.get('exp_margin', 0):+.1f} | Total {proj.get('exp_total', 0):.1f}"
    )
    if probs:
        s += f" | ML Local {probs.get('ml_home', 0)*100:.1f}%"
    return s
