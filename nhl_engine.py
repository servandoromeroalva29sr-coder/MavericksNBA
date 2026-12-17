# -*- coding: utf-8 -*-
"""Motor cuantitativo NHL v1.3: goles esperados + Poisson/Dixon-Coles.

Solo mercados de equipo (sin player props). Capas del modelo:

1. Base GF/GA por partido vs media de liga, ventaja de local.
2. Proxies avanzados desde stats ESPN de temporada (SOG, shotsAgainst,
   save%, shooting%, PP goals, PIM): Corsi/Fenwick proxy (SOG +
   bloqueos estimados), PDO = shooting%*100 + save%*100, PP%/PK%
   estimados (ESPN no publica oportunidades ni bloqueos de temporada),
   xG proxy = GF ajustado por volumen SOG y peso de PP. Todo marcado
   con metrics_source="proxy" (o la que traiga la fila: "external" si
   en el futuro se importa una fuente real tipo MoneyPuck/NST).
3. Shrinkage bayesiano a la media de liga según gp (muestras cortas
   regresan más) y regresión extra del ataque si el PDO es extremo.
4. Especiales PP/PK, descanso/back-to-back/3-en-4 y lesiones (conteo
   por posición, sin inventar roles que ESPN no publica).
5. Portero: GSAx proxy = (save% - .905) * SOG en contra esperados;
   goalie_delta = -GSAx acotado, aplicado aditivo a los goles del rival
   (si el portero no está confirmado, delta se encoge 50% por
   incertidumbre).
6. Regulación 60 min Poisson con corrección Dixon-Coles low-score
   (rho=-0.08). OT/SO explícito: del empate de regulación, la fracción
   OT_DECISION_SHARE se decide con gol en OT (cuenta para Total
   completo) y el resto en shootout (decide ML/Puck Line por 1 gol
   pero NO suma gol al Total). ML 2 vías reparte el empate 54/46
   (ajustado por diferencia esperada); ML 3 vías = probs de regulación.
7. Cuotas: EV vs cuota ofrecida + no-vig por mercado (implied
   normalizado del par) expuesto como no_vig_prob/ev_basis; sin cuota
   ev_pct=None siempre. Antigüedad de cuota la marca el llamador
   (odds_stale si age > umbral).
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from model_engine import ev_per_unit

MODEL_VERSION = "nhl-poisson-v1.3"
LEAGUE_AVG_GOALS = 3.0
LEAGUE_SAVE_PCT = 0.905
LEAGUE_SOG_PG = 29.0
LEAGUE_PP_GOALS_PG = 0.72
LEAGUE_PP_PCT = 0.22
LEAGUE_PK_PCT = 0.78
HOME_GOALS_EDGE = 1.05
MAX_GOALS = 20
DC_RHO = -0.08
OT_HOME_BASE = 0.54
OT_DECISION_SHARE = 0.62  # fracción de empates decididos en OT (gol) vs SO (sin gol)
BLOCKED_RATIO = 0.45  # bloqueos estimados / SOG cuando ESPN no los publica


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def poisson_pmf(k: int, lam: float) -> float:
    if lam <= 0:
        return 1.0 if k == 0 else 0.0
    p = math.exp(-lam)
    for i in range(1, k + 1):
        p *= lam / i
    return p


def _f(stats: Dict[str, Any], key: str, default: Optional[float] = None) -> Optional[float]:
    v = (stats or {}).get(key)
    if v is None:
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _norm_pct(v: Optional[float]) -> Optional[float]:
    if v is None:
        return None
    return v / 100.0 if v > 1.5 else v


def team_metrics_profile(stats: Dict[str, Any], advanced: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Proxies avanzados por equipo desde stats base (tolerante a faltantes).

    fórmulas (documentadas):
    - fenwick_pg = SOG/60 (pg); corsi_pg = SOG + bloqueos (estimados
      como BLOCKED_RATIO * SOG si no hay dato real de bloqueos).
    - corsi_pct = corsi_for / (corsi_for + corsi_against) con
      corsi_against = SOGA * (1+BLOCKED_RATIO).
    - pdo = shooting%*100 + save%*100 (100 = neutro).
    - pp_pct ≈ LEAGUE_PP_PCT * (pp_goals_pg / LEAGUE_PP_GOALS_PG) acotado.
    - pk_pct ≈ LEAGUE_PK_PCT + (save% - liga) * 1.2 acotado (proxy débil:
      sin datos de PK de ESPN, se apoya en el save% del equipo).
    - xgf_proxy = GF * (0.75 + 0.25*SOG/LEAGUE_SOG) * (0.94 + 0.27*pp_pct);
      xga_proxy simétrico con SOGA y (1-pk_pct) en vez de pp_pct.
    """
    stats = stats or {}
    gp = _f(stats, "gp", 0.0) or 0.0
    gf = _f(stats, "goals_for_pg", LEAGUE_AVG_GOALS)
    ga = _f(stats, "goals_against_pg", LEAGUE_AVG_GOALS)
    sv = _norm_pct(_f(stats, "save_pct", LEAGUE_SAVE_PCT))
    sog = _f(stats, "sog_pg", _f(stats, "shots_for_pg"))
    if sog is None:
        # Sin dato de volumen: neutro de liga (no escalar por GF para no
        # amplificar en círculo el término xG).
        sog = LEAGUE_SOG_PG
    sog_against = _f(stats, "shots_against_pg")
    if sog_against is None:
        sog_against = LEAGUE_SOG_PG
    blocked = _f(stats, "blocked_pg")
    blocked_est = blocked if blocked is not None else BLOCKED_RATIO * sog
    blocked_against_est = BLOCKED_RATIO * sog_against
    corsi_pg = sog + blocked_est
    corsi_against_pg = sog_against + blocked_against_est
    cf_pct = corsi_pg / (corsi_pg + corsi_against_pg) if (corsi_pg + corsi_against_pg) > 0 else 0.5
    shooting = _norm_pct(_f(stats, "shooting_pct"))
    if shooting is None and sog:
        shooting = gf / sog
    pdo = (shooting * 100.0 + sv * 100.0) if (shooting is not None and sv is not None) else None
    pp_goals_pg = _f(stats, "pp_goals_pg")
    if pp_goals_pg is None:
        pp_goals_pg = LEAGUE_PP_GOALS_PG * (gf / LEAGUE_AVG_GOALS if LEAGUE_AVG_GOALS else 1.0)
    pp_pct = _clamp(LEAGUE_PP_PCT * (pp_goals_pg / LEAGUE_PP_GOALS_PG), 0.08, 0.35) if LEAGUE_PP_GOALS_PG else LEAGUE_PP_PCT
    pk_pct = _clamp(LEAGUE_PK_PCT + (sv - LEAGUE_SAVE_PCT) * 1.2, 0.70, 0.88) if sv is not None else LEAGUE_PK_PCT
    xgf = gf * (0.75 + 0.25 * (sog / LEAGUE_SOG_PG)) * (0.94 + 0.27 * pp_pct)
    xga = ga * (0.75 + 0.25 * (sog_against / LEAGUE_SOG_PG)) * (0.94 + 0.27 * (1.0 - pk_pct))
    profile_source = str(stats.get("metrics_source") or "proxy")
    fenwick_pct = sog / (sog + sog_against) if (sog + sog_against) > 0 else 0.5
    hdcf_pct = None
    if advanced:
        # Fuente externa real (MoneyPuck/NST/custom): pisa los proxies campo a campo.
        def _adv(key):
            v = advanced.get(key)
            try:
                return float(v) if v is not None else None
            except (TypeError, ValueError):
                return None

        if _adv("xgf_pg") is not None:
            xgf = _adv("xgf_pg")
        if _adv("xga_pg") is not None:
            xga = _adv("xga_pg")
        if _adv("corsi_pct") is not None:
            cf_pct = _norm_pct(_adv("corsi_pct"))
        if _adv("fenwick_pct") is not None:
            fenwick_pct = _norm_pct(_adv("fenwick_pct"))
        if _adv("hdcf_pct") is not None:
            hdcf_pct = _norm_pct(_adv("hdcf_pct"))
        if _adv("pdo") is not None:
            pdo = _adv("pdo")
        if _adv("pp_pct") is not None:
            pp_pct = _norm_pct(_adv("pp_pct"))
        if _adv("pk_pct") is not None:
            pk_pct = _norm_pct(_adv("pk_pct"))
        profile_source = "external"
    return {
        "gp": gp, "gf_pg": gf, "ga_pg": ga, "save_pct": sv,
        "sog_pg": sog, "shots_against_pg": sog_against,
        "corsi_pg": corsi_pg, "fenwick_pg": sog,
        "corsi_pct": cf_pct,
        "pdo": pdo, "shooting_pct": shooting,
        "pp_pct": pp_pct, "pk_pct": pk_pct,
        "pp_goals_pg": pp_goals_pg,
        "pim_pg": _f(stats, "pim_pg", 9.0),
        "xgf_proxy": xgf, "xga_proxy": xga,
        "fenwick_pct": fenwick_pct, "hdcf_pct": hdcf_pct,
        "source": profile_source,
    }


