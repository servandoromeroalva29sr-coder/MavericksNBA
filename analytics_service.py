# -*- coding: utf-8 -*-
"""Team-market projections assembled from SQLite, the model and market lines.

Also hosts the optional local-LLM explainer: the numbers calculated for a game
are sent to a local Ollama server (``/api/generate``) which returns a short,
human-readable reason why the pick has value. The model never changes the
projections; it only narrates figures already produced by ``model_engine``.
"""

from __future__ import annotations

import json
import math
import copy
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from config import DEFAULT_WEIGHTS, LEAGUE_DEFAULTS, normalize_abbr, team_name, local_today
from database import Database, _ROAdapter
from model_engine import (
    clamp,
    calibrate_probability,
    devig_worst_case_2way,
    ev_per_unit,
    shrink_to_market,
    explain_market_consistency,
    build_features,
    build_market_rows,
    project,
    market_probabilities,
    parse_odds,
    explain_projection,
    aggregate_team_windows,
    team_totals_from_boxscore,
    game_minutes,
    possessions_from_totals,
    aggregate_player_usage,
    usage_injury_profile,
    normalize_player_name,
)

# Estados en los que todavía no ha empezado el partido. Fuera de esta lista la
# predicción y las líneas quedan bloqueadas en su versión pre-partido.
PRE_GAME_STATUSES = {"", "scheduled", "pre", "pregame", "postponed", "canceled"}

_PICK_REQUIRED_TEAM_STATS = (
    "drtg",
    "l5_ortg",
    "l5_drtg",
    "l5_pace",
    "l10_ortg",
    "l10_drtg",
    "l10_pace",
    "rest_days",
)


def _data_integrity(home_stats: Dict[str, Any], away_stats: Dict[str, Any]) -> Dict[str, Any]:
    missing_fields = [
        f"{side}.{field}"
        for side, stats in (("home", home_stats), ("away", away_stats))
        for field in _PICK_REQUIRED_TEAM_STATS
        if stats.get(field) is None or (field != "rest_days" and stats.get(field) == 0)
    ]
    return {
        "data_complete": not missing_fields,
        "missing_fields": missing_fields,
    }


def _apply_freshness_integrity(
    integrity: Optional[Dict[str, Any]],
    freshness: Dict[str, Any],
    max_age_hours: float = 6.0,
) -> Dict[str, Any]:
    result = dict(integrity or {})
    missing = list(result.get("missing_fields") or [])
    age = freshness.get("age_hours")
    stale_sources = sorted(set(freshness.get("stale_sources") or []))
    stale = age is None or float(age) > max_age_hours or bool(stale_sources)
    if stale:
        if age is None:
            missing.append("data_age_unknown")
        elif float(age) > max_age_hours:
            missing.append(f"data_age_over_{max_age_hours:g}h")
        missing.extend(f"stale_source:{source}" for source in stale_sources)
    result["missing_fields"] = sorted(set(missing))
    result["data_complete"] = bool(result.get("data_complete")) and not stale and not missing
    return result


_PICK_REQUIRED_FEATURE_FIELDS = (
    "ortg",
    "drtg",
    "net_rtg",
    "pace",
    "recent_ortg",
    "recent_drtg",
    "recent_pace",
    "rest",
    "efg_pct",
    "tov_pct",
    "orb_pct",
    "ft_rate",
)


