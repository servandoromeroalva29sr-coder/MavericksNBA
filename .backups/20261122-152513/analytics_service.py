# -*- coding: utf-8 -*-
"""Team-market projections assembled from SQLite, the model and market lines."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from config import DEFAULT_WEIGHTS, LEAGUE_DEFAULTS
from model_engine import (
    build_features,
    build_market_rows,
    explain_projection,
    market_probabilities,
    project,
)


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


def analyze_game(db: Any, game: Dict[str, Any]) -> Dict[str, Any]:
    home_stats = db.get_team_stats(game["home_abbr"], game.get("game_date")) or {}
    away_stats = db.get_team_stats(game["away_abbr"], game.get("game_date")) or {}
    source_stats = {"home": home_stats, "away": away_stats}
    injuries = db.get_latest_injuries(str(game["game_id"]))
    weights = db.get_active_weights() or DEFAULT_WEIGHTS
    raw_lines = db.get_market_lines(str(game["game_id"]))
    lines, odds = _market_inputs(raw_lines)
    home_stats = {**home_stats, **_team_rest(db, game, game["home_abbr"])}
    away_stats = {**away_stats, **_team_rest(db, game, game["away_abbr"])}
    feature_game = dict(game)
    feature_game["home_rest"] = home_stats.get("rest_days", game.get("home_rest"))
    feature_game["away_rest"] = away_stats.get("rest_days", game.get("away_rest"))
    feature_game["home_b2b"] = home_stats.get("b2b", game.get("home_b2b", 0))
    feature_game["away_b2b"] = away_stats.get("b2b", game.get("away_b2b", 0))
    features = build_features(home_stats, away_stats, feature_game, injuries, weights)
    projection = project(features, weights)
    probabilities = market_probabilities(projection, lines, weights)
    markets = build_market_rows(projection, probabilities, odds, weights)
    reasons = explain_projection(features, projection)
    picks = _clear_picks(game, projection, probabilities, markets, lines)
    market_summary = _market_summary(game, projection, probabilities, markets, lines)
    stats_available = bool(home_stats.get("gp") and away_stats.get("gp"))
    if not stats_available:
        for pick in picks:
            pick["confidence"] = "Limitada"
    _store_prediction(db, game, features, projection, probabilities, markets, lines)
    return {
        "features": features,
        "projection": projection,
        "probabilities": probabilities,
        "markets": markets,
        "reasons": reasons,
        "picks": picks,
        "market_summary": market_summary,
        "market_lines": raw_lines,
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
        "injuries": features.get("home", {}).get("injuries", []) +
                    features.get("away", {}).get("injuries", []),
    }


def _team_rest(db: Any, game: Dict[str, Any], abbr: str) -> Dict[str, Any]:
    prefix = "home" if abbr == game["home_abbr"] else "away"
    result: Dict[str, Any] = {}
    stored_rest = game.get(f"{prefix}_rest")
    if stored_rest is not None:
        result["rest_days"] = stored_rest
        result["b2b"] = game.get(f"{prefix}_b2b", 0)
    elif game.get("game_date"):
        previous = db.get_team_last_game_date(abbr, game["game_date"])
        if previous:
            from datetime import date
            rest = max(0, (date.fromisoformat(game["game_date"]) -
                           date.fromisoformat(previous)).days - 1)
            result["rest_days"] = rest
            result["b2b"] = int(rest == 0)
    return result


def _market_summary(
    game: Dict[str, Any],
    projection: Dict[str, Any],
    probs: Dict[str, Any],
    markets: List[Dict[str, Any]],
    lines: Dict[str, float],
) -> Dict[str, Any]:
    home = str(game.get("home_abbr") or "")
    away = str(game.get("away_abbr") or "")
    blocks: List[Dict[str, Any]] = []
    edges: List[Dict[str, Any]] = []

    home_prob = float(probs.get("ml_home") or 0)
    away_prob = float(probs.get("ml_away") or 0)
    favorite = home if home_prob >= away_prob else away
    blocks.append({
        "label": "Moneyline",
        "value": f"{favorite} {max(home_prob, away_prob):.0%}",
        "detail": f"Modelo {home} {home_prob:.0%} · {away} {away_prob:.0%}",
        "positive": True,
    })

    if "spread_home" in lines:
        spread = float(lines["spread_home"])
        model_margin = float(projection.get("exp_margin") or 0)
        delta = model_margin - spread
        covering = home if delta >= 0 else away
        blocks.append({
            "label": "Spread",
            "value": f"{home} {spread:+.1f}",
            "detail": f"Modelo {model_margin:+.1f} · {covering} Δ {abs(delta):.1f}",
            "positive": abs(delta) >= 1.5,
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
        total_line = float(lines["total"])
        total_proj = float(projection.get("exp_total") or 0)
        delta = total_proj - total_line
        side = "Over" if delta >= 0 else "Under"
        blocks.append({
            "label": "Over / Under",
            "value": f"{side} {abs(delta):.1f} pts",
            "detail": f"Modelo {total_proj:.1f} · mercado {total_line:.1f}",
            "positive": abs(delta) >= 2.5,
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
        if line_key not in lines:
            continue
        model_value = float(
            projection.get("home_pts") if market_key == "tt_home"
            else projection.get("away_pts") or 0
        )
        line_value = float(lines[line_key])
        delta = model_value - line_value
        blocks.append({
            "label": label,
            "value": f"{'Over' if delta >= 0 else 'Under'} {abs(delta):.1f}",
            "detail": f"Modelo {model_value:.1f} · mercado {line_value:.1f}",
            "positive": abs(delta) >= 2.0,
        })

    positive_markets = [
        row for row in markets
        if row.get("ev_pct") is not None and float(row["ev_pct"]) > 2.0
    ]
    if positive_markets:
        best = max(positive_markets, key=lambda row: float(row.get("ev_pct") or 0))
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


def _clear_picks(
    game: Dict[str, Any],
    projection: Dict[str, Any],
    probs: Dict[str, Any],
    markets: List[Dict[str, Any]],
    lines: Dict[str, float],
) -> List[Dict[str, Any]]:
    home = game["home_abbr"]
    away = game["away_abbr"]
    picks = [
        {
            "title": "Ganador proyectado",
            "conclusion": home if projection["exp_margin"] >= 0 else away,
            "detail": f"Probabilidad ML {max(probs['ml_home'], probs['ml_away']):.0%}",
            "confidence": "Alta" if max(probs["ml_home"], probs["ml_away"]) >= .68 else
                          "Media" if max(probs["ml_home"], probs["ml_away"]) >= .58 else "Baja",
            "market": "ml",
        },
        {
            "title": "Spread proyectado",
            "conclusion": f"{home} {-projection['exp_margin']:+.1f}",
            "detail": (f"Δ {-projection['exp_margin'] - lines['spread_home']:+.1f} pts vs mercado"
                      if "spread_home" in lines else "Línea de mercado no disponible"),
            "confidence": "Alta" if max(probs["spread_home"], probs["spread_away"]) >= .68 else
                          "Media" if max(probs["spread_home"], probs["spread_away"]) >= .58 else "Baja",
            "market": "spread",
        },
        {
            "title": "Total del partido",
            "conclusion": f"{projection['exp_total']:.1f} puntos",
            "detail": (f"Δ {projection['exp_total'] - lines['total']:+.1f} pts vs mercado"
                      if "total" in lines else "Línea de mercado no disponible"),
            "confidence": "Alta" if abs(projection["exp_total"] -
                                        lines.get("total", projection["exp_total"])) >= 8 else "Media",
            "market": "total",
        },
        {
            "title": "Team Totals",
            "conclusion": f"{home} {projection['home_pts']:.1f} · {away} {projection['away_pts']:.1f}",
            "detail": (
                f"{home} Δ {projection['home_pts'] - lines['home_tt']:+.1f} · "
                f"{away} Δ {projection['away_pts'] - lines['away_tt']:+.1f} vs mercado"
                if "home_tt" in lines and "away_tt" in lines
                else "Proyección estadística; líneas reales se indican solo si están publicadas."
            ),
            "confidence": "Media",
            "market": "team_totals",
        },
    ]
    for pick in picks:
        matches = [row for row in markets if row["market"] == pick["market"] and
                   row.get("market_line") and row.get("ev_pct") is not None]
        if matches:
            best = max(matches, key=lambda row: row["ev_pct"])
            pick["value_label"] = "Ventaja" if best["ev_pct"] > 0 else "Sin valor"
            pick["value_detail"] = f"{best['label']} · EV {best['ev_pct']:+.1f}%"
    return picks


def _store_prediction(
    db: Any,
    game: Dict[str, Any],
    features: Dict[str, Any],
    projection: Dict[str, Any],
    probabilities: Dict[str, Any],
    markets: List[Dict[str, Any]],
    market_lines: Dict[str, float],
) -> None:
    if str(game.get("status") or "").lower() == "final":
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
    })