def goalie_assessment(goalie: Optional[Dict[str, Any]], team_stats: Dict[str, Any]) -> Dict[str, Any]:
    """GSAx proxy y delta de goles del portero rival.

    gsax_proxy (goles evitados/partido vs portero medio) =
    (save% - .905) * SOG en contra esperados del equipo.
    goalie_delta = -gsax acotado a [-0.45, +0.45] (negativo = concede
    menos). Sin confirmación de titular, el delta se encoge 50%.
    """
    save_pct = None
    confirmed = False
    if goalie:
        save_pct = _norm_pct(_f(goalie, "save_pct"))
        confirmed = bool(goalie.get("confirmed"))
        # GSAx real de fuente externa (inyectado por el llamador): manda sobre el proxy.
        _real_gsax = goalie.get("gsax_proxy")
        if _real_gsax is not None:
            try:
                gsax_real = _clamp(float(_real_gsax), -0.6, 0.6)
                delta_real = _clamp(-gsax_real, -0.45, 0.45)
                if not confirmed:
                    delta_real *= 0.5
                return {"gsax_proxy": gsax_real, "goalie_delta": delta_real,
                        "save_pct": save_pct, "confirmed": confirmed,
                        "expected_sa": _f(team_stats or {}, "shots_against_pg", LEAGUE_SOG_PG) or LEAGUE_SOG_PG}
            except (TypeError, ValueError):
                pass
    if save_pct is None:
        save_pct = _norm_pct(_f(team_stats or {}, "save_pct"))
    if save_pct is None:
        return {"gsax_proxy": 0.0, "goalie_delta": 0.0, "save_pct": None,
                "confirmed": confirmed, "expected_sa": LEAGUE_SOG_PG}
    expected_sa = _f(team_stats or {}, "shots_against_pg", LEAGUE_SOG_PG) or LEAGUE_SOG_PG
    gsax = _clamp((save_pct - LEAGUE_SAVE_PCT) * expected_sa, -0.6, 0.6)
    delta = _clamp(-gsax, -0.45, 0.45)
    if goalie is not None and not confirmed:
        delta *= 0.5
    return {"gsax_proxy": gsax, "goalie_delta": delta, "save_pct": save_pct,
            "confirmed": confirmed, "expected_sa": expected_sa}