def _feature_data_integrity(
    features: Dict[str, Any],
    base: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    source = base if isinstance(base, dict) else features.get("data_integrity")
    if not isinstance(source, dict):
        source = {"data_complete": True, "missing_fields": []}
    missing = list(source.get("missing_fields") or [])
    for side in ("home", "away"):
        stats = features.get(side) if isinstance(features.get(side), dict) else {}
        for field in _PICK_REQUIRED_FEATURE_FIELDS:
            value = stats.get(field)
            if value is None or (field not in {"net_rtg", "rest"} and value == 0):
                missing.append(f"{side}.{field}")

    injury_audit = _injury_audit(features)
    for player in injury_audit["uncertain_players"]:
        missing.append(
            f"injury_status:{player['team_abbr']}:{player['player_name']}"
        )

    missing = sorted(set(missing))
    return {
        **source,
        "data_complete": bool(source.get("data_complete")) and not missing,
        "missing_fields": missing,
        "lineup_uncertainty": bool(injury_audit["lineup_uncertainty"]),
    }


def _apply_data_integrity(
    integrity: Optional[Dict[str, Any]],
    markets: List[Dict[str, Any]],
    picks: List[Dict[str, Any]],
) -> None:
    if not integrity:
        return
    data_complete = bool(integrity.get("data_complete"))
    missing_fields = list(integrity.get("missing_fields") or [])
    for row in markets + picks:
        row["data_complete"] = data_complete
        row["missing_fields"] = missing_fields
        if not data_complete:
            row["ev"] = None
            row["ev_pct"] = None
            row["edge_novig"] = None
            row["informational"] = True
            row["ev_pending"] = False
            row["pick_status"] = (
                "Sin base · faltan " + ", ".join(missing_fields)
                if missing_fields else "Sin base · integridad no confirmada"
            )
            row["alt_market_ev_pct"] = None


def _apply_playability_gate(rows: List[Dict[str, Any]]) -> None:
    for row in rows:
        if row.get("data_complete") is False or row.get("informational"):
            continue
        if row.get("injury_uncertainty"):
            row["informational"] = True
            row["pick_status"] = "Sin base · incertidumbre de alineación"
            continue
        try:
            ev_pct = float(row.get("ev_pct"))
        except (TypeError, ValueError):
            continue
        if ev_pct < 3.0:
            reason = "EV menor a +3.0%"
        else:
            try:
                edge_novig = float(row.get("edge_novig"))
            except (TypeError, ValueError):
                reason = "edge devig no disponible"
            else:
                if edge_novig >= 0.03:
                    continue
                reason = "edge devig menor a 3.0%"
        row["informational"] = True
        row["pick_status"] = f"Sin base · {reason}"


def shrunk_pair(p_a: Optional[float], p_b: Optional[float],
                odds_a: Optional[float], odds_b: Optional[float],
                market: str) -> Tuple[Optional[float], Optional[float]]:
    """Encoge el par (a,b) hacia el mercado sin vig (mismo devig y peso
    dinámico que build_market_rows). Sin cuotas en ambos lados devuelve el
    par sin cambios. Nivel de módulo para poder importarse desde web_app."""
    if p_a is None or p_b is None or not odds_a or not odds_b:
        return p_a, p_b
    try:
        devig = devig_worst_case_2way(float(odds_a), float(odds_b))
    except Exception:
        devig = None
    if not devig:
        return p_a, p_b
    base_w = clamp(float(DEFAULT_WEIGHTS.get("model_shrink_weight", 0.25)), 0.0, 1.0)

    def _w(dec):
        if not dec or float(dec) <= 1.0:
            return base_w
        imp = 1.0 / float(dec)
        if market == "ml" and imp < 0.455:
            extra = clamp((0.455 - imp) / 0.30, 0.0, 1.0) * (base_w - 0.05)
            return clamp(base_w - extra, 0.05, base_w)
        if imp < 0.35:
            extra = clamp((0.35 - imp) / 0.25, 0.0, 1.0) * 0.15
            return clamp(base_w - extra, 0.10, base_w)
        return base_w

    na = devig[0] if devig[0] is not None else p_a
    nb = devig[1] if devig[1] is not None else p_b
    a2 = shrink_to_market(p_a, na, _w(odds_a)) if 0.0 < float(na) < 1.0 else p_a
    b2 = shrink_to_market(p_b, nb, _w(odds_b)) if 0.0 < float(nb) < 1.0 else p_b
    return clamp(a2, 0.02, 0.98), clamp(b2, 0.02, 0.98)


def _json_map(value: Any) -> Dict[str, Any]:
    """Normaliza un mapa JSON que puede venir como dict o como texto."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def _ev_as_pct(value: Any) -> Optional[float]:
    """Convierte un EV almacenado (fracción decimal o porcentaje) a % con 1 dec."""
    if isinstance(value, dict):
        value = value.get("ev", value.get("ev_pct"))
    if value is None:
        return None
    try:
        val = float(value)
    except (TypeError, ValueError):
        return None
    if abs(val) <= 1.0:
        val *= 100.0
    return round(val, 1)


def _is_pre_game(game: Dict[str, Any]) -> bool:
    # Soporta tanto Dict como sqlite3.Row (que no tiene .get())
    if hasattr(game, "get"):
        status = game.get("status")
    else:
        # sqlite3.Row soporta acceso por clave pero no .get()
        try:
            status = game["status"]
        except Exception:
            status = None
    return str(status or "").strip().lower() in PRE_GAME_STATUSES


def _fmt_pct(value: Any, digits: int = 1) -> Optional[str]:
    if value is None:
        return None
    try:
        return f"{float(value) * 100:.{digits}f}%"
    except (TypeError, ValueError):
        return None


def _fmt_num(value: Any, digits: int = 1, plus: bool = False) -> Optional[str]:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return f"{number:+.{digits}f}" if plus else f"{number:.{digits}f}"


def _verified(value: Any, formatter=None, fallback: str = "Sin dato verificado") -> str:
    if value is None:
        return fallback
    try:
        if formatter:
            result = formatter(value)
        else:
            result = str(value)
        return result if result not in ("", "None", "nan") else fallback
    except (TypeError, ValueError):
        return fallback


def _injury_names(inj_list: List[Dict]) -> str:
    if not inj_list:
        return "Sin bajas confirmadas"
    names = [f"{inj.get('player_name','?')} ({str(inj.get('status','OUT')).upper()})" for inj in inj_list]
    return ", ".join(names)


def _clamp(value: Any, low: float, high: float) -> Optional[float]:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return max(low, min(high, number))


def _fmt_num(value: Any, digits: int = 1, plus: bool = False) -> Optional[str]:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return f"{number:+.{digits}f}" if plus else f"{number:.{digits}f}"


def _fmt_pct(value: Any, digits: int = 1) -> Optional[str]:
    if value is None:
        return None
    try:
        return f"{float(value) * 100:.{digits}f}%"
    except (TypeError, ValueError):
        return None


def _fmt_odds(value: Any) -> Optional[str]:
    if value is None:
        return None
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return None


def _team_side(abbr: str) -> str:
    name = team_name(str(abbr or "")).strip()
    return name if name and name != abbr else str(abbr or "")


def _verified(value: Any, formatter: callable = str, fallback: str = "Sin dato verificado") -> str:
    """Aplica formatter si el valor existe y es finito; si no, devuelve fallback."""
    if value is None:
        return fallback
    try:
        result = formatter(value)
        return result if result not in ("", "None", "nan") else fallback
    except (TypeError, ValueError):
        return fallback


def _hash_data(data: Any) -> str:
    """Genera un hash estable de los datos para invalidar caché."""
    import hashlib
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def build_game_fact_pack(
    game: Dict[str, Any],
    analysis: Dict[str, Any],
    pick_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Empaqueta los datos ya calculados del partido para el explicador IA.
    Solo incluye datos reales verificados; marca 'Sin dato verificado' lo que falta.
    """
    home_abbr = str(game.get("home_abbr") or "")
    away_abbr = str(game.get("away_abbr") or "")
    features = analysis.get("features") or {}
    home = features.get("home") or {}
    away = features.get("away") or {}
    projection = analysis.get("projection") or {}
    probabilities = analysis.get("probabilities") or {}
    markets = analysis.get("markets") or []
    market_lines = analysis.get("market_lines") or {}
    injuries = analysis.get("injuries") or []

    # Helper para líneas reales
    def _line(key: str) -> Any:
        item = market_lines.get(key)
        return item.get("line") if item else None

    def _odds(key: str) -> Any:
        item = market_lines.get(key)
        return item.get("odds") if item else None

    def _odds_input(key: str) -> Any:
        item = market_lines.get(key)
        return item.get("odds_input") if item else None

    # Helper para bajas confirmadas (impacto > 0)
    home_injuries = [inj for inj in injuries if inj.get("team_abbr") == home_abbr and inj.get("impact_pts", 0) > 0]
    away_injuries = [inj for inj in injuries if inj.get("team_abbr") == away_abbr and inj.get("impact_pts", 0) > 0]

    def _injury_names(inj_list: List[Dict]) -> str:
        if not inj_list:
            return "Sin bajas confirmadas"
        names = [f"{inj['player_name']} ({inj.get('status','OUT').upper()})" for inj in inj_list]
        return ", ".join(names)

    pack: Dict[str, Any] = {
        "partido": {
            "visitante": _team_side(away_abbr),
            "local": _team_side(home_abbr),
            "fecha": _verified(game.get("game_date")),
            "hora": _verified(game.get("start_time")),
            "sede": _verified(game.get("venue")),
        },
        "proyeccion_modelo": {
            "pts_visitante": _verified(projection.get("away_pts"), lambda v: f"{float(v):.1f}"),
            "pts_local": _verified(projection.get("home_pts"), lambda v: f"{float(v):.1f}"),
            "margen_local": _verified(projection.get("exp_margin"), lambda v: f"{float(v):+.1f}"),
            "total": _verified(projection.get("exp_total"), lambda v: f"{float(v):.1f}"),
            "posesiones": _verified(projection.get("possessions"), lambda v: f"{float(v):.1f}"),
        },
        "probabilidades": {
            "ml_visitante": _verified(probabilities.get("ml_away"), lambda v: f"{float(v)*100:.1f}%"),
            "ml_local": _verified(probabilities.get("ml_home"), lambda v: f"{float(v)*100:.1f}%"),
            "cubrir_spread_local": _verified(probabilities.get("spread_home"), lambda v: f"{float(v)*100:.1f}%"),
            "cubrir_spread_visitante": _verified(probabilities.get("spread_away"), lambda v: f"{float(v)*100:.1f}%"),
            "over": _verified(probabilities.get("over"), lambda v: f"{float(v)*100:.1f}%"),
            "under": _verified(probabilities.get("under"), lambda v: f"{float(v)*100:.1f}%"),
        },
        "contexto_real": {
            "bajas_local": _injury_names(home_injuries),
            "bajas_visitante": _injury_names(away_injuries),
            "descanso_local": _verified(
                home.get("rest"),
                lambda v: "Back-to-back" if int(home.get("b2b") or 0) else f"{int(v)} dias"
            ),
            "descanso_visitante": _verified(
                away.get("rest"),
                lambda v: "Back-to-back" if int(away.get("b2b") or 0) else f"{int(v)} dias"
            ),
            "ritmo_local": _verified(home.get("pace"), lambda v: f"{float(v):.1f}"),
            "ritmo_visitante": _verified(away.get("pace"), lambda v: f"{float(v):.1f}"),
            "ortg_local": _verified(home.get("ortg"), lambda v: f"{float(v):.1f}"),
            "ortg_visitante": _verified(away.get("ortg"), lambda v: f"{float(v):.1f}"),
            "drtg_local": _verified(home.get("drtg"), lambda v: f"{float(v):.1f}"),
            "drtg_visitante": _verified(away.get("drtg"), lambda v: f"{float(v):.1f}"),
            "l10_margen_local": _verified(home.get("l10_margin"), lambda v: f"{float(v):+.1f}"),
            "l10_margen_visitante": _verified(away.get("l10_margin"), lambda v: f"{float(v):+.1f}"),
            "record_local": _verified(
                home.get("wins"), lambda w: f"{int(w)}-{int(home.get('losses') or 0)}"
            ),
            "record_visitante": _verified(
                away.get("wins"), lambda w: f"{int(w)}-{int(away.get('losses') or 0)}"
            ),
        },
        "lineas_vs_modelo": {
            "moneyline": {
                "linea_real": "N/A (sin línea en ML)",
                "cuota_local": _verified(_odds("ml:home"), lambda v: f"{float(v):.2f}", _verified(_odds_input("ml:home"))),
                "cuota_visitante": _verified(_odds("ml:away"), lambda v: f"{float(v):.2f}", _verified(_odds_input("ml:away"))),
                "prob_local_modelo": _verified(probabilities.get("ml_home"), lambda v: f"{float(v)*100:.1f}%"),
                "prob_visitante_modelo": _verified(probabilities.get("ml_away"), lambda v: f"{float(v)*100:.1f}%"),
            },
            "spread": {
                "linea_real": _verified(_line("spread:home"), lambda v: f"{float(v):+.1f}"),
                "margen_proyectado": _verified(projection.get("exp_margin"), lambda v: f"{float(v):+.1f}"),
                "delta": _verified(
                    (projection.get("exp_margin") - _line("spread:home")) if _line("spread:home") is not None else None,
                    lambda v: f"{float(v):+.1f} pts"
                ),
                "prob_cubrir_local": _verified(probabilities.get("spread_home"), lambda v: f"{float(v)*100:.1f}%"),
                "prob_cubrir_visitante": _verified(probabilities.get("spread_away"), lambda v: f"{float(v)*100:.1f}%"),
            },
            "over_under": {
                "linea_real": _verified(_line("total"), lambda v: f"{float(v):.1f}"),
                "total_proyectado": _verified(projection.get("exp_total"), lambda v: f"{float(v):.1f}"),
                "delta": _verified(
                    (projection.get("exp_total") - _line("total")) if _line("total") is not None else None,
                    lambda v: f"{float(v):+.1f} pts"
                ),
                "prob_over": _verified(probabilities.get("over"), lambda v: f"{float(v)*100:.1f}%"),
                "prob_under": _verified(probabilities.get("under"), lambda v: f"{float(v)*100:.1f}%"),
            },
            "team_totals": {
                home_abbr: {
                    "linea_real": _verified(_line("tt_home:over"), lambda v: f"{float(v):.1f}"),
                    "proyeccion": _verified(projection.get("home_pts"), lambda v: f"{float(v):.1f}"),
                    "prob_over": _verified(probabilities.get("home_tt_over"), lambda v: f"{float(v)*100:.1f}%"),
                    "prob_under": _verified(probabilities.get("home_tt_under"), lambda v: f"{float(v)*100:.1f}%"),
                },
                away_abbr: {
                    "linea_real": _verified(_line("tt_away:over"), lambda v: f"{float(v):.1f}"),
                    "proyeccion": _verified(projection.get("away_pts"), lambda v: f"{float(v):.1f}"),
                    "prob_over": _verified(probabilities.get("away_tt_over"), lambda v: f"{float(v)*100:.1f}%"),
                    "prob_under": _verified(probabilities.get("away_tt_under"), lambda v: f"{float(v)*100:.1f}%"),
                },
            },
        },
    }

    # Hash para caché: líneas + lesiones + pick_key
    cache_signature = {
        "lines": {k: {"line": _line(k), "odds": _odds(k)} for k in market_lines},
        "injuries": [(i.get("player_name"), i.get("team_abbr"), i.get("impact_pts"), i.get("status")) for i in injuries],
        "pick_key": pick_key,
    }
    pack["_cache_signature"] = _hash_data(cache_signature)

    # Pick seleccionado/sugerido (solo referencia, no datos extra)
    if pick_key:
        chosen = next((row for row in markets if row.get("key") == pick_key), None)
        if chosen:
            pack["pick_referencia"] = {
                "mercado": chosen.get("market_label") or chosen.get("market"),
                "seleccion": chosen.get("label") or chosen.get("key"),
                "stake_sugerido_cuarto_kelly": chosen.get("kelly_stake"),
            }
    else:
        best_pick = next((pick for pick in analysis.get("picks", []) if pick.get("market") == "ml"), 
                         analysis.get("picks", [{}])[0] if analysis.get("picks") else None)
        if best_pick:
            pack["pick_referencia"] = {
                "mercado": best_pick.get("title"),
                "seleccion": best_pick.get("conclusion"),
            }

    return pack


def explain_pick_value(
    game: Dict[str, Any],
    analysis: Dict[str, Any],
    pick_key: Optional[str] = None,
    db: Any = None,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """Diagnóstico local basado en reglas (sin Ollama)."""
    from model_engine import explain_market_consistency

    home_abbr = str(game.get("home_abbr") or "")
    away_abbr = str(game.get("away_abbr") or "")
    features = analysis.get("features") or {}
    projection = analysis.get("projection") or {}
    probabilities = analysis.get("probabilities") or {}
    markets = analysis.get("markets") or []
    market_lines = analysis.get("market_lines") or {}
    injuries = analysis.get("injuries") or []

    home = features.get("home") or {}
    away = features.get("away") or {}
    p_home = float(probabilities.get("ml_home") or 0)
    p_away = float(probabilities.get("ml_away") or 0)
    fav = home_abbr if p_home >= p_away else away_abbr
    p_fav = max(p_home, p_away)

    def _line(key: str) -> Any:
        item = market_lines.get(key)
        return item.get("line") if item else None

    def metric(value: Any, digits: int = 1, signed: bool = False) -> str:
        try:
            number = float(value)
            if not math.isfinite(number):
                return "no disponible"
            return f"{number:+.{digits}f}" if signed else f"{number:.{digits}f}"
        except (TypeError, ValueError):
            return "no disponible"

    def net_rating(side: Dict[str, Any]) -> str:
        try:
            return metric(float(side["ortg"]) - float(side["drtg"]), signed=True)
        except (KeyError, TypeError, ValueError):
            return "no disponible"

    home_inj = [i for i in injuries if i.get("team_abbr") == home_abbr and i.get("impact_pts", 0) > 0]
    away_inj = [i for i in injuries if i.get("team_abbr") == away_abbr and i.get("impact_pts", 0) > 0]
    inj_txt = (
        f"Bajas {home_abbr}: {', '.join(i.get('player_name','?') for i in home_inj) or 'ninguna'}. "
        f"Bajas {away_abbr}: {', '.join(i.get('player_name','?') for i in away_inj) or 'ninguna'}."
    )
    rest_h = home.get("rest")
    rest_a = away.get("rest")
    rest_home = (
        "B2B" if int(home.get("b2b") or 0)
        else f"{metric(rest_h, 0)} dias de descanso"
    )
    rest_away = (
        "B2B" if int(away.get("b2b") or 0)
        else f"{metric(rest_a, 0)} dias de descanso"
    )
    rest_txt = (
        f"Descanso: {home_abbr} {rest_home} / {away_abbr} {rest_away}."
    )
    exp_margin = float(projection.get("exp_margin") or 0)
    exp_total = float(projection.get("exp_total") or 0)

    # Análisis de consistencia de mercados
    consistency = explain_market_consistency(projection, probabilities)
    consistency_summary = consistency["consistency_line"]

    # ML
    ml_rows = [r for r in markets if r.get("market") == "ml" and r.get("odds")]
    if ml_rows:
        best_ml = max(ml_rows, key=lambda r: float(r.get("ev_pct") or -1e9))
        ml_side = "local" if best_ml.get("selection") == "home" else "visitante"
        ml_team = home_abbr if best_ml.get("selection") == "home" else away_abbr
        ml_ev = float(best_ml.get("ev_pct") or 0)
        ml_ver = "+EV" if ml_ev > 0 else ("NEUTRO" if ml_ev > -1 else "EVITAR")
        ml_txt = (
            f"ML: {ml_team} ({ml_side}) — modelo {float(best_ml.get('prob') or 0):.1%} "
            f"vs implícita {float(best_ml.get('implied') or 0):.1%} — EV {ml_ev:+.1f}% → {ml_ver}."
        )
    else:
        ml_txt = f"ML: favorito {fav} ({p_fav:.1%}). Sin cuota publicada."

    # Spread
    sp_line = _line("spread:home")
    if sp_line is not None:
        sp_line = float(sp_line)
        p_home_sp = float(probabilities.get("spread_home") or 0)
        p_away_sp = float(probabilities.get("spread_away") or 0)
        sp_side = "home" if p_home_sp >= p_away_sp else "away"
        sp_team = home_abbr if sp_side == "home" else away_abbr
        sp_sel_line = sp_line if sp_side == "home" else -sp_line
        sp_model = exp_margin if sp_side == "home" else -exp_margin
        sp_delta = sp_model - sp_sel_line
        sp_row = next((r for r in markets if r.get("key") == f"spread:{sp_side}"), None)
        sp_ev = float(sp_row.get("ev_pct") or 0) if sp_row else 0.0
        sp_ver = "+EV" if sp_ev > 0 else ("NEUTRO" if sp_ev > -1 else "EVITAR")
        sp_txt = (
            f"Spread: {sp_team} {sp_sel_line:+.1f} — margen {exp_margin:+.1f} vs línea {-sp_line:+.1f} "
            f"(Δ {sp_delta:+.1f}) — EV {sp_ev:+.1f}% → {sp_ver}."
        )
    else:
        sp_txt = f"Spread: sin línea pública. Modelo ve {fav} {'favorito ' if exp_margin>=0 else 'underdog '}{abs(exp_margin):.1f} pts."

    # Add consistency note to spread diagnosis
    if sp_line is not None:
        sp_txt += f" {consistency_summary}"

    # Total
    tot_line = _line("total")
    if tot_line is not None:
        tot_line = float(tot_line)
        p_ov = float(probabilities.get("over") or 0)
        p_un = float(probabilities.get("under") or 0)
        ov_side = "over" if p_ov >= p_un else "under"
        ov_prob = max(p_ov, p_un)
        ov_row = next((r for r in markets if r.get("key") == f"total:{ov_side}"), None)
        ov_ev = float(ov_row.get("ev_pct") or 0) if ov_row else 0.0
        ov_delta = exp_total - tot_line
        ov_ver = "+EV" if ov_ev > 0 else ("NEUTRO" if ov_ev > -1 else "EVITAR")
        tot_txt = (
            f"Total: {ov_side.upper()} {tot_line:.1f} — proyecto {exp_total:.1f} "
            f"(Δ {ov_delta:+.1f}) — EV {ov_ev:+.1f}% → {ov_ver}."
        )
    else:
        tot_txt = f"Total: sin línea pública. Modelo proyecta {exp_total:.1f} pts."

    diagnosis = (
        f"CONTEXTO REAL: {away_abbr} visitante en {home_abbr} local. "
        f"Pace {home_abbr} {metric(home.get('pace'))} / {away_abbr} {metric(away.get('pace'))}; "
        f"ORtg {home_abbr} {metric(home.get('ortg'))} / {away_abbr} {metric(away.get('ortg'))}; "
        f"DRtg {home_abbr} {metric(home.get('drtg'))} / {away_abbr} {metric(away.get('drtg'))}; "
        f"Net Rating {home_abbr} {net_rating(home)} / {away_abbr} {net_rating(away)}. "
        f"{rest_txt} {inj_txt} "
        f"L10 margen {home_abbr} {metric(home.get('l10_margin'), signed=True)} / "
        f"{away_abbr} {metric(away.get('l10_margin'), signed=True)}.\n"
        f"MONEYLINE: {ml_txt}\n"
        f"SPREAD: {sp_txt}\n"
        f"OVER/UNDER: {tot_txt}"
    )

    return {
        "ok": True,
        "text": diagnosis,
        "model": "local-rules-engine",
        "url": "local://analysis",
        "fact_pack": {},
        "cached": False,
    }


def _market_inputs(raw: Dict[str, Dict[str, Any]]) -> Tuple[Dict[str, float], Dict[str, Dict[str, Any]]]:
    lines: Dict[str, float] = {}
    odds: Dict[str, Dict[str, Any]] = {}
    spread_home = raw.get("spread:home")
    spread_away = raw.get("spread:away")
    if spread_home and spread_home.get("line") is not None:
        lines["spread_home"] = float(spread_home["line"])
    elif spread_away and spread_away.get("line") is not None:
        lines["spread_home"] = -float(spread_away["line"])
    for db_market, model_market in (("total", "total"), ("tt_home", "home_tt"),
                                    ("tt_away", "away_tt")):
        item = raw.get(f"{db_market}:over") or raw.get(f"{db_market}:under")
        if item and item.get("line") is not None:
            lines[model_market] = float(item["line"])
    selections = {
        "ml:home": raw.get("ml:home"), "ml:away": raw.get("ml:away"),
        "spread:home": spread_home, "spread:away": spread_away,
        "total:over": raw.get("total:over"), "total:under": raw.get("total:under"),
        "tt_home:over": raw.get("tt_home:over"), "tt_home:under": raw.get("tt_home:under"),
        "tt_away:over": raw.get("tt_away:over"), "tt_away:under": raw.get("tt_away:under"),
    }
    for key, item in selections.items():
        if item:
            odds[key] = {
                "odds": item.get("odds"),
                "odds_input": item.get("odds_input") or "",
                "source": item.get("source"),
                "bookmaker": item.get("bookmaker"),
            }
    return lines, odds


def _raw_lines_from_prediction(
    stored: Dict[str, Any],
    lines: Dict[str, float],
    odds: Dict[str, Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """Reconstruye las líneas pre-partido guardadas para mostrarlas tal cual."""
    raw: Dict[str, Dict[str, Any]] = {}

    def put(market: str, selection: str, line: Optional[float], key: str) -> None:
        meta = odds.get(key) or {}
        raw[key] = {
            "game_id": stored.get("game_id"),
            "market": market,
            "selection": selection,
            "line": line,
            "odds": meta.get("odds"),
            "odds_input": meta.get("odds_input") or "",
            "source": "pre-partido",
            "bookmaker": None,
            "frozen": 1,
        }

    if lines.get("spread_home") is not None:
        put("spread", "home", lines["spread_home"], "spread:home")
        put("spread", "away", -float(lines["spread_home"]), "spread:away")
    if lines.get("total") is not None:
        put("total", "over", lines["total"], "total:over")
        put("total", "under", lines["total"], "total:under")
    if lines.get("home_tt") is not None:
        put("tt_home", "over", lines["home_tt"], "tt_home:over")
        put("tt_home", "under", lines["home_tt"], "tt_home:under")
    if lines.get("away_tt") is not None:
        put("tt_away", "over", lines["away_tt"], "tt_away:over")
        put("tt_away", "under", lines["away_tt"], "tt_away:under")
    for selection in ("home", "away"):
        key = f"ml:{selection}"
        meta = odds.get(key) or {}
        if key not in raw and (meta.get("odds") is not None or meta.get("odds_input")):
            put("ml", selection, None, key)
    return raw


def _need_fallback_picks(game: Dict[str, Any], stored: Dict[str, Any]) -> bool:
    """Determina si necesitamos generar picks de fallback para partidos en vivo/sin snapshot."""
    status = str(game.get("status") or "").lower()
    # Partidos en vivo (in/progress) o finalizados sin snapshot pre-partido
    is_live_or_final = status in ("in", "progress", "live", "final")
    no_snapshot = stored.get("frozen_missing", False) if isinstance(stored, dict) else False
    return is_live_or_final and no_snapshot

def _generate_fallback_picks(game: Dict[str, Any], stored: Dict[str, Any], weights: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Genera hasta 2 picks de fallback para partidos en vivo/sin snapshot usando probabilidades del modelo."""
    probs = {
        "over": float(game.get("prob_over") or 0.5),
        "under": float(game.get("prob_under") or 0.5),
        "spread_home": float(game.get("prob_home_spread") or 0.5),
        "spread_away": float(game.get("prob_away_spread") or 0.5),
        "ml_home": float(game.get("prob_home_ml") or 0.5),
        "ml_away": float(game.get("prob_away_ml") or 0.5),
    }

    stored_odds = _json_map(stored.get("odds")) or _json_map(stored.get("odds_json"))
    pred_for_fallback = {
        "prob_over": probs["over"],
        "prob_under": probs["under"],
        "prob_home_spread": probs["spread_home"],
        "prob_away_spread": probs["spread_away"],
        "prob_home_ml": probs["ml_home"],
        "prob_away_ml": probs["ml_away"],
        "total_line": game.get("total_line"),
        "spread_line": game.get("spread_line"),
        "odds": stored_odds,
    }

    picks = two_picks_from_prediction(
        pred_for_fallback,
        game.get("home_abbr"),
        game.get("away_abbr"),
        weights=weights,
    )

    for pick in picks:
        if pick.get("odds") is None:
            pick["ev_pct"] = None
            pick["odds_pending"] = True
            pick["ev_pending"] = True
        elif pick.get("ev_pct") is not None and pick["ev_pct"] <= 0:
            lbl = str(pick.get("label") or pick.get("market") or "total")
            if "(-EV)" not in lbl:
                pick["label"] = f"{lbl} (-EV)"
        pick["informational"] = True
        pick["frozen"] = 1
        pick["is_frozen"] = 1

    if picks:
        return picks[:2]

    fallback: List[Dict[str, Any]] = []
    if game.get("total_line") is not None:
        total_line = float(game["total_line"])
        side = "over" if probs["over"] >= probs["under"] else "under"
        fallback.append({
            "market": "total",
            "selection": side,
            "label": f"Total {side.capitalize()} {total_line:g} (Modelo)",
            "prob": max(probs["over"], probs["under"]),
            "odds": None,
            "line": total_line,
            "ev_pct": None,
            "odds_pending": True,
            "ev_pending": True,
            "informational": True,
            "frozen": 1,
            "is_frozen": 1,
        })
    ml_side = "home" if probs["ml_home"] >= probs["ml_away"] else "away"
    ml_team = game.get("home_abbr") if ml_side == "home" else game.get("away_abbr")
    fallback.append({
        "market": "ml",
        "selection": ml_side,
        "label": f"ML {ml_team or ('Local' if ml_side == 'home' else 'Visitante')} (Modelo)",
        "prob": max(probs["ml_home"], probs["ml_away"]),
        "odds": None,
        "line": None,
        "ev_pct": None,
        "odds_pending": True,
        "ev_pending": True,
        "informational": True,
        "frozen": 1,
        "is_frozen": 1,
    })
    return fallback[:2]


def _apply_ev_cap(
    ev_pct: Optional[float],
    label: Optional[str],
    weights: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[float], Optional[str], bool]:
    """Aplica tope unificado max_ev_cap (15%) y marca EV atipico / Revision."""
    if ev_pct is None:
        return None, label, False
    try:
        ev_val = float(ev_pct)
    except (TypeError, ValueError):
        return ev_pct, label, False
    max_ev_cap_pct = float((weights or DEFAULT_WEIGHTS).get("max_ev_cap", 0.15)) * 100.0
    if ev_val > max_ev_cap_pct:
        capped = round(max_ev_cap_pct, 1)
        new_label = label
        if new_label and "EV atípico / Revisión" not in new_label:
            new_label = f"{new_label} · EV atípico / Revisión"
        return capped, new_label, True
    return round(ev_val, 1), label, False


def _build_frozen_pair_candidates(
    stored: Dict[str, Any],
    game: Dict[str, Any],
    market: str,
    selections: List[Tuple[str, str, str]],
    line: Optional[float],
    odds_map: Dict[str, Any],
    weights: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Helper unico para pares congelados: shrunk_pair, max_ev_cap (15%) y etiqueta de revision."""
    if market != "ml" and line is None:
        return []
    home_abbr = str(game.get("home_abbr") or "LOCAL")
    away_abbr = str(game.get("away_abbr") or "VISITANTE")
    exp_margin_v = stored.get("exp_margin")
    exp_total_v = stored.get("exp_total")

    raw_probs: Dict[str, Optional[float]] = {}
    raw_odds: Dict[str, Optional[float]] = {}
    for selection, probability_key, _opposite in selections:
        try:
            raw_probs[selection] = float(stored[probability_key])
        except (KeyError, TypeError, ValueError):
            raw_probs[selection] = None
        try:
            _oe = odds_map.get(f"{market}:{selection}")
            odds_v = float(_oe.get("odds")) if isinstance(_oe, dict) else float(_oe) if _oe is not None else None
            if odds_v is not None and odds_v <= 1.0:
                odds_v = None
            raw_odds[selection] = odds_v
        except (KeyError, TypeError, ValueError, AttributeError):
            raw_odds[selection] = None

    sel_keys = [s[0] for s in selections]
    shrunk_probs: Dict[str, Optional[float]] = dict(raw_probs)
    if len(sel_keys) == 2:
        a, b = sel_keys[0], sel_keys[1]
        pa, pb = raw_probs.get(a), raw_probs.get(b)
        oa, ob = raw_odds.get(a), raw_odds.get(b)
        if pa is not None and pb is not None and oa and ob:
            shrunk_a, shrunk_b = shrunk_pair(pa, pb, oa, ob, market)
            shrunk_probs = {a: shrunk_a, b: shrunk_b}

    out: List[Dict[str, Any]] = []
    for selection, _probability_key, opposite in selections:
        prob_v = shrunk_probs.get(selection)
        if prob_v is None or not (0.0 <= float(prob_v) <= 1.0):
            continue
        odds_v = raw_odds.get(selection)
        opp_odds = raw_odds.get(opposite)
        ev_raw: Optional[float] = None
        if odds_v is not None:
            push = 0.0
            if line is not None and abs(float(line) - round(float(line))) < 1e-9:
                push = 0.035 if market == "spread" else 0.030 if market in ("total", "tt_home", "tt_away") else 0.0
            per_unit = ev_per_unit(float(prob_v), float(odds_v), push)
            ev_raw = round(per_unit * 100.0, 1) if per_unit is not None else None

        team_v = home_abbr if selection == "home" or market == "tt_home" else away_abbr
        if market == "total":
            label_v = f"{selection.capitalize()} {float(line):g}" if line is not None else selection.capitalize()
        elif market == "spread":
            pick_line_tmp = -float(line) if selection == "away" else float(line)
            label_v = f"{team_v} {pick_line_tmp:+.1f}"
        elif market == "ml":
            label_v = team_v
        else:
            label_v = f"{team_v} {selection.capitalize()} {float(line):g}" if line is not None else team_v

        ev_v, label_v, ev_above_cap = _apply_ev_cap(ev_raw, label_v, weights)
        pick_line = None if market == "ml" else (-float(line) if market == "spread" and selection == "away" else float(line))

        edge_novig = None
        if odds_v is not None and opp_odds is not None and float(odds_v) > 1.0 and float(opp_odds) > 1.0:
            try:
                p1, p2 = 1.0 / float(odds_v), 1.0 / float(opp_odds)
                edge_novig = float(prob_v) - (p1 / (p1 + p2))
            except Exception:
                edge_novig = None

        model_delta = None
        if market == "total" and line is not None and exp_total_v is not None:
            d = float(exp_total_v) - float(line)
            model_delta = d if selection == "over" else -d
        elif market == "spread" and line is not None and exp_margin_v is not None:
            d = float(exp_margin_v) - float(line)
            model_delta = d if selection == "home" else -d

        out.append({
            "market": market,
            "selection": selection,
            "label": label_v,
            "key": f"{market}:{selection}",
            "line": pick_line,
            "prob": float(prob_v),
            "odds": round(float(odds_v), 2) if odds_v is not None else None,
            "ev_pct": ev_v,
            "odds_missing": odds_v is None,
            "informational": ev_above_cap or ev_v is None or float(ev_v) <= 0.0,
            "frozen": True,
            "frozen_source": "stored_prediction",
            "market_line": pick_line,
            "edge_novig": edge_novig,
            "model_delta": model_delta,
            "line_source": "market",
            "reason": "Pick pre-partido congelado (desde predicción almacenada).",
        })
    return out


def _extract_frozen_picks(stored: Dict[str, Any], game: Dict[str, Any], weights: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Extrae los 2 picks congelados (Total + Secundario) usando el helper compartido y _primary_market_picks."""
    _frozen_odds_map = _json_map(stored.get("odds")) or _json_map(stored.get("odds_json"))
    candidates: List[Dict[str, Any]] = []

    total_line_frozen = stored.get("total_line")
    if total_line_frozen is not None:
        candidates.extend(_build_frozen_pair_candidates(
            stored, game, "total",
            [("over", "prob_over", "under"), ("under", "prob_under", "over")],
            float(total_line_frozen), _frozen_odds_map, weights,
        ))
    candidates.extend(_build_frozen_pair_candidates(
        stored, game, "ml",
        [("home", "prob_home_ml", "away"), ("away", "prob_away_ml", "home")],
        None, _frozen_odds_map, weights,
    ))
    spread_line_frozen = stored.get("spread_line")
    if spread_line_frozen is not None:
        candidates.extend(_build_frozen_pair_candidates(
            stored, game, "spread",
            [("home", "prob_home_spread", "away"), ("away", "prob_away_spread", "home")],
            float(spread_line_frozen), _frozen_odds_map, weights,
        ))
    home_tt_line_frozen = stored.get("home_tt_line")
    if home_tt_line_frozen is not None:
        candidates.extend(_build_frozen_pair_candidates(
            stored, game, "tt_home",
            [("over", "prob_home_tt_over", "under"), ("under", "prob_home_tt_under", "over")],
            float(home_tt_line_frozen), _frozen_odds_map, weights,
        ))
    away_tt_line_frozen = stored.get("away_tt_line")
    if away_tt_line_frozen is not None:
        candidates.extend(_build_frozen_pair_candidates(
            stored, game, "tt_away",
            [("over", "prob_away_tt_over", "under"), ("under", "prob_away_tt_under", "over")],
            float(away_tt_line_frozen), _frozen_odds_map, weights,
        ))

    proj_ctx = {
        "exp_margin": float(stored.get("exp_margin") or 0.0),
        "exp_total": float(stored.get("exp_total") or 0.0),
    }
    return _primary_market_picks(candidates, proj_ctx, limit=2)


def _injury_audit(features: Dict[str, Any]) -> Dict[str, Any]:
    """Audita bajas OUT en memoria usando el umbral vigente (total>=6 o equipo>=4)."""
    _h_feat = features.get("home") if isinstance(features.get("home"), dict) else {}
    _a_feat = features.get("away") if isinstance(features.get("away"), dict) else {}
    _h_out = int(_h_feat.get("out_count")) if _h_feat.get("out_count") is not None else sum(
        1 for i in (_h_feat.get("injuries") or [])
        if isinstance(i, dict) and (str(i.get("status") or "").lower() == "out" or bool(i.get("manual")))
    )
    _a_out = int(_a_feat.get("out_count")) if _a_feat.get("out_count") is not None else sum(
        1 for i in (_a_feat.get("injuries") or [])
        if isinstance(i, dict) and (str(i.get("status") or "").lower() == "out" or bool(i.get("manual")))
    )
    total_out = _h_out + _a_out
    uncertain_players = []
    for side, team_abbr in (
        ("home", str((_h_feat or {}).get("abbr") or "")),
        ("away", str((_a_feat or {}).get("abbr") or "")),
    ):
        team_features = _h_feat if side == "home" else _a_feat
        for injury in team_features.get("injuries") or []:
            if not isinstance(injury, dict):
                continue
            status = str(injury.get("status") or "").strip().lower().replace("_", "-")
            if status not in {"day-to-day", "questionable", "doubtful", "gtd"}:
                continue
            try:
                impact = float(injury.get("impact_pts") or 0)
            except (TypeError, ValueError):
                impact = 0.0
            if not (
                injury.get("is_key_player")
                or impact >= 1.0
                or float(injury.get("minutes_share") or 0) >= 0.08
            ):
                continue
            uncertain_players.append({
                "team_abbr": str(injury.get("team_abbr") or team_abbr),
                "player_name": str(injury.get("player_name") or "unknown"),
                "status": status,
                "impact_pts": impact,
            })
    return {
        "home_out_count": _h_out,
        "away_out_count": _a_out,
        "total_out_count": total_out,
        "high_injury_uncertainty": (total_out >= 6) or (_h_out >= 4) or (_a_out >= 4),
        "lineup_uncertainty": bool(uncertain_players),
        "uncertain_players": uncertain_players,
    }


def _frozen_clv_summary(
    stored: Dict[str, Any],
    raw_market_lines: Optional[Dict[str, Any]] = None,
    history: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Resume líneas de cierre y CLV en modo solo lectura (nunca escribe SQLite)."""
    raw = raw_market_lines or {}

    def _to_float(val: Any) -> Optional[float]:
        if val is None:
            return None
        try:
            f = float(val)
            return f if math.isfinite(f) else None
        except (TypeError, ValueError):
            return None

    def _closing_from_raw(key: str, field: str) -> Optional[float]:
        item = raw.get(f"{key}_closing")
        if isinstance(item, dict):
            return _to_float(item.get(field))
        item = raw.get(key)
        if isinstance(item, dict) and item.get("is_closing"):
            return _to_float(item.get(field))
        return None

    closing_spread = _to_float(stored.get("closing_spread"))
    if closing_spread is None:
        closing_spread = _closing_from_raw("spread:home", "line")

    closing_total = _to_float(stored.get("closing_total"))
    if closing_total is None:
        closing_total = _closing_from_raw("total:over", "line")

    closing_ml_home = _to_float(stored.get("closing_ml_home"))
    if closing_ml_home is None:
        closing_ml_home = _closing_from_raw("ml:home", "odds")

    closing_ml_away = _to_float(stored.get("closing_ml_away"))
    if closing_ml_away is None:
        closing_ml_away = _closing_from_raw("ml:away", "odds")

    clv_spread = _to_float(stored.get("clv_spread"))
    spread_line = _to_float(stored.get("spread_line"))
    if clv_spread is None and spread_line is not None and closing_spread is not None:
        clv_spread = round(closing_spread - spread_line, 2)

    clv_total = _to_float(stored.get("clv_total"))
    total_line = _to_float(stored.get("total_line"))
    if clv_total is None and total_line is not None and closing_total is not None:
        clv_total = round(closing_total - total_line, 2)

    clv_ml = _to_float(stored.get("clv_ml"))
    source = "stored" if any(
        _to_float(stored.get(k)) is not None
        for k in ("closing_spread", "closing_total", "closing_ml_home", "closing_ml_away")
    ) else ("market_lines" if any(
        v is not None for v in (closing_spread, closing_total, closing_ml_home, closing_ml_away)
    ) else None)

    return {
        "closing_spread": closing_spread,
        "closing_total": closing_total,
        "closing_ml_home": closing_ml_home,
        "closing_ml_away": closing_ml_away,
        "clv_spread": clv_spread,
        "clv_total": clv_total,
        "clv_ml": clv_ml,
        "clv_spread_pct": _to_float(stored.get("clv_spread_pct")),
        "clv_total_pct": _to_float(stored.get("clv_total_pct")),
        "clv_ml_pct": _to_float(stored.get("clv_ml_pct")),
        "clv_spread_beat": stored.get("clv_spread_beat"),
        "clv_total_beat": stored.get("clv_total_beat"),
        "clv_ml_beat": stored.get("clv_ml_beat"),
        "source": source,
        "has_closing": any(
            v is not None for v in (closing_spread, closing_total, closing_ml_home, closing_ml_away)
        ),
        "history_count": len(history) if history else 0,
    }


def _frozen_analysis(
    db: Any,
    game: Dict[str, Any],
    stored: Dict[str, Any],
    weights: Dict[str, Any],
) -> Dict[str, Any]:
    """Devuelve el análisis pre-partido guardado, sin recalcular con el juego en vivo."""
    pre_game = _is_pre_game(game)
    # Si el partido está en vivo/sin snapshot, generar picks de fallback inmediatamente
    if _need_fallback_picks(game, stored):
        fb_features: Dict[str, Any] = stored.get("features") or {}
        fb_inj_audit = _injury_audit(fb_features)
        fallback_picks = _generate_fallback_picks(game, stored, weights)
        fb_integrity = _feature_data_integrity(fb_features)
        if _is_pre_game(game):
            _apply_data_integrity(fb_integrity, [], fallback_picks)
            _apply_playability_gate(fallback_picks)
        if fb_inj_audit["high_injury_uncertainty"] or fb_inj_audit["lineup_uncertainty"]:
            for _p in fallback_picks:
                _p["injury_uncertainty"] = True
        return {
            "features": fb_features,
            "projection": {
                "possessions": stored.get("home_poss"),
                "home_pts": float(stored.get("home_pts") or 0),
                "away_pts": float(stored.get("away_pts") or 0),
                "exp_margin": float(stored.get("exp_margin") or 0),
                "exp_total": float(stored.get("exp_total") or 0),
                "home_out_count": fb_inj_audit["home_out_count"],
                "away_out_count": fb_inj_audit["away_out_count"],
                "high_injury_uncertainty": fb_inj_audit["high_injury_uncertainty"],
            },
            "probabilities": stored.get("probabilities") or {},
            "markets": [],
            "reasons": [],
            "picks": fallback_picks,
            "market_summary": "",
            "market_analysis": [],
            "consensus": {},
            "line_history": stored.get("line_history"),
            "market_lines": stored.get("market_lines"),
            "covers": False,
            "two_picks": fallback_picks,
            "stats_available": bool(fb_features.get("home") and fb_features.get("away")),
            "prediction_lines_missing": {},
            "lines_recomputed_from_market": [],
            "stats_coverage": {},
            "injuries": [],
            "injury_audit": fb_inj_audit,
            "data_integrity": fb_integrity if _is_pre_game(game) else None,
            "clv": _frozen_clv_summary(stored),
            "frozen": 1,
            "frozen_at": stored.get("created_at"),
            "frozen_missing_overridden": True,  # Indica que usamos fallback
        }
    lines: Dict[str, float] = {}
    for key, column in (
        ("spread_home", "spread_line"),
        ("total", "total_line"),
        ("home_tt", "home_tt_line"),
        ("away_tt", "away_tt_line"),
    ):
        value = stored.get(column)
        if value is not None:
            lines[key] = float(value)
    # Proyección guardada (se necesita para market_probabilities)
    projection: Dict[str, Any] = {
        "exp_margin": float(stored.get("exp_margin") or 0),
        "exp_total": float(stored.get("exp_total") or 0),
        "home_pts": float(stored.get("home_pts") or 0),
        "away_pts": float(stored.get("away_pts") or 0),
    }
    features: Dict[str, Any] = copy.deepcopy(stored.get("features") or {})
    get_latest_injuries = getattr(db, "get_latest_injuries", None)
    if pre_game and callable(get_latest_injuries):
        for injury in get_latest_injuries(str(game["game_id"])) or []:
            team_abbr = normalize_abbr(injury.get("team_abbr"))
            side = (
                "home" if team_abbr == normalize_abbr(game.get("home_abbr"))
                else "away" if team_abbr == normalize_abbr(game.get("away_abbr"))
                else None
            )
            if side is None:
                continue
            team_features = features.setdefault(side, {})
            injury_rows = team_features.setdefault("injuries", [])
            name = normalize_player_name(injury.get("player_name") or "")
            existing = next(
                (
                    row for row in injury_rows
                    if isinstance(row, dict)
                    and normalize_player_name(row.get("player_name") or "") == name
                ),
                None,
            )
            if existing is None:
                injury_rows.append(dict(injury))
            else:
                for key, value in injury.items():
                    if value is not None:
                        existing[key] = value
    inj_audit = _injury_audit(features)
    projection["home_out_count"] = inj_audit["home_out_count"]
    projection["away_out_count"] = inj_audit["away_out_count"]
    projection["high_injury_uncertainty"] = inj_audit["high_injury_uncertainty"]
    # Líneas que faltaban en la foto guardada: si market_lines sí las tiene,
    # se recalculan solo para visualización, sin escribir la BD ni alterar
    # el snapshot almacenado.
    stored_missing_lines = {
        "spread_home": stored.get("spread_line") is None,
        "total": stored.get("total_line") is None,
        "home_tt": stored.get("home_tt_line") is None,
        "away_tt": stored.get("away_tt_line") is None,
    }
    odds: Dict[str, Dict[str, Any]] = {}
    for key, meta in (stored.get("odds") or {}).items():
        if isinstance(meta, dict) and (meta.get("odds") is not None or meta.get("odds_input")):
            odds[key] = {
                "odds": meta.get("odds"),
                "odds_input": meta.get("odds_input") or "",
            }

    # Discrepancia entre campos: la foto guardada puede no traer una línea
    # (partido liquidado sin guardar spread/total en `predictions`) aunque
    # `market_lines` sí la tenga (fuente real, congelada pre-partido). Se
    # reconstruye desde `market_lines` para no mostrar "Sin línea" espurio.
    raw_market_lines = db.get_market_lines(str(game["game_id"])) or {} if pre_game else {}
    if raw_market_lines:
        fallback_lines, fallback_odds = _market_inputs(raw_market_lines)
        for line_key, line_value in fallback_lines.items():
            lines[line_key] = line_value
        for odds_key, odds_value in fallback_odds.items():
            try:
                if float(odds_value.get("odds")) > 1.0:
                    odds[odds_key] = odds_value
            except (TypeError, ValueError):
                continue

    # Base recalculada con las líneas disponibles (incluidas las de market_lines
    # cuando faltaban en predictions). Luego se restauran las probabilidades
    # guardadas SOLO para mercados cuya línea sí venía en la predicción: si la
    # línea guardada era NULL, la probabilidad almacenada pudo calcularse con
    # una línea sugerida por el modelo y quedaba artificialmente cerca de 50%.
    probs = market_probabilities(projection, lines, weights, odds=odds)
    recomputed_line_markets = [
        key for key, missing in stored_missing_lines.items()
        if missing and lines.get(key) is not None
    ]
    probs["prediction_lines_missing"] = dict(stored_missing_lines)
    probs["lines_recomputed_from_market"] = recomputed_line_markets
    probs["lines"] = lines
    probs["market_lines"] = dict(lines)

    markets = _team_named_market_rows(
        game, build_market_rows(projection, probs, odds, weights)
    )
    if inj_audit["high_injury_uncertainty"] or inj_audit["lineup_uncertainty"]:
        for market_row in markets:
            market_row["injury_uncertainty"] = True
    data_integrity = _feature_data_integrity(features)
    if _is_pre_game(game):
        _apply_data_integrity(data_integrity, markets, [])
        _apply_playability_gate(markets)

    history = db.get_market_lines_history(str(game["game_id"]))
    consensus = db.get_market_consensus(str(game["game_id"]))
    home_injuries = [
        {**record, "team_abbr": game["home_abbr"]}
        for record in (features.get("home") or {}).get("injuries", [])
    ]
    away_injuries = [
        {**record, "team_abbr": game["away_abbr"]}
        for record in (features.get("away") or {}).get("injuries", [])
    ]
    raw_lines = raw_market_lines or _raw_lines_from_prediction(stored, lines, odds)
    covers = _covers_stats(db, game, features, history)
    two_picks = (
        _primary_market_picks(markets, projection, limit=2) or []
        if pre_game else _extract_frozen_picks(stored, game, weights)
    )
    if inj_audit["high_injury_uncertainty"] or inj_audit["lineup_uncertainty"]:
        for _p in two_picks:
            _p["injury_uncertainty"] = True
    if pre_game:
        _apply_data_integrity(data_integrity, markets, two_picks)
        _apply_playability_gate(two_picks)
    picks = _clear_picks(game, projection, probs, markets, lines)
    if pre_game:
        _apply_data_integrity(data_integrity, [], picks)
        _apply_playability_gate(picks)
    return {
        "features": features,
        "projection": projection,
        "probabilities": probs,
        "markets": markets,
        "reasons": explain_projection(features, projection) if features else [],
        "picks": picks,
        "market_summary": _market_summary(game, projection, probs, markets, lines),
        "market_analysis": _analyze_market_movements(
            history, consensus, projection, lines, odds
        ),
        "consensus": consensus,
        "line_history": history,
        "market_lines": raw_lines,
        "covers": covers,
        "two_picks": two_picks,
        "data_integrity": data_integrity if pre_game else None,
        "stats_available": bool(features.get("home") and features.get("away")),
        "prediction_lines_missing": dict(stored_missing_lines),
        "lines_recomputed_from_market": recomputed_line_markets,
        "stats_coverage": {},
        "injuries": home_injuries + away_injuries,
        "injury_audit": inj_audit,
        "clv": _frozen_clv_summary(stored, raw_market_lines, history),
        "frozen": True,
        "frozen_at": stored.get("created_at"),
    }


def _line_movement(line_history: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Movimiento de línea Apertura → Actual para Spread y Total.
    Respeta congelamiento: en live/final se muestra la última línea guardada
    (el history ya no cambia porque las líneas quedan congeladas).
    """
    result: Dict[str, Any] = {"spread": None, "total": None}
    if not line_history:
        return result

    def _first_last(market: str, selection: str):
        rows = [h for h in line_history
                if h.get("market") == market and h.get("selection") == selection
                and h.get("line") is not None]
        if not rows:
            return None
        rows.sort(key=lambda x: x.get("snapshot_ts", ""))
        return rows[0], rows[-1]

    sp = _first_last("spread", "home")
    if sp:
        open_line, cur = sp
        result["spread"] = {
            "open": round(float(open_line["line"]), 2),
            "current": round(float(cur["line"]), 2),
            "delta": round(float(cur["line"]) - float(open_line["line"]), 2),
        }
    tot = _first_last("total", "over")
    if tot:
        open_line, cur = tot
        result["total"] = {
            "open": round(float(open_line["line"]), 2),
            "current": round(float(cur["line"]), 2),
            "delta": round(float(cur["line"]) - float(open_line["line"]), 2),
        }
    return result


def _l10_trends(db: Any, abbr: str, game_date: Optional[str]) -> Dict[str, Any]:
    """Resumen L10 (SU/ATS/O/U) de los últimos 10 partidos del equipo."""
    games = db.get_team_recent_games(abbr, game_date, limit=10)
    if not games:
        return {"gp": 0, "su": "0-0", "ats": "0-0", "ou": "0-0", "games": []}

    def _count(key: str, order: str) -> str:
        w = sum(1 for g in games if g.get(key) == order[0])
        l = sum(1 for g in games if g.get(key) == order[1])
        p = sum(1 for g in games if g.get(key) == "P")
        return f"{w}-{l}" + (f"-{p}" if p else "")

    return {
        "gp": len(games),
        "su": _count("su", "WL"),
        "ats": _count("ats", "WL"),
        "ou": _count("ou", "OU"),   # over-under
        "games": games,
    }


def _four_factors_compare(features: Dict[str, Any]) -> Dict[str, Any]:
    """Comparativa compacta de Four Factors / eficiencias visitante vs local."""
    h = features.get("home") or {}
    a = features.get("away") or {}

    def _row(label: str, av: Any, hv: Any, fmt=str) -> Dict[str, Any]:
        return {"label": label, "away": fmt(av), "home": fmt(hv)}

    def _num(v, d=1):
        try:
            return f"{float(v):.{d}f}"
        except (TypeError, ValueError):
            return "—"

    return {
        "rows": [
            _row("AdjORtg", a.get("ortg"), h.get("ortg"), lambda v: _num(v, 1)),
            _row("AdjDRtg", a.get("drtg"), h.get("drtg"), lambda v: _num(v, 1)),
            _row("ExpPace", a.get("pace"), h.get("pace"), lambda v: _num(v, 1)),
            _row("eFG%", a.get("efg_pct"), h.get("efg_pct"), lambda v: _num(v, 1)),
            _row("TOV%", a.get("tov_pct"), h.get("tov_pct"), lambda v: _num(v, 1)),
            _row("ORB%", a.get("orb_pct"), h.get("orb_pct"), lambda v: _num(v, 1)),
            _row("FTr", a.get("ft_rate"), h.get("ft_rate"), lambda v: _num(v, 1)),
        ]
    }


def _h2h_and_situational(db: Any, game: Dict[str, Any],
                         home_stats: Optional[Dict[str, Any]] = None,
                         away_stats: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Contexto adicional sin saturar la pizarra:
    - H2H: enfrentamientos directos (SU/ATS/O/U, últimos cruces, promedios).
    - Situacional: husos horarios y secuencia de viaje (Away-Home/Away-Away/Home-Away)
      combinado con días de descanso reales.
    """
    from config import team_timezone, TZ_ORDER

    home = str(game.get("home_abbr") or "")
    away = str(game.get("away_abbr") or "")
    gdate = game.get("game_date")
    home_stats = home_stats or {}
    away_stats = away_stats or {}

    h2h = db.get_h2h(away, home, gdate)

    def _team_ctx(abbr: str, stats: Dict[str, Any]) -> Dict[str, Any]:
        rest = stats.get("rest_days", game.get(f"{'home' if abbr == home else 'away'}_rest"))
        recent = db.get_team_recent_games(abbr, gdate, limit=2)
        if not recent:
            seq = "sin-datos"
        else:
            last_home = recent[0].get("home")
            prev_home = recent[1].get("home") if len(recent) > 1 else None
            if last_home is True and prev_home is False:
                seq = "Away-Home"
            elif last_home is False and prev_home is False:
                seq = "Away-Away"
            elif last_home is True and prev_home is True:
                seq = "Home-Home"
            elif last_home is False and prev_home is True:
                seq = "Home-Away"
            else:
                seq = "Away-Home" if last_home else "Home-Away"
        return {"rest": rest, "tz": team_timezone(abbr), "sequence": seq}

    home_ctx = _team_ctx(home, home_stats)
    away_ctx = _team_ctx(away, away_stats)

    away_tz = TZ_ORDER.get(away_ctx["tz"], 0)
    home_tz = TZ_ORDER.get(home_ctx["tz"], 0)
    tz_cross = away_tz - home_tz
    tz_gap = abs(tz_cross)
    tz_label = "mismo huso" if tz_gap == 0 else (
        f"cruce {tz_gap} huso(s) ({away_ctx['tz']}→{home_ctx['tz']})"
    )

    # Penalización por viaje/cruce (solo margen, no total).
    travel_penalty = 0.0
    if tz_gap >= 2:
        travel_penalty += 0.25 * (tz_gap - 1)
    if away_ctx["sequence"] == "Away-Away":
        travel_penalty += 0.30
    if isinstance(away_ctx["rest"], int) and away_ctx["rest"] <= 1:
        travel_penalty += 0.20
    travel_penalty = round(min(travel_penalty, 1.0), 2)

    return {
        "h2h": h2h,
        "away": away_ctx,
        "home": home_ctx,
        "tz_cross": tz_cross,
        "tz_gap": tz_gap,
        "tz_label": tz_label,
        "travel_penalty": travel_penalty,
    }


def _covers_stats(db: Any, game: Dict[str, Any],
                  features: Dict[str, Any],
                  line_history: List[Dict[str, Any]],
                  situational: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Bloques inspirados en Covers NBA (100% mercados de equipo):
    récords SU/ATS/O/U, movimiento de línea y tendencias L10 + Four Factors.
    """
    home = str(game.get("home_abbr") or "")
    away = str(game.get("away_abbr") or "")
    gdate = game.get("game_date")
    if situational is None:
        situational = _h2h_and_situational(db, game)
    return {
        "home": {
            "records": db.get_team_records(home, gdate),
            "l10": _l10_trends(db, home, gdate),
        },
        "away": {
            "records": db.get_team_records(away, gdate),
            "l10": _l10_trends(db, away, gdate),
        },
        "line_movement": _line_movement(line_history),
        "four_factors": _four_factors_compare(features),
        "h2h": situational["h2h"],
        "situational": {
            "away": situational["away"],
            "home": situational["home"],
            "tz_cross": situational["tz_cross"],
            "tz_gap": situational["tz_gap"],
            "tz_label": situational["tz_label"],
            "travel_penalty": situational["travel_penalty"],
        },
    }


def _pick_result_from_scores(market: str, selection: str, line: Optional[float],
                             home_score: Any, away_score: Any) -> Optional[str]:
    """Liquida un pick contra el marcador final. Devuelve 'hit'/'miss'/'push' o
    None si no hay marcador o falta la línea real del mercado."""
    if home_score is None or away_score is None:
        return None
    try:
        hs = float(home_score)
        as_ = float(away_score)
    except (TypeError, ValueError):
        return None
    if market == "total":
        if line is None:
            return None
        actual = hs + as_
        if actual == float(line):
            return "push"
        over = actual > float(line)
        return "hit" if ((selection == "over" and over) or (selection == "under" and not over)) else "miss"
    if market == "spread":
        if line is None:
            return None
        # `line` es la línea del lado elegido (home/away). Se normaliza a
        # perspectiva local para evaluar la cobertura.
        home_line = float(line) if selection == "home" else -float(line)
        adj = (hs - as_) + home_line
        if adj == 0:
            return "push"
        home_covers = adj > 0
        return "hit" if ((selection == "home" and home_covers) or (selection == "away" and not home_covers)) else "miss"
    if market == "ml":
        if hs == as_:
            return "push"
        home_win = hs > as_
        return "hit" if ((selection == "home" and home_win) or (selection == "away" and not home_win)) else "miss"
    return None


def effective_prediction_lines(db: Any, pred: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Rellena spread/total/tt de una fila de `predictions` desde `market_lines`
    cuando falten (discrepancia entre campos). Devuelve una copia enriquecida."""
    if not pred:
        return pred
    out = dict(pred)
    if (out.get("spread_line") is None or out.get("total_line") is None
            or out.get("home_tt_line") is None or out.get("away_tt_line") is None):
        get_lines = getattr(db, "get_market_lines", None)
        raw = {}
        if get_lines is not None:
            try:
                raw = get_lines(str(out.get("game_id"))) or {}
            except Exception:
                raw = {}
        if raw:
            fallback_lines, _ = _market_inputs(raw)
            if out.get("spread_line") is None and fallback_lines.get("spread_home") is not None:
                out["spread_line"] = fallback_lines["spread_home"]
            if out.get("total_line") is None and fallback_lines.get("total") is not None:
                out["total_line"] = fallback_lines["total"]
            if out.get("home_tt_line") is None and fallback_lines.get("home_tt") is not None:
                out["home_tt_line"] = fallback_lines["home_tt"]
            if out.get("away_tt_line") is None and fallback_lines.get("away_tt") is not None:
                out["away_tt_line"] = fallback_lines["away_tt"]
    return out


def two_picks_from_prediction(
    pred: Optional[Dict[str, Any]],
    home: Optional[str] = None,
    away: Optional[str] = None,
    weights: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Devuelve EXACTAMENTE 2 picks por partido desde una fila de `predictions`:
    1) Total (ALTA/BAJA) con línea real; 2) mejor Lado por EV crudo máximo
    entre los 4 candidatos de equipo (ML home/away, Spread home/away; sin
    EV en ninguno, Moneyline favorito). Determinista y con `result` liquidado
    cuando hay marcador. Es la fuente única usada por la tarjeta,
    Rendimiento y Aprendizaje para que no haya contradicciones entre vistas."""
    if not pred:
        return []
    home = home or pred.get("home_abbr") or "LOCAL"
    away = away or pred.get("away_abbr") or "VISITANTE"

    def _prob(*keys: str) -> Optional[float]:
        for key in keys:
            value = pred.get(key)
            if value is not None:
                calibrated = calibrate_probability(value)
                if calibrated is not None:
                    return float(calibrated)
        return None

    def _as_map(value: Any) -> Dict[str, Any]:
        # Las filas crudas de SQLite traen ev/odds como JSON texto
        # (columnas ev_json/odds_json); las rutas via Database ya dan dict.
        return _json_map(value)

    ev_map = _as_map(pred.get("ev")) or _as_map(pred.get("ev_json"))

    def _ev(key: str) -> Optional[float]:
        # ev_json se guarda como fracción decimal (-0.054 => -5.4%); el
        # snapshot oficial es autoritativo y no se recalcula en vivo.
        return _ev_as_pct(ev_map.get(key))

    odds_map = _as_map(pred.get("odds")) or _as_map(pred.get("odds_json"))

    def _odds_for(market: str, selection: str) -> Optional[float]:
        raw = odds_map.get(f"{market}:{selection}") if isinstance(odds_map, dict) else None
        if isinstance(raw, dict):
            raw = raw.get("odds")
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return None
        return value if value > 1.0 else None

    def _computed_ev(prob: Optional[float], odds: Optional[float], line: Optional[float], kind: str) -> Optional[float]:
        if prob is None or odds is None:
            return None
        p_push = 0.0
        if line is not None and abs(float(line) - round(float(line))) < 1e-9:
            p_push = 0.035 if kind == "spread" else 0.030 if kind == "total" else 0.0
        per_unit = ev_per_unit(float(prob), float(odds), p_push)
        return round(per_unit * 100.0, 1) if per_unit is not None else None

    def _ev_or_computed(key: str, prob: Optional[float], odds: Optional[float],
                        line: Optional[float], kind: str) -> Optional[float]:
        if odds is None:
            return None
        stored_ev = _ev(key)
        if stored_ev is not None:
            return stored_ev
        return _computed_ev(prob, odds, line, kind)

    exp_total_v = float(pred.get("exp_total") or 0.0)
    exp_margin_v = float(pred.get("exp_margin") or 0.0)
    total_line = pred.get("total_line")
    total_line_is_model = total_line is None and exp_total_v > 0
    if total_line_is_model:
        total_line = math.floor(exp_total_v) + 0.5

    # Las probs guardadas pueden ser viejas: si al guardar no habia linea
    # de mercado, se calcularon contra la linea sugerida por el modelo
    # (~50% siempre) y un backfill posterior solo relleno la columna de
    # linea. Recalcular desde la proyeccion guardada + lineas efectivas
    # (solo lectura) para que ML/Spread compitan con probs reales.
    _recomputed: Dict[str, Any] = {}
    try:
        if pred.get("exp_margin") is not None and pred.get("exp_total") is not None:
            _proj = {
                "exp_margin": float(pred.get("exp_margin") or 0.0),
                "exp_total": float(pred.get("exp_total") or 0.0),
                "home_pts": float(pred.get("home_pts") or 0.0),
                "away_pts": float(pred.get("away_pts") or 0.0),
                "possessions": pred.get("home_poss") or pred.get("away_poss"),
            }
            _lines_r: Dict[str, float] = {}
            if pred.get("spread_line") is not None:
                _lines_r["spread_home"] = float(pred["spread_line"])
            if total_line is not None and not total_line_is_model:
                _lines_r["total"] = float(total_line)
            if pred.get("home_tt_line") is not None:
                _lines_r["home_tt"] = float(pred["home_tt_line"])
            if pred.get("away_tt_line") is not None:
                _lines_r["away_tt"] = float(pred["away_tt_line"])
            _recomputed = market_probabilities(_proj, _lines_r, weights, odds=odds_map or None) or {}
    except Exception:
        _recomputed = {}

    def _prob_r(key: str, stored_key: str) -> Optional[float]:
        v = _recomputed.get(key)
        if v is not None:
            return calibrate_probability(v)
        return _prob(stored_key)

    over_p, under_p = shrunk_pair(
        _prob_r("over", "prob_over"), _prob_r("under", "prob_under"),
        _odds_for("total", "over"), _odds_for("total", "under"), "total",
    )
    ml_home_p, ml_away_p = shrunk_pair(
        _prob_r("ml_home", "prob_home_ml"), _prob_r("ml_away", "prob_away_ml"),
        _odds_for("ml", "home"), _odds_for("ml", "away"), "ml",
    )
    sp_home_p, sp_away_p = shrunk_pair(
        _prob_r("spread_home", "prob_home_spread"), _prob_r("spread_away", "prob_away_spread"),
        _odds_for("spread", "home"), _odds_for("spread", "away"), "spread",
    )

    home_score = pred.get("actual_home_score")
    away_score = pred.get("actual_away_score")
    picks: List[Dict[str, Any]] = []

    def _novig(prob_p, odds_p, odds_o):
        if odds_p and odds_o and float(odds_p) > 1.0 and float(odds_o) > 1.0:
            ia, ib = 1.0 / float(odds_p), 1.0 / float(odds_o)
            return ia / (ia + ib) if (ia + ib) > 0 else None
        if odds_p and float(odds_p) > 1.0:
            return 1.0 / float(odds_p)
        return None

    # Candidatos para la FUENTE UNICA _primary_market_picks (misma regla
    # que la tarjeta del dashboard desde Fase 8): slot side ML/Spread por
    # valor + slot total/team_totals. Sin probs no se inventa pick.
    candidates: List[Dict[str, Any]] = []
    if total_line is not None:
        for _sel, _p in (("over", over_p), ("under", under_p)):
            if _p is None:
                continue
            _odds = _odds_for("total", _sel)
            _opp = _odds_for("total", "under" if _sel == "over" else "over")
            _nv = _novig(_p, _odds, _opp)
            candidates.append({
                "market": "total", "selection": _sel,
                "label": f"{_sel.upper()} {float(total_line):.1f}",
                "prob": 0.5 if total_line_is_model else _p,
                "odds": None if total_line_is_model else _odds,
                "line": float(total_line),
                "ev_pct": None if total_line_is_model else _ev_or_computed(
                    f"total:{_sel}", _p, _odds, total_line, "total"),
                "edge_novig": (_p - _nv) if _nv is not None else None,
                "model_delta": (exp_total_v - float(total_line)) * (1.0 if _sel == "over" else -1.0),
                "market_line": False if total_line_is_model else float(total_line),
                "line_source": "model" if total_line_is_model else "market",
                "result": _pick_result_from_scores("total", _sel, total_line, home_score, away_score),
            })

    # 2) Mejor Lado: maximo EV crudo entre los 4 candidatos de equipo
    #    (ML home/away + Spread home/away), en igualdad de condiciones.
    #    Antes solo competia el favorito de cada mercado: el ML underdog
    #    con valor quedaba fuera siempre y el favorito ML (cuota corta,
    #    EV casi siempre negativo) perdia contra el spread. EV crudo =
    #    prob x cuota sin cap ni gate de edge; desempate: mayor prob.
    #    Sin EV en ningun candidato (sin cuotas): ML favorito por prob.
    side_candidates = []
    for _sel, _p in (("home", ml_home_p), ("away", ml_away_p)):
        _odds = _odds_for("ml", _sel)
        side_candidates.append({
            "market": "ml",
            "selection": _sel,
            "label": f"{home if _sel == 'home' else away} Moneyline",
            "prob": _p,
            "odds": _odds,
            "line": None,
            "ev_pct": _ev_or_computed(f"ml:{_sel}", _p, _odds, None, "ml"),
            "result": _pick_result_from_scores("ml", _sel, None, home_score, away_score),
        })
    spread_line = pred.get("spread_line")
    if spread_line is not None:
        for _sel, _p in (("home", sp_home_p), ("away", sp_away_p)):
            _line = float(spread_line) if _sel == "home" else -float(spread_line)
            _odds = _odds_for("spread", _sel)
            side_candidates.append({
                "market": "spread",
                "selection": _sel,
                "label": f"{home if _sel == 'home' else away} Spread {_line:+.1f}",
                "prob": _p,
                "odds": _odds,
                "line": _line,
                "ev_pct": _ev_or_computed(f"spread:{_sel}", _p, _odds, _line, "spread"),
                "result": _pick_result_from_scores("spread", _sel, _line, home_score, away_score),
            })

    # Enriquecer lados con edge/delta para la fuente unica y sumar TTs.
    for _c in side_candidates:
        _mkt, _sel = _c.get("market"), _c.get("selection")
        _opp_sel = "away" if _sel == "home" else "home"
        _opp_odds = _odds_for(str(_mkt), _opp_sel)
        _nv = _novig(_c.get("prob"), _c.get("odds"), _opp_odds)
        _c["edge_novig"] = (_c["prob"] - _nv) if (_nv is not None and _c.get("prob") is not None) else None
        if _mkt == "spread" and spread_line is not None:
            _d = exp_margin_v - float(spread_line)
            _c["model_delta"] = _d if _sel == "home" else -_d
            _c["market_line"] = float(spread_line)
        candidates.append(_c)
    for _mk, _lk, _pk_o, _pk_u, _score in (
        ("tt_home", "home_tt_line", "prob_home_tt_over", "prob_home_tt_under", home_score),
        ("tt_away", "away_tt_line", "prob_away_tt_over", "prob_away_tt_under", away_score),
    ):
        _line = pred.get(_lk)
        if _line is None:
            continue
        _po, _pu = shrunk_pair(
            _prob_r(f"{_mk}_over", _pk_o), _prob_r(f"{_mk}_under", _pk_u),
            _odds_for(_mk, "over"), _odds_for(_mk, "under"), _mk,
        )
        _exp_team = float(pred.get("home_pts") or 0.0) if _mk == "tt_home" else float(pred.get("away_pts") or 0.0)
        for _sel, _p in (("over", _po), ("under", _pu)):
            if _p is None:
                continue
            _odds = _odds_for(_mk, _sel)
            _opp = _odds_for(_mk, "under" if _sel == "over" else "over")
            _nv = _novig(_p, _odds, _opp)
            _res = None
            if _score is not None:
                _res = "push" if float(_score) == float(_line) else (
                    "hit" if (float(_score) > float(_line)) == (_sel == "over") else "miss")
            candidates.append({
                "market": _mk, "selection": _sel,
                "label": f"{_sel.upper()} {float(_line):.1f}",
                "prob": _p, "odds": _odds, "line": float(_line),
                "ev_pct": _ev_or_computed(f"{_mk}:{_sel}", _p, _odds, _line, _mk),
                "edge_novig": (_p - _nv) if _nv is not None else None,
                "model_delta": (_exp_team - float(_line)) * (1.0 if _sel == "over" else -1.0),
                "market_line": float(_line),
                "result": _res,
            })

    # Seleccion UNICA compartida con la tarjeta (Fase 8): slot side
    # ML/Spread por valor + slot total/team_totals, top 2 por support score.
    for _c in candidates:
        _ev_capped, _lbl_capped, _above_cap = _apply_ev_cap(_c.get("ev_pct"), _c.get("label"), weights)
        _c["ev_pct"] = _ev_capped
        _c["label"] = _lbl_capped
        if _above_cap:
            _c["informational"] = True
    primaries = _primary_market_picks(
        candidates,
        {"exp_margin": exp_margin_v, "exp_total": exp_total_v},
        limit=2,
    )
    out: List[Dict[str, Any]] = []
    for _pr in primaries:
        _match = next(
            (c for c in candidates
             if c.get("market") == _pr.get("market") and c.get("selection") == _pr.get("selection")),
            None,
        )
        if _match is None:
            continue
        out.append({
            "market": _match.get("market"), "selection": _match.get("selection"),
            "label": _match.get("label"), "prob": _match.get("prob"),
            "odds": _match.get("odds"), "line": _match.get("line"),
            "ev_pct": _match.get("ev_pct"), "result": _match.get("result"),
            "edge_novig": _match.get("edge_novig"),
            "model_delta": _match.get("model_delta"),
            "market_line": _match.get("market_line"),
            "line_source": _match.get("line_source"),
            "informational": bool(_match.get("informational")),
            "pick_status": _match.get("pick_status"),
            "odds_pending": bool(_match.get("odds_pending")),
            "ev_pending": bool(_match.get("ev_pending")),
        })
    # Transparencia: EV del mercado de lado alternativo (ML si gano Spread
    # y viceversa) sobre el pick de lado elegido, sin cambiar el resultado.
    for _entry in out:
        if _entry.get("market") in ("ml", "spread"):
            _others = [p for p in side_candidates
                       if p.get("market") != _entry.get("market") and p.get("ev_pct") is not None]
            _entry["alt_market"] = _others[0]["market"] if _others else None
            _entry["alt_market_ev_pct"] = (
                round(max(float(p["ev_pct"]) for p in _others), 1) if _others else None)
            break
    # Fallback: si no hay candidatos que pasen los filtros pero hay datos
    # disponibles, devolver los mejores 2 ordenados por support_score.
    # Esto garantiza que SIEMPRE haya al menos 2 picks (Total + lado) cuando
    # haya datos de proyección, incluso sin cuotas de mercado o con EV negativo.
    if not out and candidates:
        _fb = sorted(candidates, key=_pick_support_score, reverse=True)[:2]
        for _c in _fb:
            _no_odds = _c.get("odds") is None
            out.append({
                "market": _c.get("market"), "selection": _c.get("selection"),
                "label": _c.get("label"), "prob": _c.get("prob"),
                "odds": _c.get("odds"), "line": _c.get("line"),
                "ev_pct": None if _no_odds else _c.get("ev_pct"),
                "result": _c.get("result"),
                "edge_novig": _c.get("edge_novig"),
                "model_delta": _c.get("model_delta"),
                "market_line": _c.get("market_line"),
                "line_source": _c.get("line_source"),
                "informational": True,
                "pick_status": _c.get("pick_status"),
                "odds_pending": True if _no_odds else bool(_c.get("odds_pending")),
                "ev_pending": True if _no_odds else bool(_c.get("ev_pending")),
            })
    return out


def _two_best_picks(game: Dict[str, Any], projection: Dict[str, Any],
                    probs: Dict[str, Any], markets: List[Dict[str, Any]],
                    lines: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    Exactamente 2 picks principales por partido (mercados de equipo).

    Fuente UNICA de seleccion: _primary_market_picks (slot side ML/Spread
    por valor con score comun + slot total/team_totals), la misma que usa
    la tarjeta y, tras esta fase, Rendimiento/Aprendizaje en liquidado.
    """
    def _prob(m):
        v = m.get("prob")
        return float(v) if v is not None else -1.0

    spread_sides = [m for m in markets if m.get("market") == "spread" and m.get("market_line")]
    ml_sides = [m for m in markets if m.get("market") == "ml"]
    side_rows = list(ml_sides) + list(spread_sides)

    def _raw_ev(m):
        # Recalcula EV desde la probabilidad mostrada y la cuota, para mantener
        # consistente la selección del mercado lateral.
        if not m:
            return None
        try:
            ev = ev_per_unit(float(m.get("prob") or 0.0), m.get("odds"), float(m.get("push") or 0.0))
        except Exception:
            ev = None
        if ev is not None:
            return round(ev * 100.0, 1)
        return m.get("ev_pct")

    primaries = _primary_market_picks(markets, projection, limit=2)
    out = []
    for pick_row in primaries:
        out.append({"market": pick_row.get("market"), "selection": pick_row.get("selection"),
                    "label": pick_row.get("label"), "prob": pick_row.get("prob"),
                    "odds": pick_row.get("odds"), "line": pick_row.get("line"),
                    "ev_pct": pick_row.get("ev_pct"),
                    # Campos que _primary_market_picks necesita si el detalle
                    # vuelve a cribar estas filas (sin ellos el ticket quedaba vacio)
                    "edge_novig": pick_row.get("edge_novig"),
                    "model_delta": pick_row.get("model_delta"),
                    "market_line": pick_row.get("market_line"),
                    "line_source": pick_row.get("line_source"),
                    "informational": bool(pick_row.get("informational")),
                    "pick_status": pick_row.get("pick_status"),
                    "odds_pending": bool(pick_row.get("odds_pending")),
                    "ev_pending": bool(pick_row.get("ev_pending"))})
    # Transparencia: EV crudo del mercado de lado alternativo (ML si gano
    # Spread y viceversa) sobre el pick de lado elegido.
    for entry in out:
        if entry.get("market") in ("ml", "spread"):
            _alt_rows = [m for m in side_rows
                         if m.get("market") != entry.get("market") and _raw_ev(m) is not None]
            entry["alt_market"] = (_alt_rows[0].get("market") if _alt_rows else None)
            entry["alt_market_ev_pct"] = (
                round(max(float(_raw_ev(m)) for m in _alt_rows), 1) if _alt_rows else None)
            break
    return out


def _overlay_boxscore_history(db: Any, stats: Dict[str, Any], abbr: str,
                              game_date: Optional[str]) -> Dict[str, Any]:
    """Superpone splits/FF reales desde historial finalizado con boxscore.

    Usa Database.get_team_game_history (as-of estricto: game_date < fecha
    del partido) y el mismo agregador que training
    (model_engine.aggregate_team_windows). Solo pisa las claves de la
    ventana cuando hay >=3 partidos con posesiones calculables; en caso
    contrario devuelve las stats cacheadas (ESPN) intactas. Nunca
    inventa splits: sin boxscores, el fallback es el cache actual.
    """
    getter = getattr(db, "get_team_game_history", None)
    if not callable(getter):
        return stats
    try:
        rows = getter(abbr, game_date, 82)
    except Exception:
        return stats
    target = normalize_abbr(abbr)
    records: List[Dict[str, Any]] = []
    for row in reversed(list(rows or [])):  # cronologico ascendente
        totals_by_team = team_totals_from_boxscore(row.get("boxscore") or {})
        mine = totals_by_team.get(target)
        if not mine or possessions_from_totals(mine) is None:
            continue
        is_home = normalize_abbr(str(row.get("home_abbr") or "")) == target
        opp_abbr = normalize_abbr(str(row.get("away_abbr") if is_home else row.get("home_abbr")) or "")
        records.append({
            "game_date": row.get("game_date"),
            "venue": "home" if is_home else "away",
            "points_for": row.get("home_score") if is_home else row.get("away_score"),
            "points_against": row.get("away_score") if is_home else row.get("home_score"),
            "totals_for": mine,
            "totals_against": totals_by_team.get(opp_abbr),
            "minutes": game_minutes(row),
        })
    if len(records) < 3:
        return stats
    agg = aggregate_team_windows(records)
    if not agg or int(agg.get("poss_gp") or 0) < 3:
        return stats
    merged = {**stats}
    for key, value in agg.items():
        if value is not None:
            merged[key] = value
    merged["source"] = "boxscore_history"
    return merged


def _enrich_injuries_with_usage(db: Any, injuries: List[Dict[str, Any]],
                                game_date: Optional[str]) -> List[Dict[str, Any]]:
    """Impacto por uso real cuando hay historial as-of del jugador.

    Por equipo se agrega el historial finalizado previo (get_team_game_
    history, game_date < fecha del partido: sin fuga) una sola vez. Si el
    agregado alcanza la muestra minima, se reemplazan impact/off/def por
    el perfil por uso (vs. reemplazo) y el contexto queda marcado
    usage_source=boxscore_history. Sin historial suficiente se conserva
    tal cual la estimacion por estatus del registro (fallback explicito).
    No escribe en injuries_log: solo enriquece la lista en memoria.
    """
    getter = getattr(db, "get_team_game_history", None)
    if not callable(getter):
        return injuries
    cache: Dict[str, Dict[str, Any]] = {}
    out: List[Dict[str, Any]] = []
    for inj in list(injuries or []):
        abbr = normalize_abbr(str(inj.get("team_abbr") or ""))
        if not abbr:
            out.append(inj)
            continue
        if abbr not in cache:
            try:
                rows = getter(abbr, game_date, 82)
            except Exception:
                rows = []
            cache[abbr] = aggregate_player_usage(rows or [], abbr, before_date=game_date)
        agg = cache[abbr].get(normalize_player_name(inj.get("player_name")))
        prof = usage_injury_profile(agg) if agg else None
        if not prof:
            out.append(inj)
            continue
        ctx = {**(inj.get("player_context") or {}), **(prof.get("player_context") or {})}
        out.append({
            **inj,
            "impact_pts": prof["impact_pts"],
            "off_impact_pts": prof["off_impact_pts"],
            "def_impact_pts": prof["def_impact_pts"],
            "minutes_per_game": ctx.get("minutes_per_game"),
            "player_context": ctx,
        })
    return out


def analyze_game(db: Any, game: Dict[str, Any], ro_adapter: Optional[_ROAdapter] = None) -> Dict[str, Any]:
    """Analiza un partido y devuelve predicciones, probabilidades, picks y explicación."""
    if ro_adapter is not None:
        db = ro_adapter
    weights = db.get_active_weights() or DEFAULT_WEIGHTS
    stored = db.get_prediction(str(game["game_id"])) if game.get("game_id") else None
    # Partido ya iniciado: se devuelve la foto pre-partido tal cual, para que el
    # pick no cambie mientras el marcador avanza.
    if not _is_pre_game(game) and stored and stored.get("exp_margin") is not None:
        return _frozen_analysis(db, game, stored, weights)
    home_stats = db.get_team_stats(game["home_abbr"], game.get("game_date")) or {}
    away_stats = db.get_team_stats(game["away_abbr"], game.get("game_date")) or {}
    # Splits reales as-of desde boxscores almacenados cuando haya historial
    # (mismo agregador que training); si no, queda el cache ESPN tal cual.
    home_stats = _overlay_boxscore_history(db, home_stats, game["home_abbr"], game.get("game_date"))
    away_stats = _overlay_boxscore_history(db, away_stats, game["away_abbr"], game.get("game_date"))
    source_stats = {"home": home_stats, "away": away_stats}
    participating_teams = {
        normalize_abbr(game.get("home_abbr")),
        normalize_abbr(game.get("away_abbr")),
    }
    injuries = [
        injury for injury in db.get_latest_injuries(str(game["game_id"]))
        if normalize_abbr(injury.get("team_abbr")) in participating_teams
    ]
    # Impacto por uso/minutos reales cuando el historial as-of lo permite;
    # sin muestra se mantiene la estimacion por estatus del registro.
    injuries = _enrich_injuries_with_usage(db, injuries, game.get("game_date"))
    raw_lines = db.get_market_lines(str(game["game_id"]))
    lines, odds = _market_inputs(raw_lines)
    
    # Get consensus lines from multiple bookmakers
    consensus = db.get_market_consensus(str(game["game_id"]))
    if consensus:
        # Use consensus lines as primary if available
        for key, data in consensus.items():
            if key == "spread_home" and data.get("consensus_line") is not None:
                lines["spread_home"] = data["consensus_line"]
            elif key in ("total", "home_tt", "away_tt") and data.get("consensus_line") is not None:
                lines[key] = data["consensus_line"]
    
    # Get line movement history
    line_history = db.get_market_lines_history(str(game["game_id"]))
    
    home_stats = {**home_stats, **_team_rest(db, game, game["home_abbr"])}
    away_stats = {**away_stats, **_team_rest(db, game, game["away_abbr"])}
    # Contexto situacional (husos + secuencia de viaje) combinado con descanso real.
    situational = _h2h_and_situational(db, game, home_stats, away_stats)
    feature_game = dict(game)
    feature_game["home_rest"] = home_stats.get("rest_days", game.get("home_rest"))
    feature_game["away_rest"] = away_stats.get("rest_days", game.get("away_rest"))
    feature_game["home_b2b"] = home_stats.get("b2b", game.get("home_b2b", 0))
    feature_game["away_b2b"] = away_stats.get("b2b", game.get("away_b2b", 0))
    feature_game["away_travel_penalty"] = situational.get("travel_penalty", 0.0)
    features = build_features(home_stats, away_stats, feature_game, injuries, weights)
    projection = project(features, weights)
    # Ajuste situacional por viaje/cruce de husos: solo margen, zero-sum (no sesga
    # el total). El visitante que cruza husos / viene de Away-Away rinde algo menos.
    travel_penalty = float(situational.get("travel_penalty") or 0.0)
    if travel_penalty:
        adj = travel_penalty / 2.0
        projection["home_pts"] = round(float(projection["home_pts"]) + adj, 2)
        projection["away_pts"] = round(float(projection["away_pts"]) - adj, 2)
        projection["exp_margin"] = round(projection["home_pts"] - projection["away_pts"], 2)
        # exp_total permanece constante (zero-sum).
    probabilities = market_probabilities(projection, lines, weights, odds=odds)
    try:
        from training_engine import market_confidence_factors
        market_factors = market_confidence_factors(db)
    except Exception:
        market_factors = {}
    markets = build_market_rows(projection, probabilities, odds, weights,
                                market_factors=market_factors)
    markets = _team_named_market_rows(game, markets)
    # El snapshot almacenado es autoritativo: si la predicción trae EV/cuotas
    # oficiales, se muestran tal cual (no se recalcula ni se infla en vivo).
    _stored_odds_map = {}
    _stored_ev_map = {}
    if stored:
        _stored_odds_map = _json_map(stored.get("odds")) or _json_map(stored.get("odds_json"))
        _stored_ev_map = _json_map(stored.get("ev")) or _json_map(stored.get("ev_json"))
    if _stored_ev_map or _stored_odds_map:
        for row in markets:
            key = row.get("key")
            if not key:
                continue
            ev_pct = _ev_as_pct(_stored_ev_map.get(key)) if _stored_ev_map else None
            if ev_pct is not None:
                row["ev_pct"] = ev_pct
                row["ev"] = ev_pct / 100.0
            raw_odds = _stored_odds_map.get(key) if _stored_odds_map else None
            if isinstance(raw_odds, dict):
                raw_odds = raw_odds.get("odds")
            try:
                odds_val = float(raw_odds)
            except (TypeError, ValueError):
                odds_val = None
            if odds_val is not None and odds_val > 1.0:
                row["odds"] = round(odds_val, 2)
    data_integrity = _data_integrity(home_stats, away_stats)
    features["data_integrity"] = data_integrity
    _apply_data_integrity(data_integrity, markets, [])
    reasons = explain_projection(features, projection)
    picks = _clear_picks(game, projection, probabilities, markets, lines)
    _apply_data_integrity(data_integrity, [], picks)
    market_summary = _market_summary(game, projection, probabilities, markets, lines)
    
    # Enhanced market analysis
    market_analysis = _analyze_market_movements(line_history, consensus, projection, lines, odds)
    
    stats_available = bool(home_stats.get("gp") and away_stats.get("gp"))
    if not stats_available:
        for pick in picks:
            pick["confidence"] = "Limitada"
    home_injuries = [
        {**record, "team_abbr": game["home_abbr"]}
        for record in features.get("home", {}).get("injuries", [])
    ]
    away_injuries = [
        {**record, "team_abbr": game["away_abbr"]}
        for record in features.get("away", {}).get("injuries", [])
    ]
    _two_picks = _two_best_picks(game, projection, probabilities, markets, lines)
    if stored and _is_pre_game(game) and _stored_ev_map:
        _stored_two = _extract_frozen_picks(stored, game, weights)
        if _stored_two:
            _two_picks = _stored_two
    _apply_data_integrity(data_integrity, [], _two_picks)
    _store_prediction(db, game, features, projection, probabilities, markets, lines,
                      is_frozen=1 if _is_pre_game(game) else 0,
                      frozen_source="bake" if _is_pre_game(game) else None,
                      frozen_at=None)
    covers = _covers_stats(db, game, features, line_history, situational)
    return {
        "features": features,
        "projection": projection,
        "probabilities": probabilities,
        "markets": markets,
        "reasons": reasons,
        "picks": picks,
        "market_summary": market_summary,
        "market_analysis": market_analysis,
        "consensus": consensus,
        "line_history": line_history,
        "market_lines": raw_lines,
        "covers": covers,
        "market_confidence": market_factors,
        "two_picks": _two_picks,
        "data_integrity": data_integrity,
        "stats_available": stats_available,
        "stats_coverage": {
            side: {
                "source": (source_stats[side].get("source") or "league defaults"),
                "ortg": source_stats[side].get("ortg") not in (None, 0),
                "drtg": source_stats[side].get("drtg") not in (None, 0),
                "pace": source_stats[side].get("pace") not in (None, 0),
                "four_factors": source_stats[side].get("source") == "espn-public",
            } for side in ("home", "away")
        },
        "injuries": home_injuries + away_injuries,
    }


def _team_named_market_rows(game: Dict[str, Any], markets: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    home = str(game.get("home_abbr") or "Local")
    away = str(game.get("away_abbr") or "Visitante")
    for row in markets:
        market = row.get("market")
        selection = row.get("selection")
        if market == "ml":
            team = home if selection == "home" else away
            row["label"] = f"{team} Moneyline"
        elif market == "spread":
            team = home if selection == "home" else away
            row["label"] = f"{team} Spread {row.get('line'):+g}" if row.get("line") is not None else f"{team} Spread"
        elif market == "total":
            row["label"] = f"{'Over' if selection == 'over' else 'Under'} {row.get('line') if row.get('line') is not None else ''}".strip()
        elif market == "tt_home":
            row["label"] = f"{home} Team Total {'Over' if selection == 'over' else 'Under'} {row.get('line') if row.get('line') is not None else ''}".strip()
            row["market_label"] = f"Team Total {home}"
        elif market == "tt_away":
            row["label"] = f"{away} Team Total {'Over' if selection == 'over' else 'Under'} {row.get('line') if row.get('line') is not None else ''}".strip()
            row["market_label"] = f"Team Total {away}"
    return markets


def _team_rest(db: Any, game: Dict[str, Any], abbr: str) -> Dict[str, Any]:
    """
    Calcula los días reales de descanso desde el último partido DISPUTADO por
    la franquicia. La BD es la fuente de verdad; el valor almacenado solo se
    usa como respaldo cuando es positivo (nunca un 0 por defecto, que causaba
    falsos back-to-back).
    """
    prefix = "home" if abbr == game["home_abbr"] else "away"
    result: Dict[str, Any] = {}
    game_date = game.get("game_date")

    # 1) Fuente de verdad: calcular desde el último juego disputado en la BD.
    if game_date:
        previous = db.get_team_last_game_date(abbr, game_date)
        if previous:
            from datetime import date
            rest = max(0, (date.fromisoformat(game_date) -
                           date.fromisoformat(previous)).days - 1)
            result["rest_days"] = rest
            result["b2b"] = int(rest == 0)
            return result
        # Sin juego previo en la BD: descanso neutro (sin penalización B2B).
        result["rest_days"] = None
        result["b2b"] = 0
        # Respaldo: solo si el valor almacenado es positivo y coherente.
        stored_rest = game.get(f"{prefix}_rest")
        if stored_rest is not None and int(stored_rest) > 0:
            result["rest_days"] = int(stored_rest)
            result["b2b"] = int(game.get(f"{prefix}_b2b", 0) or 0)
        return result

    # 2) Sin fecha de partido: usar almacenado solo si es positivo.
    stored_rest = game.get(f"{prefix}_rest")
    if stored_rest is not None and int(stored_rest) > 0:
        result["rest_days"] = int(stored_rest)
        result["b2b"] = int(game.get(f"{prefix}_b2b", 0) or 0)
    else:
        result["rest_days"] = None
        result["b2b"] = 0
    return result


def _market_summary(
    game: Dict[str, Any],
    projection: Dict[str, Any],
    probs: Dict[str, Any],
    markets: List[Dict[str, Any]],
    lines: Dict[str, float],
) -> Dict[str, Any]:
    from model_engine import explain_market_consistency

    home = str(game.get("home_abbr") or "")
    away = str(game.get("away_abbr") or "")
    blocks: List[Dict[str, Any]] = []
    home_prob = float(probs.get("ml_home") or 0)
    away_prob = float(probs.get("ml_away") or 0)
    ml_pick = max((row for row in markets if row["market"] == "ml"),
                  key=lambda row: float(row.get("prob") or 0), default=None)
    favorite = home if home_prob >= away_prob else away
    ml_detail = f"Modelo {home} {home_prob:.0%} · {away} {away_prob:.0%}"
    if ml_pick and ml_pick.get("odds"):
        ml_detail += (
            f" · cuota {ml_pick.get('odds_input') or '—'}"
            f" · EV {float(ml_pick.get('ev_pct') or 0):+.1f}%"
        )

    # Análisis de consistencia de mercados
    consistency = explain_market_consistency(projection, probs)

    blocks.append({
        "label": "Moneyline",
        "value": f"{favorite} ML · {max(home_prob, away_prob):.1%}",
        "detail": ml_detail + " | " + consistency["margin_line"] + " | " + consistency["ml_line"],
        "positive": True,
    })

    # Add consistency note to the spread section detail later
    # Store consistency info in a variable for use below
    consistency_note = consistency["consistency_line"]

    if "spread_home" in lines:
        home_prob = float(probs.get("ml_home") or 0)
        away_prob = float(probs.get("ml_away") or 0)
        fav_home = home_prob >= away_prob
        spread_rows = [row for row in markets if row["market"] == "spread"]
        lined = [row for row in spread_rows if row.get("market_line")]
        coherent = [
            row for row in lined
            if (row.get("selection") == "home") == fav_home
        ] or lined
        spread_pick = max(
            coherent,
            key=lambda row: float(row.get("prob") or 0),
            default=None,
        )
        model_margin = float(projection.get("exp_margin") or 0)
        delta = float(spread_pick.get("model_delta") or 0) if spread_pick else 0
        spread_team = (
            str(spread_pick.get("label") or "").split(" Spread", 1)[0]
            if spread_pick else (home if model_margin >= 0 else away)
        )
        team_margin = (
            model_margin if spread_pick and spread_pick.get("selection") == "home"
            else -model_margin if spread_pick else abs(model_margin)
        )
        spread_selection = (
            f"{spread_pick.get('label')} · {float(spread_pick.get('prob') or 0):.1%}"
            if spread_pick else             f"{home} {float(lines.get('spread_home', 0)):+.1f}"
        )
        spread_detail = (
            f"Margen proyectado {spread_team} {team_margin:+.1f} pts · "
            f"Δ contra el spread {delta:+.1f} pts"
        )
        if spread_pick and spread_pick.get("ev_pct") is not None:
            spread_detail += f" · EV {float(spread_pick['ev_pct']):+.1f}%"
        # Add consistency note from ML-Spread analysis
        spread_detail += f" | {consistency_note}"
        blocks.append({
            "label": "Spread",
            "value": spread_selection,
            "detail": spread_detail,
            "positive": bool(
                spread_pick and (
                    float(spread_pick.get("prob") or 0) >= .58
                    or float(spread_pick.get("ev_pct") or 0) > 0
                )
            ),
        })
    else:
        suggested = float(projection.get("exp_margin") or 0)
        blocks.append({
            "label": "Spread",
            "value": "Línea no publicada",
            "detail": f"Proyección sugerida: {home} {-suggested:+.1f}",
            "positive": False,
        })

    if "total" in lines:
        total_pick = max(
            (row for row in markets if row["market"] == "total"),
            key=lambda row: float(row.get("prob") or 0),
            default=None,
        )
        total_line = float(lines.get("total", 0))
        total_proj = float(projection.get("exp_total") or 0)
        delta = total_proj - total_line
        side = str(total_pick.get("selection") or ("over" if delta >= 0 else "under")) if total_pick else ("over" if delta >= 0 else "under")
        total_value = (
            f"{side.title()} {total_line:.1f} · {float(total_pick.get('prob') or 0):.1%}"
            if total_pick else f"{side.title()} {total_line:.1f}"
        )
        total_detail = f"Proyección {total_proj:.1f} · Δ {delta:+.1f} pts"
        if total_pick and total_pick.get("odds"):
            total_detail += (
                f" · cuota {total_pick.get('odds_input') or '—'}"
                f" · implícita {float(total_pick.get('implied') or 0):.1%}"
                f" · EV {float(total_pick.get('ev_pct') or 0):+.1f}%"
            )
        blocks.append({
            "label": "Over / Under",
            "value": total_value,
            "detail": total_detail,
            "positive": bool(total_pick and float(total_pick.get("prob") or 0) >= .58),
        })
    else:
        blocks.append({
            "label": "Over / Under",
            "value": "Línea no publicada",
            "detail": f"Proyección sugerida: {float(projection.get('exp_total') or 0):.1f}",
            "positive": False,
        })

    for market_key, label in (("tt_home", f"{home} Team Total"),
                              ("tt_away", f"{away} Team Total")):
        line_key = "home_tt" if market_key == "tt_home" else "away_tt"
        model_value = float(
            projection.get("home_pts") if market_key == "tt_home"
            else projection.get("away_pts") or 0
        )
        if line_key not in lines or not probs.get("market_lines", {}).get(line_key):
            blocks.append({
                "label": label,
                "value": f"Proyección {model_value:.1f} pts",
                "detail": "Línea real de Team Total no publicada",
                "positive": False,
            })
            continue
        line_value = float(lines.get(line_key, 0))
        delta = model_value - line_value
        tt_pick = max(
            (row for row in markets if row["market"] == market_key),
            key=lambda row: float(row.get("prob") or 0),
            default=None,
        )
        blocks.append({
            "label": label,
            "value": (
                f"{str(tt_pick.get('selection') or '').title()} {line_value:.1f} · "
                f"{float(tt_pick.get('prob') or 0):.1%}"
                if tt_pick else f"{'Over' if delta >= 0 else 'Under'} {line_value:.1f}"
            ),
            "detail": f"Proyección {model_value:.1f} · Δ {delta:+.1f} pts",
            "positive": bool(tt_pick and float(tt_pick.get("prob") or 0) >= .58),
        })

    # Seleccionar mejor EV coherente con picks principales (no solo el máximo global)
    from model_engine import MIN_TOTAL_GAP, MIN_SPREAD_GAP, MIN_ML_EDGE
    
    primary_candidates = _primary_market_picks(markets, projection)
    
    # Usar el mejor de los primarios si existe, sino el mejor EV global con umbral
    if primary_candidates:
        best_primary = primary_candidates[0]
        # Buscar la fila original correspondiente
        best = next(
            (row for row in markets 
             if row.get("key") == best_primary.get("key")),
            None
        ) or best_primary
    else:
        positive_markets = [
            row for row in markets
            if row.get("ev_pct") is not None and float(row["ev_pct"]) > 2.0
        ]
        # Filtrar cuotas largas sin fundamento (prob < umbral según odds, edge < 2pp)
        # Y aplicar umbrales de divergencia mínima
        filtered_markets = []
        total_proj = float(projection.get("exp_total") or 0.0)
        
        for row in positive_markets:
            dec = row.get("odds")
            p = row.get("prob") or 0
            edge_novig = row.get("edge_novig") or row.get("edge") or 0
            market = row.get("market")
            
            # Umbral de divergencia para Total
            if market == "total":
                line = row.get("line")
                if line is not None:
                    gap = abs(total_proj - float(line))
                    if gap < MIN_TOTAL_GAP:
                        continue
            
            # Umbral de divergencia para Spread
            if market == "spread":
                delta = row.get("model_delta")
                if delta is not None:
                    if abs(float(delta)) < MIN_SPREAD_GAP:
                        continue
            
            if dec and dec > 1.0:
                imp = 1.0 / dec
                if imp < 0.455:  # +120 o más
                    # Mismo umbral que _primary_market_picks
                    min_prob = clamp(0.35 - (0.455 - imp) * 0.5, 0.30, 0.35)
                    if p < min_prob:
                        continue
                    # Exigir edge real > 2pp vs mercado sin vig
                    if float(edge_novig) < MIN_ML_EDGE:
                        continue
            filtered_markets.append(row)
        best = max(filtered_markets, key=lambda row: float(row.get("ev_pct") or 0), default=None)
    
    if best:
        headline = f"Mayor ventaja: {best.get('label')}"
        detail = (
            f"EV {float(best.get('ev_pct') or 0):+.1f}% · "
            f"prob. modelo {float(best.get('prob') or 0):.1%}"
        )
    else:
        headline = "Sin ventaja clara contra las cuotas publicadas"
        detail = (
            f"Modelo favorece a {favorite}; importa validar cambios de línea, "
            "rotación, descanso y confirmación de alineación."
        )

    return {"headline": headline, "detail": detail, "blocks": blocks}


def _analyze_market_movements(
    line_history: List[Dict[str, Any]],
    consensus: Dict[str, Dict[str, Any]],
    projection: Dict[str, Any],
    lines: Dict[str, float],
    odds: Dict[str, Dict[str, Any]]
) -> Dict[str, Any]:
    """Analyze market line movements, sharp money indicators, and CLV."""
    if not line_history:
        return {
            "has_movement": False,
            "consensus_available": bool(consensus),
            "movements": [],
            "sharp_signals": [],
            "clv_analysis": {},
            "recommendation": "Sin historial de líneas disponible. Necesita al menos una actualización de líneas."
        }
    
    # Group history by market/selection
    history_by_market: Dict[str, List[Dict[str, Any]]] = {}
    for entry in line_history:
        key = f"{entry['market']}:{entry['selection']}"
        if key not in history_by_market:
            history_by_market[key] = []
        history_by_market[key].append(entry)
    
    # Sort each by timestamp
    for key in history_by_market:
        history_by_market[key].sort(key=lambda x: x.get("snapshot_ts", ""))
    
    movements = []
    sharp_signals = []
    clv_data = {}
    
    for key, entries in history_by_market.items():
        if len(entries) < 2:
            continue
        
        first = entries[0]
        last = entries[-1]
        
        # Line movement
        line_change = 0
        if first.get("line") is not None and last.get("line") is not None:
            line_change = float(last["line"]) - float(first["line"])
        
        odds_change = 0
        if first.get("odds") is not None and last.get("odds") is not None:
            odds_change = float(last["odds"]) - float(first["odds"])
        
        # Time span
        time_span_hours = 0
        try:
            first_ts = datetime.fromisoformat(first.get("snapshot_ts", "").replace("Z", "+00:00"))
            last_ts = datetime.fromisoformat(last.get("snapshot_ts", "").replace("Z", "+00:00"))
            time_span_hours = (last_ts - first_ts).total_seconds() / 3600
        except:
            pass
        
        movement = {
            "market": key,
            "first_line": first.get("line"),
            "last_line": last.get("line"),
            "line_change": round(line_change, 2),
            "first_odds": first.get("odds"),
            "last_odds": last.get("odds"),
            "odds_change": round(odds_change, 4),
            "time_span_hours": round(time_span_hours, 1),
            "updates_count": len(entries),
            "bookmakers": list(set(e.get("bookmaker") for e in entries if e.get("bookmaker"))),
            "sources": list(set(e.get("source") for e in entries if e.get("source"))),
        }
        
        # Sharp money detection: reverse line movement (line moves against public betting %)
        # If line moves toward a team but that team has lower public bets, it's sharp
        if abs(line_change) >= 0.5:
            # Determine direction
            direction = "home" if line_change < 0 else "away" if line_change > 0 else "neutral"
            # For totals: positive change = Over more likely (total went up)
            if "total" in key:
                direction = "over" if line_change > 0 else "under"
            
            movement["direction"] = direction
            movement["significant"] = abs(line_change) >= 1.0
            
            # Check if this is reverse line movement (needs public betting % which we don't have)
            # For now, flag large movements
            if abs(line_change) >= 1.5:
                sharp_signals.append({
                    "type": "large_line_move",
                    "market": key,
                    "change": round(line_change, 2),
                    "description": f"Movimiento significativo de {round(line_change, 2)} pts en {key}",
                    "severity": "high" if abs(line_change) >= 2.5 else "medium"
                })
        
        movements.append(movement)
        
        # CLV analysis: compare opening vs current vs model
        if key in consensus:
            consensus_line = consensus[key].get("consensus_line")
            if consensus_line is not None:
                model_line = None
                if "spread" in key:
                    model_line = -float(projection.get("exp_margin") or 0) if "home" in key else float(projection.get("exp_margin") or 0)
                elif "total" in key:
                    model_line = float(projection.get("exp_total") or 0)
                elif "tt_home" in key:
                    model_line = float(projection.get("home_pts") or 0)
                elif "tt_away" in key:
                    model_line = float(projection.get("away_pts") or 0)
                
                if model_line is not None:
                    opening_line = first.get("line")
                    if opening_line is not None:
                        clv_vs_opening = model_line - opening_line
                        clv_vs_consensus = model_line - consensus_line
                        clv_data[key] = {
                            "opening_line": opening_line,
                            "consensus_line": consensus_line,
                            "model_line": round(model_line, 2),
                            "clv_vs_opening": round(clv_vs_opening, 2),
                            "clv_vs_consensus": round(clv_vs_consensus, 2),
                            "beat_the_open": clv_vs_opening > 0 if "over" in key or "home" in key else clv_vs_opening < 0,
                        }
    
    # Overall recommendation
    significant_moves = [m for m in movements if m.get("significant")]
    recommendation = "Líneas estables" if not significant_moves else f"{len(significant_moves)} movimiento(s) significativo(s) detectado(s). "
    if sharp_signals:
        recommendation += " Señales de dinero inteligente detectadas. "
    if clv_data:
        beat_open = sum(1 for v in clv_data.values() if v.get("beat_the_open"))
        recommendation += f"CLV: {beat_open}/{len(clv_data)} mercados superan la apertura. "
    
    return {
        "has_movement": len(movements) > 0,
        "consensus_available": bool(consensus),
        "movements": movements,
        "sharp_signals": sharp_signals,
        "clv_analysis": clv_data,
        "recommendation": recommendation.strip(),
        "total_updates": len(line_history),
    }


def _clear_picks(
    game: Dict[str, Any],
    projection: Dict[str, Any],
    probs: Dict[str, Any],
    markets: List[Dict[str, Any]],
    lines: Dict[str, float],
) -> List[Dict[str, Any]]:
    home = game["home_abbr"]
    away = game["away_abbr"]
    def rows_for(market: str) -> List[Dict[str, Any]]:
        return [row for row in markets if row.get("market") == market]

    def rank_prob(row: Dict[str, Any]) -> float:
        """Probabilidad del modelo sin mezclar con el mercado (lado coherente)."""
        value = row.get("p_model")
        if value is None:
            value = row.get("prob")
        try:
            return float(value or 0.0)
        except (TypeError, ValueError):
            return 0.0

    def best_row(market: str) -> Optional[Dict[str, Any]]:
        candidates = [row for row in rows_for(market) if row.get("market_line")]
        return max(candidates, key=rank_prob, default=None)

    def confidence(probability: Optional[float]) -> str:
        if probability is None:
            return "Sin línea"
        if probability >= .68:
            return "Alta"
        if probability >= .58:
            return "Media"
        return "Baja"

    def price_detail(row: Dict[str, Any]) -> str:
        if not row.get("odds"):
            return "Cuota no publicada"
        return (
            f"Cuota {row.get('odds_input') or '—'} · "
            f"prob. implícita {float(row.get('implied') or 0):.1%} · "
            f"EV {float(row.get('ev_pct') or 0):+.1f}%"
        )

    ml_rows = rows_for("ml")
    ml_pick = max(ml_rows, key=rank_prob, default=None)
    ml_prob = float(ml_pick.get("prob") or 0) if ml_pick else None
    ml_team = (home if ml_pick and ml_pick.get("selection") == "home" else away)
    ml_detail = "Probabilidad estimada por el modelo"
    if ml_pick and ml_pick.get("odds"):
        ml_detail = price_detail(ml_pick)

    home_prob = float(probs.get("ml_home") or 0)
    away_prob = float(probs.get("ml_away") or 0)
    fav_home = home_prob >= away_prob
    spread_rows = rows_for("spread")

    def _coherent_spread(rows):
        lined = [r for r in rows if r.get("market_line")]
        if not lined:
            return None
        coherent = [
            r for r in lined
            if (r.get("selection") == "home") == fav_home
        ] or lined
        return max(coherent, key=rank_prob, default=None)

    spread_pick = _coherent_spread(spread_rows)
    spread_opposite_ev = None
    if spread_pick:
        others = [
            r for r in spread_rows
            if r.get("market_line") and r.get("key") != spread_pick.get("key")
        ]
        if others:
            spread_opposite_ev = max(
                (float(r.get("ev_pct") or 0) for r in others if r.get("ev_pct") is not None),
                default=None,
            )
        spread_probability = float(spread_pick.get("prob") or 0)
        spread_conclusion = (
            f"{spread_pick['label']} · {spread_probability:.1%}"
        )
        spread_detail = (
            f"Proyección: {away if projection.get('exp_margin', 0) < 0 else home} "
            f"por {abs(float(projection.get('exp_margin', 0))):.1f} pts · "
            f"Δ de cobertura {float(spread_pick.get('model_delta') or 0):+.1f} pts · "
            f"{price_detail(spread_pick)}"
        )
        if spread_opposite_ev is not None and spread_opposite_ev > 0:
            spread_detail += (
                f" · Valor contrario en el otro lado: EV {spread_opposite_ev:+.1f}%"
            )
    else:
        spread_probability = None
        favored_team = away if projection.get("exp_margin", 0) < 0 else home
        spread_conclusion = f"Proyección: {favored_team} -{abs(float(projection.get('exp_margin', 0))):.1f}"
        spread_detail = "Línea real de spread no publicada; no se calcula probabilidad de cubrir."

    total_pick = best_row("total")
    if total_pick:
        total_probability = float(total_pick.get("prob") or 0)
        total_line = float(total_pick.get("line") or lines.get("total") or 0)
        total_delta = float(projection.get("exp_total", 0)) - total_line
        total_conclusion = (
            f"{str(total_pick['selection']).upper()} {total_line:.1f} · "
            f"{total_probability:.1%}"
        )
        total_detail = (
            f"Proyección {float(projection.get('exp_total', 0)):.1f} pts · "
            f"Δ {total_delta:+.1f} pts · {price_detail(total_pick)}"
        )
    else:
        total_probability = None
        total_conclusion = f"{float(projection.get('exp_total', 0)):.1f} puntos proyectados"
        total_detail = "Total de mercado no publicado; no se asigna Over/Under."

    team_total_summaries = []
    team_total_details = []
    team_total_rows = []
    for market, team, projection_key, line_key in (
        ("tt_home", home, "home_pts", "home_tt"),
        ("tt_away", away, "away_pts", "away_tt"),
    ):
        pick = best_row(market)
        if pick:
            line = float(pick.get("line") or lines.get(line_key) or 0)
            probability = float(pick.get("prob") or 0)
            team_total_summaries.append(
                f"{team} {str(pick['selection']).upper()} {line:.1f} · {probability:.1%}"
            )
            detail = (
                f"{team}: proyección {float(projection.get(projection_key, 0)):.1f} · "
                f"Δ {float(pick.get('model_delta') or 0):+.1f} pts · "
                f"{price_detail(pick)}"
            )
            team_total_details.append(detail)
            team_total_rows.append(pick)
        else:
            team_total_summaries.append(
                f"{team} {float(projection.get(projection_key, 0)):.1f} pts proyectados"
            )
            team_total_details.append(f"{team}: línea real de Team Total no publicada")

    team_total_probs = [float(row.get("prob") or 0) for row in team_total_rows]
    team_total_confidence = (
        confidence(max(team_total_probs)) if team_total_probs else "Sin línea"
    )
    picks = [
        {
            "title": "Ganador · Moneyline",
            "conclusion": f"{ml_team} · {ml_prob:.1%}" if ml_prob is not None else "Sin proyección",
            "detail": ml_detail,
            "confidence": confidence(ml_prob),
            "probability": ml_prob,
            "market": "ml",
            "selection": ml_pick.get("selection") if ml_pick else None,
            "market_line": True,
            "model_delta": None,
        },
        {
            "title": "Spread · hándicap",
            "conclusion": spread_conclusion,
            "detail": spread_detail,
            "confidence": confidence(spread_probability),
            "probability": spread_probability,
            "market": "spread",
            "selection": spread_pick.get("selection") if spread_pick else None,
            "market_line": bool(spread_pick),
            "model_delta": (
                float(spread_pick.get("model_delta") or 0) if spread_pick else None
            ),
        },
        {
            "title": "Total del partido",
            "conclusion": total_conclusion,
            "detail": total_detail,
            "confidence": confidence(total_probability),
            "probability": total_probability,
            "market": "total",
            "selection": total_pick.get("selection") if total_pick else None,
            "market_line": bool(total_pick),
            "model_delta": (
                float(total_pick.get("model_delta") or 0) if total_pick else None
            ),
        },
        {
            "title": "Team Totals",
            "conclusion": " · ".join(team_total_summaries),
            "detail": " | ".join(team_total_details),
            "confidence": team_total_confidence,
            "probability": max(team_total_probs) if team_total_probs else None,
            "market": "team_totals",
        },
    ]
    for pick in picks:
        if pick["market"] == "team_totals":
            value_rows = [row for row in team_total_rows if row.get("ev_pct") is not None]
        else:
            row = {
                "ml": ml_pick,
                "spread": spread_pick,
                "total": total_pick,
            }.get(pick["market"])
            if row:
                # Adjuntar la fila de mercado para que el ranking de picks
                # pueda usar EV, edge y línea sin recalcular nada.
                for field in (
                    "key", "line", "odds", "odds_input", "implied",
                    "p_model", "p_mkt_novig", "edge", "edge_novig", "ev_pct",
                ):
                    pick[field] = row.get(field)
            value_rows = [row] if row and row.get("ev_pct") is not None else []
        if value_rows:
            best_value = max(value_rows, key=lambda row: float(row.get("ev_pct") or 0))
            pick["value_label"] = (
                "Valor esperado" if float(best_value["ev_pct"]) > 0 else "EV negativo"
            )
            pick["value_detail"] = (
                f"{best_value['label']} · EV {float(best_value['ev_pct']):+.1f}%"
            )
    return picks


def _pick_probability(row: Dict[str, Any]) -> float:
    """Probabilidad final mostrada (con fallback al nombre corto de los picks)."""
    for key in ("prob", "probability"):
        value = row.get(key)
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                return 0.0
    return 0.0


def _pick_model_probability(row: Dict[str, Any]) -> float:
    """Probabilidad del modelo antes del shrinkage (lado coherente)."""
    for key in ("p_model", "prob", "probability"):
        value = row.get(key)
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                return 0.0
    return 0.0


def _pick_support_score(row: Dict[str, Any]) -> float:
    """Puntúa un pick por ventaja real, con LA MISMA formula para todos.

    ML, spread, total y team totals compiten con idénticos términos:
    prob. mostrada (encogida), EV ofrecido y edge vs mercado sin
    vig. Sin bonus por mercado: el antiguo termino model_delta (en
    puntos, solo spread/total) inflaba el spread frente al ML y sesgaba
    el 2-picks hacia el lado; se elimino para igualar ML vs spread y que
    decida el valor, no el tipo de mercado.
    """
    probability = _pick_probability(row)
    score = (probability - 0.5) * 3.0
    ev = row.get("ev_pct")
    if ev is not None:
        try:
            score += clamp(float(ev), -12.0, 10.0)
        except (TypeError, ValueError):
            pass
    edge = row.get("edge_novig")
    if edge is None:
        edge = row.get("edge")
    if edge is not None:
        try:
            score += float(edge) * 45.0
        except (TypeError, ValueError):
            pass
    # Los long-shots con probabilidad muy baja no deben ganar por EV aparente.
    if probability < 0.34:
        score -= (0.34 - probability) * 30.0
    return score


def _primary_market_picks(
    picks: List[Dict[str, Any]],
    projection: Optional[Dict[str, Any]] = None,
    limit: int = 2,
) -> List[Dict[str, Any]]:
    """
    Devuelve primero un Total con valor y, opcionalmente, un secundario con valor.
    No se crean picks a partir de probabilidades sin cuotas ni de mercados sin
    ambos lados para calcular la probabilidad no-vig.
    """
    from model_engine import MIN_ML_EDGE

    rows = list(picks or [])

    def _valid_odds(row: Dict[str, Any]) -> bool:
        try:
            return float(row.get("odds")) > 1.0
        except (TypeError, ValueError):
            return False

    def _valid_price(row: Dict[str, Any]) -> bool:
        try:
            ev = float(row.get("ev_pct", 0))
            market = str(row.get("market") or "")
            # Regla de negocio: el Total siempre es elegible si tiene línea y cuota,
            # aunque su EV sea negativo (Pick 1 = Total obligatorio).
            if market == "total":
                return _valid_odds(row) and row.get("line") is not None
            return _valid_odds(row) and ev > 0.0
        except (TypeError, ValueError):
            return False

    def _has_pair(row: Dict[str, Any]) -> bool:
        market = str(row.get("market") or "")
        selection = str(row.get("selection") or "")
        opposite = {"home": "away", "away": "home", "over": "under", "under": "over"}.get(selection)
        if opposite is None:
            return False
        line = row.get("line")
        for other in rows:
            if other is row or str(other.get("market") or "") != market:
                continue
            if str(other.get("selection") or "") != opposite or not _valid_odds(other):
                continue
            if market in {"ml"}:
                return True
            other_line = other.get("line")
            try:
                if market == "spread":
                    if line is not None and other_line is not None and abs(float(line) + float(other_line)) < 1e-6:
                        return True
                elif line is not None and other_line is not None and abs(float(line) - float(other_line)) < 1e-6:
                    return True
            except (TypeError, ValueError):
                continue
        return False

    def _eligible(row: Dict[str, Any]) -> bool:
        market = str(row.get("market") or "")
        if market not in {"total", "ml", "spread", "tt_home", "tt_away"}:
            return False
        if row.get("data_complete") is False:
            return False
        if not _valid_price(row) or not _has_pair(row):
            return False
        if market != "ml" and (not row.get("market_line") or row.get("line") is None):
            return False
        if _pick_probability(row) <= 0.0:
            return False
        return True

    # Compare model probability with the pair's no-vig fair probability, even
    # when the producer did not populate edge_novig.
    def _positive_novig_edge(row: Dict[str, Any]) -> bool:
        market = str(row.get("market") or "")
        selection = str(row.get("selection") or "")
        opposite = {"home": "away", "away": "home", "over": "under", "under": "over"}.get(selection)
        if opposite is None:
            return False
        other = next(
            (item for item in rows
             if item is not row and str(item.get("market") or "") == market
             and str(item.get("selection") or "") == opposite and _valid_odds(item)
             and (market == "ml" or (
                 item.get("line") is not None and row.get("line") is not None
                 and abs((float(row.get("line")) + float(item.get("line"))) if market == "spread"
                         else (float(row.get("line")) - float(item.get("line")))) < 1e-6
             ))),
            None,
        )
        if other is None:
            return False
        o1 = row.get("odds")
        o2 = other.get("odds")
        if o1 is None or o2 is None or float(o1) <= 1 or float(o2) <= 1:
            return False
        p1, p2 = 1.0 / float(o1), 1.0 / float(o2)
        fair = p1 / (p1 + p2)
        return _pick_probability(row) > fair

    eligible = [
        row for row in rows
        if _eligible(row) and _positive_novig_edge(row)
        and not (
            str(row.get("market") or "") in {"ml", "spread"}
            and row.get("edge_novig") is not None
            and float(row["edge_novig"]) <= MIN_ML_EDGE
        )
    ]
    def _informational(row: Dict[str, Any], slot: str) -> Dict[str, Any]:
        pick = {**row, "informational": True}
        if pick.get("data_complete") is False:
            missing = list(pick.get("missing_fields") or [])
            pick["ev_pct"] = None
            pick["ev"] = None
            pick["edge_novig"] = None
            pick["pick_status"] = (
                "Sin base · faltan " + ", ".join(missing)
                if missing else "Sin base · integridad no confirmada"
            )
            pick["ev_pending"] = False
            return pick
        if not _valid_odds(pick):
            pick["ev_pct"] = None
            pick["odds_pending"] = True
            pick["ev_pending"] = True
            pick["pick_status"] = f"{slot} · Cuota/EV pendiente"
        elif pick.get("ev_pct") is not None and float(pick["ev_pct"]) <= 0:
            pick["pick_status"] = f"{slot} · Informativo (-EV)"
        else:
            pick["pick_status"] = f"{slot} · Informativo"
        return pick

    totals = [row for row in eligible if row.get("market") == "total"]
    informational_totals = [
        row for row in rows
        if str(row.get("market") or "") == "total"
        and 0.0 < _pick_probability(row) < 1.0
        and (row.get("line") is not None or row.get("market_line") is not None)
    ]
    if not totals and informational_totals:
        totals = informational_totals
        total = max(totals, key=_pick_support_score)
        total = _informational(total, "Total obligatorio")
    elif totals:
        total = max(totals, key=_pick_support_score)
        if total.get("ev_pct") is not None and float(total["ev_pct"]) <= 0:
            total = _informational(total, "Total obligatorio")
    else:
        total = None

    result = []
    if total is not None:
        result.append({**total, "support_score": round(_pick_support_score(total), 3)})

    secondary = [
        row for row in eligible
        if row.get("market") in {"ml", "spread", "tt_home", "tt_away"}
    ]
    if not secondary:
        secondary = [
            row for row in rows
            if str(row.get("market") or "") in {"ml", "spread", "tt_home", "tt_away"}
            and 0.0 < _pick_probability(row) < 1.0
            and (
                row.get("market") == "ml"
                or row.get("line") is not None
                or row.get("market_line") is not None
            )
        ]
    if secondary and len(result) < min(2, max(0, int(limit))):
        side_rows = [row for row in secondary if row.get("market") in {"ml", "spread"}]
        team_total_rows = [row for row in secondary if row.get("market") in {"tt_home", "tt_away"}]
        grouped = []
        if side_rows:
            grouped.append(max(side_rows, key=_pick_support_score))
        if team_total_rows:
            grouped.append(max(team_total_rows, key=_pick_support_score))
        if grouped:
            best = max(grouped, key=_pick_support_score)
            if best not in eligible:
                best = _informational(best, "Secundario")
            result.append({**best, "support_score": round(_pick_support_score(best), 3)})
    return result[:min(2, max(0, int(limit)))]


def _pick_confidence(probability: float, ev_pct: Optional[float]) -> str:
    ev = float(ev_pct) if ev_pct is not None else None
    if probability >= 0.68 or (ev is not None and ev >= 5.0 and probability >= 0.45):
        return "Alta"
    if probability >= 0.55 or (ev is not None and ev >= 1.0 and probability >= 0.40):
        return "Media"
    return "Baja"


def _market_pick_view(game: Dict[str, Any], row: Dict[str, Any]) -> Dict[str, Any]:
    """Convierte una fila de mercado en un pick legible para la UI."""
    market = str(row.get("market") or "")
    selection = str(row.get("selection") or "")
    home = str(game.get("home_abbr") or "LOCAL")
    away = str(game.get("away_abbr") or "VISITANTE")
    probability = _pick_probability(row)
    line = row.get("line")
    line_value = float(line) if line is not None else 0.0
    team = home if selection == "home" or market == "tt_home" else away
    projected = row.get("projected_line")
    delta = row.get("model_delta")
    odds_text = row.get("odds_input") or (
        f"{float(row['odds']):.2f}" if row.get("odds") else "sin cuota"
    )
    ev = row.get("ev_pct")
    ev_text = f"EV {float(ev):+.1f}%" if ev is not None else "EV no disponible"

    if market == "ml":
        title = "Ganador · Moneyline"
        conclusion = f"{team} ML · {probability:.1%}"
        detail = (
            f"Modelo {probability:.1%} · Cuota {odds_text} · {ev_text}"
        )
    elif market == "spread":
        title = "Spread · hándicap"
        conclusion = f"{team} {line_value:+.1f} · {probability:.1%}"
        detail = (
            f"Modelo {float(projected or 0):+.1f} vs línea {line_value:+.1f} · "
            f"Δ {float(delta or 0):+.1f} pts · Cuota {odds_text} · {ev_text}"
        )
    elif market == "total":
        title = "Total del partido"
        conclusion = f"{selection.upper()} {line_value:.1f} · {probability:.1%}"
        detail = (
            f"Modelo {float(projected or 0):.1f} vs línea {line_value:.1f} · "
            f"Δ {float(delta or 0):+.1f} pts · Cuota {odds_text} · {ev_text}"
        )
    else:
        title = f"Team Total {team}"
        conclusion = f"{team} {selection.upper()} {line_value:.1f} · {probability:.1%}"
        detail = (
            f"Modelo {float(projected or 0):.1f} vs línea {line_value:.1f} · "
            f"Δ {float(delta or 0):+.1f} pts · Cuota {odds_text} · {ev_text}"
        )

    return {
        **row,
        "title": title,
        "conclusion": conclusion,
        "detail": detail,
        "confidence": _pick_confidence(probability, ev),
        "probability": probability,
        "market_line": bool(row.get("market_line")),
        "value_label": "Valor esperado" if ev is not None and float(ev) > 0 else "EV negativo",
        "value_detail": f"{row.get('label') or conclusion} · {ev_text}" if ev is not None else "",
    }


def _store_prediction(
    db: Any,
    game: Dict[str, Any],
    features: Dict[str, Any],
    projection: Dict[str, Any],
    probabilities: Dict[str, Any],
    markets: List[Dict[str, Any]],
    market_lines: Dict[str, float],
    is_frozen: int = 0,
    frozen_source: Optional[str] = None,
    frozen_at: Optional[str] = None,
) -> None:
    if str(game.get("status") or "").lower() == "final":
        return
    pre_game = _is_pre_game(game)
    existing = db.get_prediction(str(game["game_id"]))
    # Una vez iniciado el partido solo se guarda la foto si no existía ninguna:
    # así el pick queda estable durante todo el juego y no persigue el marcador.
    if not pre_game and existing:
        return
    odds = {
        row["key"]: {"odds": row.get("odds"), "odds_input": row.get("odds_input")}
        for row in markets
    }
    ev = {row["key"]: row.get("ev") for row in markets}
    db.upsert_prediction({
        "game_id": game["game_id"],
        "model_version": db.get_active_weights().get("version"),
        "features": features,
        "home_poss": projection.get("possessions"),
        "away_poss": projection.get("possessions"),
        "home_pts": projection.get("home_pts"),
        "away_pts": projection.get("away_pts"),
        "exp_margin": projection.get("exp_margin"),
        "exp_total": projection.get("exp_total"),
        "prob_home_ml": probabilities.get("ml_home"),
        "prob_away_ml": probabilities.get("ml_away"),
        "prob_home_spread": probabilities.get("spread_home"),
        "prob_away_spread": probabilities.get("spread_away"),
        "prob_over": probabilities.get("over"),
        "prob_under": probabilities.get("under"),
        "prob_home_tt_over": probabilities.get("home_tt_over"),
        "prob_home_tt_under": probabilities.get("home_tt_under"),
        "prob_away_tt_over": probabilities.get("away_tt_over"),
        "prob_away_tt_under": probabilities.get("away_tt_under"),
        "spread_line": market_lines.get("spread_home"),
        "total_line": market_lines.get("total"),
        "home_tt_line": market_lines.get("home_tt"),
        "away_tt_line": market_lines.get("away_tt"),
        "odds": odds,
        "ev": ev,
        "notes": None if pre_game else "late_snapshot",
        "is_frozen": is_frozen,
        "frozen_source": frozen_source,
        "frozen_at": frozen_at,
    })


def explain_parlay(parlay_payload: dict) -> dict:
    """Audita un parley usando reglas locales (sin Ollama)."""
    legs = parlay_payload.get("legs", []) or []
    combined_odds = parlay_payload.get("combined_odds")
    kelly = parlay_payload.get("kelly")
    kelly_stake = parlay_payload.get("kelly_stake")

    if not legs:
        return {"ok": False, "error": "No hay selecciones para auditar."}

    n_legs = len(legs)
    joint_prob = float(parlay_payload.get("prob") or 0)
    ev = float(parlay_payload.get("ev") or 0)

    if joint_prob < 0.05:
        riesgo = "MUY ALTO"
        riesgo_detail = f"Probabilidad combinada {joint_prob:.1%} — por debajo del 5 %."
    elif joint_prob < 0.15:
        riesgo = "ALTO"
        riesgo_detail = f"Probabilidad combinada {joint_prob:.1%} — rango de alto riesgo."
    elif joint_prob < 0.30:
        riesgo = "MEDIO"
        riesgo_detail = f"Probabilidad combinada {joint_prob:.1%} — riesgo moderado."
    else:
        riesgo = "BAJO"
        riesgo_detail = f"Probabilidad combinada {joint_prob:.1%} — dentro de rango aceptable."

    correlaciones = []
    for i in range(n_legs):
        for j in range(i + 1, n_legs):
            if legs[i].get("game_id") == legs[j].get("game_id"):
                correlaciones.append(
                    f"'{legs[i].get('label')}' y '{legs[j].get('label')}' del mismo partido"
                )

    ev_estado = "+EV" if ev > 0 else ("NEUTRO" if ev == 0 else "-EV")
    ev_txt = f"EV del parley: {ev * 100:+.1f}% ({ev_estado})."

    stake_txt = ""
    if kelly_stake:
        stake_txt = f" Stake sugerido (¼ Kelly): {kelly_stake * 100:.2f}% de banca."
    elif kelly:
        stake_txt = f" Kelly fraccional: {kelly * 100:.1f}% (¼ Kelly sugerido: {kelly * 0.25 * 100:.2f}%)."

    weakest = min(legs, key=lambda l: float(l.get("prob") or 1)) if legs else None
    weakest_txt = ""
    if weakest:
        weakest_txt = f" Pata más débil: '{weakest.get('label')}' con prob. {float(weakest.get('prob') or 0):.1%}."

    texto = (
        f"(a) Riesgo real: {riesgo}. {riesgo_detail}\n"
        f"(b) {ev_txt}{stake_txt}{weakest_txt}"
    )
    if correlaciones:
        texto += f"\n(c) Correlación detectada: {'; '.join(correlaciones)}. "
        texto += "Las selecciones del mismo partido no son independientes; el EV real puede ser menor."
    else:
        texto += "\n(c) Sin correlaciones entre piernas de mismo partido detectadas."

    return {"ok": True, "text": texto, "model": "local-rules-engine"}
