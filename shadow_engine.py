"""MAVERICKS · Motor de SOMBRA (Paso 2).

Calcula el impacto de lesiones/alineaciones en Spread, Total y USG% por 100
posesiones y ritmo, con reglas y topes (caps) versionados, SIN alterar la
producción: no escribe `predictions`, `market_lines` ni snapshots FROZEN.
Solo lee y registra corridas en `shadow_runs` para comparar sombra vs. actual.

Uso:
    from shadow_engine import ensure_default_ruleset, run_shadow
    ensure_default_ruleset(db)
    res = run_shadow(db, "2026-12-02")
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from database import Database

# Configuración por defecto (versionada). Referencia empírica: ~47-49% de
# participación en `Questionable` (0.48). Topes conservadores para evitar
# movimientos extremos.
DEFAULT_RULESET: Dict[str, Any] = {
    "version": 1,
    "weights": {
        "per_100_poss": 1.0,
        "pace": 0.5,
        "role_minutes": 0.7,
        "rest_b2b": 1.0,
        "usg_redistribution": 0.8,
    },
    "injury_participation": {
        "out": 0.0,
        "questionable": 0.48,
    },
    "rest": {"b2b_penalty": 1.068, "rest_bonus": 1.498},
    "usg": {"redistribution": 0.8, "overload_penalty": 0.15},
    "skill_curve": {"k": 8.0, "max_penalty": 0.25},
    "caps": {
        "max_margin_adjust": 6.0,
        "max_total_adjust": 8.0,
        "max_usg_shift": 0.08,
        "max_per_100_impact": 6.0,
    },
}

# Propuesta v2 (a probar en sombra antes de promover). Topes algo más holgados
# para margen/total y mayor impacto por 100 posesiones; `questionable` 0.50.
DEFAULT_RULESET_V2: Dict[str, Any] = {
    "version": 2,
    "weights": {
        "per_100_poss": 1.0,
        "pace": 0.55,
        "role_minutes": 0.7,
        "rest_b2b": 1.0,
        "usg_redistribution": 0.85,
    },
    "injury_participation": {
        "out": 0.0,
        "questionable": 0.50,
    },
    "rest": {"b2b_penalty": 1.068, "rest_bonus": 1.498},
    "usg": {"redistribution": 0.85, "overload_penalty": 0.15},
    "skill_curve": {"k": 9.0, "max_penalty": 0.25},
    "caps": {
        "max_margin_adjust": 7.0,
        "max_total_adjust": 9.0,
        "max_usg_shift": 0.10,
        "max_per_100_impact": 7.0,
    },
}


def save_ruleset_v2(db: Database) -> Dict[str, Any]:
    """Guarda la propuesta v2 como activa (para comparar en sombra)."""
    db.save_ruleset(DEFAULT_RULESET_V2, notes="Propuesta v2 (Paso 3 · sombra)")
    return DEFAULT_RULESET_V2


def ensure_default_ruleset(db: Database) -> Dict[str, Any]:
    """Crea la regla activa por defecto si no existe ninguna."""
    active = db.get_ruleset()
    if active:
        return active
    db.save_ruleset(DEFAULT_RULESET, notes="Regla por defecto (Paso 2 · sombra)")
    return DEFAULT_RULESET


def _participation(status: Optional[str], ruleset: Dict[str, Any]) -> float:
    s = str(status or "").lower()
    part = ruleset.get("injury_participation") or {}
    if "out" in s:
        return float(part.get("out", 0.0))
    if "question" in s or "doubt" in s:
        return float(part.get("questionable", 0.48))
    return 1.0


def _role_factor(player: Dict[str, Any], ruleset: Dict[str, Any]) -> float:
    """Factor por rol/minutos (si hay contexto); 1.0 si falta."""
    ctx = player.get("player_context") or {}
    minutes = ctx.get("minutes") if isinstance(ctx, dict) else None
    if minutes is None:
        return 1.0
    try:
        m = float(minutes)
    except (TypeError, ValueError):
        return 1.0
    # Normaliza contra 30 mpg (rol titular). Topado a [0.5, 1.2].
    return max(0.5, min(1.2, m / 30.0))


def _skill_overload(effective: float, ruleset: Dict[str, Any]) -> float:
    """Penalización por sobrecarga de uso (Skill Curve). 0..max_penalty."""
    curve = ruleset.get("skill_curve") or {}
    k = float(curve.get("k", 8.0)) or 8.0
    max_pen = float(curve.get("max_penalty", 0.25))
    if effective <= k:
        return 0.0
    return min(max_pen, (effective - k) / k * max_pen)


def team_injury_impact(
    injuries: List[Dict[str, Any]],
    team_abbr: str,
    is_b2b: bool,
    ruleset: Dict[str, Any],
) -> Dict[str, float]:
    """Impacto por 100 posesiones de un equipo (puntos), con redistribución de
    USG% y topes. `injuries` ya viene filtrada por equipo. Devuelve
    {impact, raw, usg_shift}."""
    caps = ruleset.get("caps") or {}
    usg = ruleset.get("usg") or {}
    max_impact = float(caps.get("max_per_100_impact", 6.0))
    redistribution = float(usg.get("redistribution", 0.8))
    rest_factor = 1.0
    if is_b2b:
        rest_factor = float((ruleset.get("rest") or {}).get("b2b_penalty", 1.068))

    raw = 0.0
    usg_shift = 0.0
    for player in injuries or []:
        base = float(player.get("impact_pts") or 0.0)
        if base <= 0:
            continue
        participation = _participation(player.get("status"), ruleset)
        role = _role_factor(player, ruleset)
        effective = base * participation * role * rest_factor
        overload = _skill_overload(effective, ruleset)
        absorbed = effective * redistribution * (1.0 - overload)
        raw += effective
        usg_shift += absorbed / 100.0  # aprox. puntos por posesión
    impact = min(max_impact, raw)
    usg_shift = min(float(caps.get("max_usg_shift", 0.08)), usg_shift)
    return {"impact": impact, "raw": raw, "usg_shift": usg_shift}


def shadow_adjust(
    exp_margin: float,
    exp_total: float,
    home_injuries: List[Dict[str, Any]],
    away_injuries: List[Dict[str, Any]],
    home_b2b: bool,
    away_b2b: bool,
    pace: Optional[float],
    ruleset: Dict[str, Any],
) -> Dict[str, Any]:
    """Ajusta margen y total en modo sombra aplicando topes."""
    caps = ruleset.get("caps") or {}
    weights = ruleset.get("weights") or {}
    home = team_injury_impact(home_injuries, "home", home_b2b, ruleset)
    away = team_injury_impact(away_injuries, "away", away_b2b, ruleset)
    # Nota: team_injury_impact filtra por team_abbr; aquí se recomputa con el
    # abbr real en run_shadow (se pasan listas ya filtradas por equipo).
    margin_raw = (home["impact"] - away["impact"]) * float(weights.get("per_100_poss", 1.0))
    pace_factor = 1.0
    if pace is not None:
        try:
            pace_factor = max(0.8, min(1.2, float(pace) / 100.0))
        except (TypeError, ValueError):
            pace_factor = 1.0
    total_raw = (home["impact"] + away["impact"]) * float(weights.get("pace", 0.5)) * pace_factor
    margin_adj = max(-float(caps.get("max_margin_adjust", 6.0)),
                     min(float(caps.get("max_margin_adjust", 6.0)), margin_raw))
    total_adj = max(-float(caps.get("max_total_adjust", 8.0)),
                    min(float(caps.get("max_total_adjust", 8.0)), total_raw))
    return {
        "home_impact": home,
        "away_impact": away,
        "margin_adjust": margin_adj,
        "total_adjust": total_adj,
        "shadow_exp_margin": exp_margin + margin_adj,
        "shadow_exp_total": exp_total + total_adj,
    }


def _team_injuries(injuries: List[Dict[str, Any]], abbr: str) -> List[Dict[str, Any]]:
    return [i for i in (injuries or []) if str(i.get("team_abbr") or "").upper() == abbr.upper()]


def run_shadow(
    db: Database,
    game_date: str,
    ruleset: Optional[Dict[str, Any]] = None,
    write: bool = True,
) -> Dict[str, Any]:
    """Ejecuta la corrida en sombra para una fecha y (opcional) la registra."""
    ruleset = ruleset or ensure_default_ruleset(db)
    games = db.get_games(game_date, days=1)
    results: List[Dict[str, Any]] = []
    for game in games:
        gid = str(game.get("game_id"))
        prediction = db.get_prediction(gid) or {}
        injuries = db.get_latest_injuries(gid) or []
        home = game.get("home_abbr") or ""
        away = game.get("away_abbr") or ""
        feats = prediction.get("features") or {}
        hf = feats.get("home") or {}
        af = feats.get("away") or {}
        exp_margin = prediction.get("exp_margin")
        exp_total = prediction.get("exp_total")
        if exp_margin is None or exp_total is None:
            continue
        pace = hf.get("pace") or af.get("pace")
        home_inj = _team_injuries(injuries, home)
        away_inj = _team_injuries(injuries, away)
        # team_injury_impact filtra por team_abbr; se reescribe el abbr en cada
        # lista para que el filtro coincida con el equipo.
        for i in home_inj:
            i["team_abbr"] = home
        for i in away_inj:
            i["team_abbr"] = away
        adj = shadow_adjust(
            float(exp_margin), float(exp_total),
            home_inj, away_inj,
            bool(hf.get("b2b")), bool(af.get("b2b")),
            pace, ruleset,
        )
        # Líneas reales (solo lectura).
        lines = db.get_market_lines(gid) or {}
        spread_line = (lines.get("spread:home") or {}).get("line")
        total_line = (lines.get("total:over") or {}).get("line")
        actual_margin = prediction.get("actual_margin")
        actual_total = prediction.get("actual_total")
        diff = {
            "margin": round(adj["shadow_exp_margin"] - float(exp_margin), 2),
            "total": round(adj["shadow_exp_total"] - float(exp_total), 2),
            "margin_vs_line": (
                round(adj["shadow_exp_margin"] - float(spread_line), 2)
                if spread_line is not None else None
            ),
            "total_vs_line": (
                round(adj["shadow_exp_total"] - float(total_line), 2)
                if total_line is not None else None
            ),
            "margin_vs_actual": (
                round(adj["shadow_exp_margin"] - float(actual_margin), 2)
                if actual_margin is not None else None
            ),
            "total_vs_actual": (
                round(adj["shadow_exp_total"] - float(actual_total), 2)
                if actual_total is not None else None
            ),
        }
        record = {
            "game_id": gid,
            "game_date": game_date,
            "ruleset_version": ruleset.get("version"),
            "current": {"exp_margin": exp_margin, "exp_total": exp_total},
            "shadow": {
                "exp_margin": round(adj["shadow_exp_margin"], 2),
                "exp_total": round(adj["shadow_exp_total"], 2),
                "home_impact": round(adj["home_impact"]["impact"], 2),
                "away_impact": round(adj["away_impact"]["impact"], 2),
                "home_usg_shift": round(adj["home_impact"]["usg_shift"], 4),
                "away_usg_shift": round(adj["away_impact"]["usg_shift"], 4),
            },
            "diff": diff,
            "lines": {"spread": spread_line, "total": total_line},
        }
        if write:
            db.log_shadow_run(record)
        results.append(record)
    return {"game_date": game_date, "ruleset_version": ruleset.get("version"),
            "games": len(results), "results": results}