def _rest_factors(rest_days: Optional[int], games_last4: Optional[int]) -> (float, float):
    """(factor ataque propio, factor ataque rival) por calendario."""
    att, opp_att = 1.0, 1.0
    if rest_days is not None:
        if rest_days <= 1:  # back-to-back
            att *= 0.96
            opp_att *= 1.03
        elif rest_days >= 3:
            att *= 1.015
            opp_att *= 0.99
    if games_last4 is not None and games_last4 >= 3:  # 3-en-4 noches
        att *= 0.95
        opp_att *= 1.04
    return att, opp_att


def _injury_factors(records: Optional[List[Dict[str, Any]]]) -> (float, float):
    """(factor ataque propio, factor ataque rival) por bajas.

    Proxy documentado sin roles top-6/top-4 (ESPN no los publica):
    cada forward OUT -0.8% ataque, cada defensa OUT +0.6% al ataque
    rival, portero OUT +4% al ataque rival; topes [0.92, 1.0]/[1.0, 1.08].
    """
    if not records:
        return 1.0, 1.0
    forwards = defs = goalies = 0
    for rec in records:
        if not isinstance(rec, dict):
            continue
        if str(rec.get("status") or "").lower() not in ("out", "injured", "ir", ""):
            continue
        pos = str(rec.get("position") or "").upper()
        if rec.get("is_goalie") or pos == "G":
            goalies += 1
        elif pos in ("D", "LD", "RD"):
            defs += 1
        elif pos:
            forwards += 1
    att = _clamp(1.0 - 0.008 * forwards - 0.01 * goalies, 0.92, 1.0)
    opp_att = _clamp(1.0 + 0.006 * defs + 0.04 * goalies, 1.0, 1.08)
    return att, opp_att


def expected_goals(
    home_stats: Dict[str, Any],
    away_stats: Dict[str, Any],
    home_goalie: Optional[Dict[str, Any]] = None,
    away_goalie: Optional[Dict[str, Any]] = None,
    home_rest_days: Optional[int] = None,
    away_rest_days: Optional[int] = None,
    league_avg: float = LEAGUE_AVG_GOALS,
    home_injuries: Optional[List[Dict[str, Any]]] = None,
    away_injuries: Optional[List[Dict[str, Any]]] = None,
    home_games_last4: Optional[int] = None,
    away_games_last4: Optional[int] = None,
    advanced_home: Optional[Dict[str, Any]] = None,
    advanced_away: Optional[Dict[str, Any]] = None,
) -> Dict[str, float]:
    home_stats = home_stats or {}
    away_stats = away_stats or {}
    hp = team_metrics_profile(home_stats, advanced_home)
    ap = team_metrics_profile(away_stats, advanced_away)

    def _pdo_shrink(gf: float, pdo: Optional[float]) -> float:
        if pdo is None:
            return gf
        return gf * _clamp(1.0 - (pdo - 100.0) * 0.004, 0.85, 1.08)

    gf_home = _pdo_shrink(hp["gf_pg"], hp["pdo"])
    gf_away = _pdo_shrink(ap["gf_pg"], ap["pdo"])
    raw_home = league_avg * (gf_home / league_avg) * (ap["ga_pg"] / league_avg) * HOME_GOALS_EDGE
    raw_away = league_avg * (gf_away / league_avg) * (hp["ga_pg"] / league_avg)
    xg_home = league_avg * (hp["xgf_proxy"] / league_avg) * (ap["xga_proxy"] / league_avg) * HOME_GOALS_EDGE
    xg_away = league_avg * (ap["xgf_proxy"] / league_avg) * (hp["xga_proxy"] / league_avg)
    lam_home = 0.55 * raw_home + 0.45 * xg_home
    lam_away = 0.55 * raw_away + 0.45 * xg_away

    # Especiales PP/PK (factores acotados, normalizados a la media de liga).
    def _special(pp_team: float, pk_opp: float) -> float:
        return _clamp(1.0 + 0.25 * (pp_team - LEAGUE_PP_PCT) + 0.25 * ((1.0 - pk_opp) - (1.0 - LEAGUE_PK_PCT)), 0.90, 1.12)

    lam_home *= _special(hp["pp_pct"], ap["pk_pct"])
    lam_away *= _special(ap["pp_pct"], hp["pk_pct"])

    # Calendario + lesiones.
    h_att, h_opp = _rest_factors(home_rest_days, home_games_last4)
    a_att, a_opp = _rest_factors(away_rest_days, away_games_last4)
    lam_home *= h_att * a_opp
    lam_away *= a_att * h_opp
    h_iatt, h_iopp = _injury_factors(home_injuries)
    a_iatt, a_iopp = _injury_factors(away_injuries)
    lam_home *= h_iatt * a_iopp
    lam_away *= a_iatt * h_iopp

    # Shrinkage bayesiano a la media según gp (muestra corta -> más peso a la liga).
    min_gp = min(hp["gp"] or 0.0, ap["gp"] or 0.0)
    w = _clamp(12.0 / (min_gp + 12.0), 0.12, 0.35) if min_gp > 0 else 0.25
    lam_home = (1.0 - w) * lam_home + w * league_avg
    lam_away = (1.0 - w) * lam_away + w * league_avg

    before_home, before_away = lam_home, lam_away

    home_g = goalie_assessment(home_goalie, home_stats)
    away_g = goalie_assessment(away_goalie, away_stats)
    lam_home = _clamp(lam_home + away_g["goalie_delta"], 0.4, 7.5)
    lam_away = _clamp(lam_away + home_g["goalie_delta"], 0.4, 7.5)

    return {
        "exp_home_goals": lam_home,
        "exp_away_goals": lam_away,
        "lambda_before_goalie_home": before_home,
        "lambda_before_goalie_away": before_away,
        "goalie_delta_home": home_g["goalie_delta"],
        "goalie_delta_away": away_g["goalie_delta"],
        "gsax_home": home_g["gsax_proxy"],
        "gsax_away": away_g["gsax_proxy"],
        "metrics_home": hp,
        "metrics_away": ap,
        "metrics_source": "external" if "external" in (hp["source"], ap["source"]) else (hp["source"] if hp["source"] == ap["source"] else "proxy"),
        "shrinkage_weight": w,
    }


def _dc_tau(hg: int, ag: int, lam_h: float, lam_a: float, rho: float = DC_RHO) -> float:
    if hg == 0 and ag == 0:
        return max(0.05, 1.0 - lam_h * lam_a * rho)
    if hg == 0 and ag == 1:
        return max(0.05, 1.0 + lam_h * rho)
    if hg == 1 and ag == 0:
        return max(0.05, 1.0 + lam_a * rho)
    if hg == 1 and ag == 1:
        return max(0.05, 1.0 - rho)
    if hg == 2 and ag == 2 and lam_h > 0 and lam_a > 0:
        return max(0.05, 1.0 + rho / (lam_h * lam_a))
    return 1.0


def outcome_distribution(exp_home: float, exp_away: float,
                         ot_home_base: float = OT_HOME_BASE,
                         ot_decision_share: float = OT_DECISION_SHARE) -> Dict[str, Any]:
    """Regulación (60') + OT/SO explícito con Dixon-Coles.

    Del empate de regulación: fracción `ot_decision_share` se resuelve
    en OT con gol (cuenta en Total completo y en goles finales); el
    resto va a shootout (decide ML/Puck Line por 1 gol, NO suma gol).
    """
    ot_home = _clamp(ot_home_base + (exp_home - exp_away) * 0.03, 0.40, 0.60)
    reg_home = reg_draw = reg_away = 0.0
    reg_total_mass = 0.0
    final_diff: Dict[int, float] = {}
    final_total: Dict[int, float] = {}
    reg_total: Dict[int, float] = {}
    home_goals_final: Dict[int, float] = {}
    away_goals_final: Dict[int, float] = {}
    home_goals_reg: Dict[int, float] = {}
    away_goals_reg: Dict[int, float] = {}

    def _add(dist: Dict[int, float], key: int, p: float) -> None:
        dist[key] = dist.get(key, 0.0) + p

    for hg in range(MAX_GOALS + 1):
        p_hg = poisson_pmf(hg, exp_home)
        if p_hg <= 0:
            continue
        for ag in range(MAX_GOALS + 1):
            p = p_hg * poisson_pmf(ag, exp_away) * _dc_tau(hg, ag, exp_home, exp_away)
            if p <= 0:
                continue
            reg_total_mass += p
            if hg > ag:
                reg_home += p
            elif hg == ag:
                reg_draw += p
            else:
                reg_away += p
            _add(reg_total, hg + ag, p)
            _add(home_goals_reg, hg, p)
            _add(away_goals_reg, ag, p)
            if hg != ag:
                branches = [(hg, ag, hg - ag, 1.0)]
            else:
                branches = [
                    (hg + 1, ag, 1, ot_home * ot_decision_share),
                    (hg, ag + 1, -1, (1.0 - ot_home) * ot_decision_share),
                    (hg, ag, 1, ot_home * (1.0 - ot_decision_share)),
                    (hg, ag, -1, (1.0 - ot_home) * (1.0 - ot_decision_share)),
                ]
            for fhg, fag, fdiff, w in branches:
                pw = p * w
                _add(final_diff, fdiff, pw)
                _add(final_total, fhg + fag, pw)
                _add(home_goals_final, fhg, pw)
                _add(away_goals_final, fag, pw)

    if reg_total_mass > 0:
        scale = 1.0 / reg_total_mass
        reg_home *= scale
        reg_draw *= scale
        reg_away *= scale
        for dist in (final_diff, final_total, reg_total, home_goals_final,
                     away_goals_final, home_goals_reg, away_goals_reg):
            for key in list(dist):
                dist[key] *= scale

    return {
        "reg_home": reg_home, "reg_draw": reg_draw, "reg_away": reg_away,
        "ot_home_prob": ot_home,
        "ot_decision_share": ot_decision_share,
        "ml_home": sum(p for d, p in final_diff.items() if d > 0),
        "ml_away": sum(p for d, p in final_diff.items() if d < 0),
        "final_diff": final_diff, "final_total": final_total, "reg_total": reg_total,
        "home_goals_final": home_goals_final, "away_goals_final": away_goals_final,
        "home_goals_reg": home_goals_reg, "away_goals_reg": away_goals_reg,
    }


def _prob_over(dist: Dict[int, float], line: float) -> (float, float, float):
    over = sum(p for v, p in dist.items() if v > line)
    under = sum(p for v, p in dist.items() if v < line)
    push = sum(p for v, p in dist.items() if v == line)
    return over, under, push


def _prob_spread_home(dist_diff: Dict[int, float], spread_home_line: float) -> (float, float, float):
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


def _implied(odds: Optional[float]) -> Optional[float]:
    if odds is None:
        return None
    try:
        o = float(odds)
    except (TypeError, ValueError):
        return None
    if o <= 1.0:
        return None
    return 1.0 / o


def _no_vig_pair(prob_a: Optional[float], prob_b: Optional[float]) -> (Optional[float], Optional[float]):
    if prob_a is None or prob_b is None:
        return None, None
    total = prob_a + prob_b
    if total <= 0:
        return None, None
    return prob_a / total, prob_b / total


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
    home_injuries: Optional[List[Dict[str, Any]]] = None,
    away_injuries: Optional[List[Dict[str, Any]]] = None,
    home_games_last4: Optional[int] = None,
    away_games_last4: Optional[int] = None,
    advanced_home: Optional[Dict[str, Any]] = None,
    advanced_away: Optional[Dict[str, Any]] = None,
    odds_timestamp: Optional[str] = None,
    odds_age_min: Optional[float] = None,
    odds_stale_minutes: float = 120.0,
) -> Dict[str, Any]:
    """Análisis NHL v1.3 completo (función pura, sin BD/red).

    lines: {"spread_home", "total", "home_tt", "away_tt"} de mercado si
    existen; si faltan se derivan del modelo (market_line=False).
    odds: {"ml:home", "ml:away", "spread:home", ..., "total:over", ...}.
    odds_age_min/odds_stale_minutes: antigüedad de la cuota para marcar
    odds_stale por mercado (sin timestamp y > umbral -> stale si hay edad).
    """
    lines = dict(lines or {})
    odds = dict(odds or {})
    exp = expected_goals(
        home_stats, away_stats,
        home_goalie=home_goalie, away_goalie=away_goalie,
        home_rest_days=home_rest_days, away_rest_days=away_rest_days,
        home_injuries=home_injuries, away_injuries=away_injuries,
        home_games_last4=home_games_last4, away_games_last4=away_games_last4,
        advanced_home=advanced_home, advanced_away=advanced_away,
    )
    exp_home = exp["exp_home_goals"]
    exp_away = exp["exp_away_goals"]
    exp_total_60 = exp_home + exp_away
    exp_diff = exp_home - exp_away
    dist = outcome_distribution(exp_home, exp_away)
    exp_total_full = exp_total_60 + dist["reg_draw"] * dist["ot_decision_share"]

    market_lines_present = {
        "spread_home": lines.get("spread_home") is not None,
        "total": lines.get("total") is not None,
        "home_tt": lines.get("home_tt") is not None,
        "away_tt": lines.get("away_tt") is not None,
    }
    spread_home = float(lines["spread_home"]) if market_lines_present["spread_home"] else (-1.5 if exp_diff >= 0 else 1.5)
    total_line = float(lines["total"]) if market_lines_present["total"] else _default_total_line(exp_total_full)
    home_tt_line = float(lines["home_tt"]) if lines.get("home_tt") is not None else _default_tt_line(exp_home)
    away_tt_line = float(lines["away_tt"]) if lines.get("away_tt") is not None else _default_tt_line(exp_away)

    puck_home, puck_away, puck_push = _prob_spread_home(dist["final_diff"], spread_home)
    over60, under60, push60 = _prob_over(dist["reg_total"], total_line)
    over_full, under_full, push_full = _prob_over(dist["final_total"], total_line)
    htt_over, htt_under, htt_push = _prob_over(dist["home_goals_final"], home_tt_line)
    att_over, att_under, att_push = _prob_over(dist["away_goals_final"], away_tt_line)

    odds_stale = bool(
        odds_age_min is not None and float(odds_age_min) > float(odds_stale_minutes)
    )

    # No-vig por par de mercado (implied normalizado).
    def _pair(key_a: str, key_b: str) -> (Optional[float], Optional[float]):
        return _no_vig_pair(_implied(odds.get(key_a)), _implied(odds.get(key_b)))

    nv = {
        "ml:home": _pair("ml:home", "ml:away")[0],
        "ml:away": _pair("ml:home", "ml:away")[1],
        "spread:home": _pair("spread:home", "spread:away")[0],
        "spread:away": _pair("spread:home", "spread:away")[1],
        "total:over": _pair("total:over", "total:under")[0],
        "total:under": _pair("total:over", "total:under")[1],
        "tt_home:over": _pair("tt_home:over", "tt_home:under")[0],
        "tt_home:under": _pair("tt_home:over", "tt_home:under")[1],
        "tt_away:over": _pair("tt_away:over", "tt_away:under")[0],
        "tt_away:under": _pair("tt_away:over", "tt_away:under")[1],
    }

    def _row(market, selection, label, prob, odds_key, line, push=0.0):
        o = odds.get(odds_key)
        return {
            "key": f"{market}:{selection}", "market": market, "selection": selection,
            "label": label, "prob": prob, "odds": round(float(o), 2) if o is not None else None,
            "ev_pct": _ev_pct(prob, o, push), "line": line,
            "market_line": bool(market_lines_present.get("spread_home") if market in ("ml", "puck_line")
                                else market_lines_present.get("total") if market == "total"
                                else market_lines_present.get("home_tt") if market == "tt_home"
                                else market_lines_present.get("away_tt") if market == "tt_away" else False),
            "push": push,
            "implied_prob": _implied(o),
            "no_vig_prob": nv.get(odds_key),
            "ev_basis": "offered" if o else None,
            "odds_stale": odds_stale if o else False,
            "odds_timestamp": odds_timestamp,
        }

    markets: List[Dict[str, Any]] = [
        _row("ml", "home", f"{home_abbr} Moneyline", dist["ml_home"], "ml:home", None),
        _row("ml", "away", f"{away_abbr} Moneyline", dist["ml_away"], "ml:away", None),
        _row("puck_line", "home", f"{home_abbr} Puck Line {spread_home:+.1f}", puck_home, "spread:home", spread_home, puck_push),
        _row("puck_line", "away", f"{away_abbr} Puck Line {-spread_home:+.1f}", puck_away, "spread:away", -spread_home, puck_push),
        _row("total", "over", f"Over {total_line:g}", over_full, "total:over", total_line, push_full),
        _row("total", "under", f"Under {total_line:g}", under_full, "total:under", total_line, push_full),
        _row("tt_home", "over", f"{home_abbr} Team Total Over {home_tt_line:g}", htt_over, "tt_home:over", home_tt_line, htt_push),
        _row("tt_home", "under", f"{home_abbr} Team Total Under {home_tt_line:g}", htt_under, "tt_home:under", home_tt_line, htt_push),
        _row("tt_away", "over", f"{away_abbr} Team Total Over {away_tt_line:g}", att_over, "tt_away:over", away_tt_line, att_push),
        _row("tt_away", "under", f"{away_abbr} Team Total Under {away_tt_line:g}", att_under, "tt_away:under", away_tt_line, att_push),
    ]

    def _has_complete_pair(row: Dict[str, Any]) -> bool:
        opposite = {"home": "away", "away": "home", "over": "under", "under": "over"}.get(
            str(row.get("selection") or "")
        )
        if opposite is None:
            return False
        for other in markets:
            if other["market"] != row["market"] or other["selection"] != opposite:
                continue
            try:
                if float(other.get("odds")) <= 1.0 or float(row.get("odds")) <= 1.0:
                    continue
            except (TypeError, ValueError):
                continue
            if row["market"] == "ml":
                return True
            try:
                if row["market"] == "puck_line":
                    if abs(float(row["line"]) + float(other["line"])) < 1e-6:
                        return True
                elif abs(float(row["line"]) - float(other["line"])) < 1e-6:
                    return True
            except (TypeError, ValueError):
                continue
        return False

    def _eligible(row: Dict[str, Any]) -> bool:
        try:
            if float(row.get("odds")) <= 1.0 or float(row.get("ev_pct")) <= 0.0:
                return False
        except (TypeError, ValueError):
            return False
        if row.get("odds_stale") or not row.get("market_line"):
            return False
        if not _has_complete_pair(row):
            return False
        opposite = {"home": "away", "away": "home", "over": "under", "under": "over"}.get(
            str(row.get("selection") or "")
        )
        other = next(
            (
                item for item in markets
                if item["market"] == row["market"] and item["selection"] == opposite
                and _has_complete_pair(item)
                and (row["market"] == "ml" or (
                    row["market"] == "puck_line"
                    and abs(float(row["line"]) + float(item["line"])) < 1e-6
                    or row["market"] != "puck_line"
                    and abs(float(row["line"]) - float(item["line"])) < 1e-6
                ))
            ),
            None,
        )
        if other is None:
            return False
        implied = 1.0 / float(row["odds"])
        other_implied = 1.0 / float(other["odds"])
        return float(row.get("prob") or 0.0) > implied / (implied + other_implied)

    def _best(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        eligible_rows = [row for row in rows if _eligible(row)]
        if not eligible_rows:
            return None
        return max(eligible_rows, key=lambda row: (float(row["ev_pct"]), float(row.get("prob") or 0.0)))

    total_rows = [m for m in markets if m["market"] == "total"]
    total_pick = _best(total_rows)
    if total_pick is None:
        total_pick = max(total_rows, key=lambda row: float(row.get("prob") or 0.0), default=None)
        if total_pick is not None:
            total_pick = {**total_pick, "informational": True}
            total_pick["pick_status"] = (
                "Total obligatorio · Cuota/EV pendiente"
                if total_pick.get("odds") is None
                else "Total obligatorio · Informativo (-EV)"
            )
    side_rows = [
        m for m in markets
        if m["market"] in ("ml", "puck_line", "tt_home", "tt_away")
        and 0.0 < float(m.get("prob") or 0.0) < 1.0
    ]
    side_pick = _best(side_rows)
    if side_pick is None:
        side_pick = max(side_rows, key=lambda row: float(row.get("prob") or 0.0), default=None)
        if side_pick is not None:
            side_pick = {**side_pick, "informational": True}
            side_pick["pick_status"] = (
                "Secundario · Cuota/EV pendiente"
                if side_pick.get("odds") is None
                else "Secundario · Informativo (-EV)"
            )
    two_picks: List[Dict[str, Any]] = []
    for pick_row in ((total_pick, side_pick) if total_pick is not None else ()):
        if pick_row is None:
            continue
        two_picks.append({
            "market": pick_row["market"], "selection": pick_row["selection"],
            "label": pick_row["label"], "prob": pick_row["prob"],
            "odds": pick_row["odds"], "line": pick_row["line"],
            "ev_pct": pick_row["ev_pct"], "market_line": pick_row["market_line"],
            "no_vig_prob": pick_row.get("no_vig_prob"),
            "ev_basis": pick_row.get("ev_basis"),
            "odds_stale": bool(pick_row.get("odds_stale")),
            "informational": bool(pick_row.get("informational")),
            "pick_status": pick_row.get("pick_status"),
            "odds_pending": pick_row.get("odds") is None,
            "ev_pending": pick_row.get("ev_pct") is None,
        })

    probabilities = {
        "reg_home_win": dist["reg_home"], "reg_draw": dist["reg_draw"], "reg_away_win": dist["reg_away"],
        "p_home_reg": dist["reg_home"], "p_draw_reg": dist["reg_draw"], "p_away_reg": dist["reg_away"],
        "ml_home": dist["ml_home"], "ml_away": dist["ml_away"],
        "p_home_2way": dist["ml_home"], "p_away_2way": dist["ml_away"],
        "puck_home": puck_home, "puck_away": puck_away, "puck_push": puck_push,
        "over": over_full, "under": under_full, "total_push": push_full,
        "over_60": over60, "under_60": under60, "push_60": push60,
        "over_full": over_full, "under_full": under_full, "push_full": push_full,
        "total_60": exp_total_60, "total_full": exp_total_full,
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
    settlement = {
        "total_includes_ot": True,
        "ml_2way_includes_ot_so": True,
        "ml_3way_regulation_only": True,
        "total_60_excludes_ot_so": True,
        "total_full_includes_ot_goal_not_so": True,
        "ot_home_prob": dist["ot_home_prob"],
        "ot_decision_share": dist["ot_decision_share"],
    }
    return {
        "sport": "NHL",
        "model_version": MODEL_VERSION,
        "projection": {
            "exp_home_goals": exp_home, "exp_away_goals": exp_away,
            "exp_total": exp_total_full, "exp_total_60": exp_total_60,
            "exp_total_full": exp_total_full, "exp_diff": exp_diff,
        },
        "lambda_before_goalie_home": exp["lambda_before_goalie_home"],
        "lambda_before_goalie_away": exp["lambda_before_goalie_away"],
        "goalie_delta_home": exp["goalie_delta_home"],
        "goalie_delta_away": exp["goalie_delta_away"],
        "gsax_home": exp["gsax_home"],
        "gsax_away": exp["gsax_away"],
        "metrics_home": exp["metrics_home"],
        "metrics_away": exp["metrics_away"],
        "metrics_source": exp["metrics_source"],
        "shrinkage_weight": exp["shrinkage_weight"],
        "probabilities": probabilities,
        "lines": probabilities["lines"],
        "settlement": settlement,
        "odds_stale": odds_stale,
        "odds_timestamp": odds_timestamp,
        "markets": markets,
        "two_picks": two_picks[:2],
        "picks": markets,
    }


def settle_nhl_pick(pick: Dict[str, Any], home_goals: int, away_goals: int) -> str:
    """hit/miss/push con marcador final de la fuente.

    Ojo: el marcador final de ESPN ya incluye +1 al ganador de SO;
    para Total eso aproxima el gol de OT (el SO real no suma gol,
    limitación documentada mientras la fuente no desglose OT/SO)."""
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
