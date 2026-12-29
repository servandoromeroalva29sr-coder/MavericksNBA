# -*- coding: utf-8 -*-
"""
training_engine.py
==================
Cierre diario y aprendizaje continuo:

  1. `settle_predictions`  -> descarga/lee marcadores finales, evalua cada
     mercado guardado y registra aciertos, errores y Brier score.
  2. `bootstrap_samples`   -> crea muestras de entrenamiento con partidos ya
     finalizados (para poder calibrar desde el primer dia).
  3. `calibrate`           -> optimizacion controlada por coordenadas con
     validacion temporal. Ajusta peso temporada/L10, localia, B2B, descanso,
     factor de bajas, mezcla de ritmo y desviaciones tipicas.
  4. Cada version se guarda en `model_weights`; se puede revertir.

No usa placeholders: todos los calculos salen de SQLite y del motor real.
"""

from __future__ import annotations

import json
import math
import statistics
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from config import (
    DEFAULT_WEIGHTS,
    MIN_GAMES_FOR_TRAINING,
    WEIGHT_BOUNDS,
)
from model_engine import (
    LEAGUE_DEFAULTS,
    aggregate_team_windows,
    build_features,
    build_market_rows,
    brier_score,
    game_minutes,
    market_probabilities,
    project,
    settle_market_result,
    team_totals_from_boxscore,
)
from analytics_service import effective_prediction_lines
from core.math_engine import (
    calculate_clv_from_market,
    fractional_kelly_stake,
    aggregate_clv_metrics,
)

ProgressFn = Optional[Callable[[str, Optional[float]], None]]


def _emit(progress: ProgressFn, msg: str, pct: Optional[float] = None) -> None:
    if progress:
        try:
            progress(msg, pct)
        except Exception:
            pass


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _optional_line(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# ============================================================================
# 1. CIERRE DE JORNADA
# ============================================================================
def settle_predictions(db, game_date: Optional[str] = None,
                       progress: ProgressFn = None) -> Dict[str, Any]:
    """
    Liquida todas las predicciones cuyo partido ya tiene marcador final.
    Guarda resultados por mercado y crea la muestra de entrenamiento.
    """
    _emit(progress, "Buscando resultados finales...", 10)
    pending = db.get_unsettled_predictions()
    if game_date:
        pending = [p for p in pending if str(p.get("game_date")) <= game_date]
    settled = 0
    skipped = 0
    details: List[Dict[str, Any]] = []
    weights = db.get_active_weights()

    for pred in pending:
        gid = pred.get("game_id")
        game = db.get_game(gid) or {}
        hs = game.get("home_score")
        as_ = game.get("away_score")
        if game.get("status") != "Final" or hs is None or as_ is None:
            skipped += 1
            continue
        hs, as_ = int(hs), int(as_)
        margin = hs - as_
        total = hs + as_
        
        # Fill in missing spread/total lines from market_lines for accurate settlement
        pred = effective_prediction_lines(db, pred) or pred
        
        features = pred.get("features") or {}
        exp_margin = pred.get("exp_margin")
        exp_total = pred.get("exp_total")
        home_pts = pred.get("home_pts")
        away_pts = pred.get("away_pts")
        if exp_margin is None or exp_total is None:
            try:
                proj = project(features, weights) if features else {}
            except Exception:
                proj = {}
            if exp_margin is None:
                exp_margin = proj.get("exp_margin")
            if exp_total is None:
                exp_total = proj.get("exp_total")
            if home_pts is None:
                home_pts = proj.get("home_pts")
            if away_pts is None:
                away_pts = proj.get("away_pts")
        exp_margin = _safe_float(exp_margin, 0.0)
        exp_total = _safe_float(exp_total, 0.0)
        home_pts = _safe_float(home_pts, 0.0)
        away_pts = _safe_float(away_pts, 0.0)
        spread_home = _optional_line(pred.get("spread_line"))
        total_line = _optional_line(pred.get("total_line"))
        home_tt_line = _optional_line(pred.get("home_tt_line"))
        away_tt_line = _optional_line(pred.get("away_tt_line"))
        p_home_ml = _safe_float(pred.get("prob_home_ml"), 0.5)
        p_home_spread = _safe_float(pred.get("prob_home_spread"), 0.5)
        p_away_spread = _safe_float(pred.get("prob_away_spread"), 0.5)
        p_over = _safe_float(pred.get("prob_over"), 0.5)
        p_under = _safe_float(pred.get("prob_under"), 0.5)
        p_htt_over = _safe_float(pred.get("prob_home_tt_over"), 0.5)
        p_htt_under = _safe_float(pred.get("prob_home_tt_under"), 0.5)
        p_att_over = _safe_float(pred.get("prob_away_tt_over"), 0.5)
        p_att_under = _safe_float(pred.get("prob_away_tt_under"), 0.5)

        res_ml = settle_market_result(
            p_home_ml, margin, None, "home" if p_home_ml >= 0.5 else "away", "ml"
        )
        spread_selection = "home" if p_home_spread >= p_away_spread else "away"
        # `line` debe ser el handicap del equipo elegido, no siempre el del local.
        spread_selection_line = (
            spread_home if spread_selection == "home" else -spread_home
        ) if spread_home is not None else None
        res_spread = (
            settle_market_result(
                p_home_spread if spread_selection == "home" else p_away_spread,
                margin, spread_selection_line, spread_selection, "spread"
            )
            if spread_home is not None else None
        )
        res_total = settle_market_result(
            p_over, total, total_line, "over" if p_over >= p_under else "under", "total"
        )
        res_htt = settle_market_result(
            p_htt_over, hs, home_tt_line,
            "over" if p_htt_over >= p_htt_under else "under", "tt_home"
        )
        res_att = settle_market_result(
            p_att_over, as_, away_tt_line,
            "over" if p_att_over >= p_att_under else "under", "tt_away"
        )
        outcome_home = 1 if margin > 0 else 0
        brier = brier_score(p_home_ml, outcome_home)
        # Log Loss (perdida logarítmica) del ML local, con clipping anti-log(0).
        _p = min(max(p_home_ml, 1e-9), 1 - 1e-9)
        log_loss = -(outcome_home * math.log(_p) + (1 - outcome_home) * math.log(1 - _p))

        # --- CLV (Closing Line Value) vs línea de cierre pre-partido ---
        # Get closing odds from market_lines (is_closing=1) for accurate CLV
        # For spread/total, we need odds not lines; for ML, odds are already correct
        game_id = pred.get("game_id")
        closing_odds = {}
        if game_id and db is not None:
            try:
                ml = db.get_market_lines(game_id)
                for key, v in ml.items():
                    if v.get("is_closing"):
                        market, _, selection = key.partition(":")
                        if market == "spread":
                            if selection == "home_closing":
                                closing_odds["spread_home"] = v.get("odds")
                            elif selection == "away_closing":
                                closing_odds["spread_away"] = v.get("odds")
                        elif market == "total":
                            if selection == "over_closing":
                                closing_odds["total_over"] = v.get("odds")
                            elif selection == "under_closing":
                                closing_odds["total_under"] = v.get("odds")
                        elif market == "ml":
                            if selection == "home_closing":
                                closing_odds["ml_home"] = v.get("odds")
                            elif selection == "away_closing":
                                closing_odds["ml_away"] = v.get("odds")
            except Exception:
                pass
        
        # Solo calcular CLV real cuando existan cuotas de cierre reales (sin fallback sintético -110/-108)
        spread_closing_real = bool(
            closing_odds.get("spread_home") is not None
            and closing_odds.get("spread_away") is not None
        )
        total_closing_real = bool(
            closing_odds.get("total_over") is not None
            and closing_odds.get("total_under") is not None
        )
        if "ml_home" not in closing_odds or closing_odds.get("ml_home") is None:
            closing_odds["ml_home"] = pred.get("closing_ml_home")
        if "ml_away" not in closing_odds or closing_odds.get("ml_away") is None:
            closing_odds["ml_away"] = pred.get("closing_ml_away")
        ml_closing_real = bool(
            closing_odds.get("ml_home") is not None
            and closing_odds.get("ml_away") is not None
        )
        
        # Build closing lines dict for CLV calculation (use odds, not lines)
        closing_lines = {}
        for k, v in closing_odds.items():
            if v is not None:
                closing_lines[k] = v
        
        # Initialize odds variables for Kelly calculation
        spread_odds = None
        total_odds = None
        ml_odds = None
        
        # Initialize CLV variables
        clv_spread = None
        clv_total = None
        clv_ml = None
        
        # Calculate CLV for each market using new function
        clv_metrics = {}
        
        # Spread CLV (solo con cierre real)
        if spread_home is not None:
            spread_sel = "home" if pred.get("prob_home_spread", 0.5) >= pred.get("prob_away_spread", 0.5) else "away"
            spread_prob = pred.get(f"prob_{spread_sel}_spread", 0.5)
            spread_odds = (pred.get("odds") or {}).get(f"spread:{spread_sel}", {}).get("odds")
            if spread_odds and spread_closing_real:
                clv_spread = calculate_clv_from_market(
                    pick_key=f"spread:{spread_sel}",
                    pick_odds=spread_odds,
                    pick_prob=spread_prob,
                    closing_lines=closing_lines,
                    market="spread"
                )
        
        # Total CLV (solo con cierre real)
        total_line = _optional_line(pred.get("total_line"))
        if total_line is not None:
            total_sel = "over" if pred.get("prob_over", 0.5) >= pred.get("prob_under", 0.5) else "under"
            total_prob = pred.get(f"prob_{total_sel}", 0.5)
            total_odds = (pred.get("odds") or {}).get(f"total:{total_sel}", {}).get("odds")
            if total_odds and total_closing_real:
                clv_total = calculate_clv_from_market(
                    pick_key=f"total:{total_sel}",
                    pick_odds=total_odds,
                    pick_prob=total_prob,
                    closing_lines=closing_lines,
                    market="total"
                )
        
        # ML CLV (solo con cierre real)
        ml_sel = "home" if pred.get("prob_home_ml", 0.5) >= pred.get("prob_away_ml", 0.5) else "away"
        ml_prob = pred.get(f"prob_{ml_sel}_ml", 0.5)
        ml_odds = (pred.get("odds") or {}).get(f"ml:{ml_sel}", {}).get("odds")
        if ml_odds and ml_closing_real:
            clv_ml = calculate_clv_from_market(
                pick_key=f"ml:{ml_sel}",
                pick_odds=ml_odds,
                pick_prob=ml_prob,
                closing_lines=closing_lines,
                market="ml"
            )
        
        # Extract CLV values for backward compatibility
        clv_spread_val = clv_spread.get("clv") if clv_spread else None
        clv_total_val = clv_total.get("clv") if clv_total else None
        clv_ml_val = clv_ml.get("clv") if clv_ml else None
        
        # Fractional Kelly stake sizing
        spread_sel = "home" if pred.get("prob_home_spread", 0.5) >= pred.get("prob_away_spread", 0.5) else "away"
        kelly_spread = None
        if spread_odds:
            kelly_spread = fractional_kelly_stake(
                probability=pred.get(f"prob_{spread_sel}_spread", 0.5),
                decimal_odds=spread_odds,
                fraction=0.25,
                max_stake=0.025,
                min_prob_for_kelly=0.51
            )
        
        total_sel = "over" if pred.get("prob_over", 0.5) >= pred.get("prob_under", 0.5) else "under"
        kelly_total = None
        if total_odds:
            kelly_total = fractional_kelly_stake(
                probability=pred.get(f"prob_{total_sel}", 0.5),
                decimal_odds=total_odds,
                fraction=0.25,
                max_stake=0.025,
                min_prob_for_kelly=0.51
            )
        
        kelly_ml = None
        if ml_odds:
            kelly_ml = fractional_kelly_stake(
                probability=ml_prob,
                decimal_odds=ml_odds,
                fraction=0.25,
                max_stake=0.025,
                min_prob_for_kelly=0.51
            )

        results = {
            "actual_home_score": hs,
            "actual_away_score": as_,
            "actual_margin": margin,
            "actual_total": total,
            "res_ml": res_ml,
            "res_spread": res_spread,
            "res_total": res_total,
            "res_home_tt": res_htt,
            "res_away_tt": res_att,
            "brier_ml": round(brier, 6),
            "log_loss": round(log_loss, 6),
            "err_margin": round(margin - exp_margin, 3),
            "err_total": round(total - exp_total, 3),
            "clv_spread": clv_spread_val,
            "clv_total": clv_total_val,
            "clv_ml": clv_ml_val,
            "clv_spread_pct": clv_spread.get("clv_pct") if clv_spread else None,
            "clv_total_pct": clv_total.get("clv_pct") if clv_total else None,
            "clv_ml_pct": clv_ml.get("clv_pct") if clv_ml else None,
            "clv_spread_fair_prob": clv_spread.get("fair_prob") if clv_spread else None,
            "clv_total_fair_prob": clv_total.get("fair_prob") if clv_total else None,
            "clv_ml_fair_prob": clv_ml.get("fair_prob") if clv_ml else None,
            "clv_spread_beat": clv_spread.get("beat_closing") if clv_spread else None,
            "clv_total_beat": clv_total.get("beat_closing") if clv_total else None,
            "clv_ml_beat": clv_ml.get("beat_closing") if clv_ml else None,
            "kelly_spread_stake": kelly_spread.get("recommended_stake") if kelly_spread else None,
            "kelly_spread_ev": kelly_spread.get("ev_per_unit") if kelly_spread else None,
            "kelly_total_stake": kelly_total.get("recommended_stake") if kelly_total else None,
            "kelly_total_ev": kelly_total.get("ev_per_unit") if kelly_total else None,
            "kelly_ml_stake": kelly_ml.get("recommended_stake") if kelly_ml else None,
            "kelly_ml_ev": kelly_ml.get("ev_per_unit") if kelly_ml else None,
        }
        db.mark_prediction_settled(gid, results)
        if features:
            db.save_training_sample(
                {
                    "game_id": gid,
                    "game_date": pred.get("game_date"),
                    "features": features,
                    "actual_margin": margin,
                    "actual_total": total,
                    "actual_home_score": hs,
                    "actual_away_score": as_,
                    "source": "settled",
                }
            )
        settled += 1
        details.append({"game_id": gid, **results})
        _emit(progress, f"Liquidado {gid}", 10 + min(80, settled * 2))

    _emit(progress, f"Jornada cerrada: {settled} partidos", 100)
    return {"settled": settled, "skipped": skipped, "details": details}


# ============================================================================
# 2. BOOTSTRAP
# ============================================================================
def _historical_team_stats(
    games: Sequence[Dict[str, Any]], game_date: str,
    league: Dict[str, float], minimum_games: int = 3,
) -> Optional[Tuple[Dict[str, Any], int, int]]:
    if len(games) < minimum_games:
        return None

    # Mismo agregador que el vivo (model_engine.aggregate_team_windows):
    # con totales de boxscore usa posesiones/FF reales por ventana; con
    # filas solo-marcador (historico sin boxscore) cae a ritmo de liga y
    # FF de liga, marcado pace_estimated/ff_opp_estimated. Sin suavizados
    # ad-hoc: el shrinkage por muestra vive en _blend_team para ambos.
    records = [{
        "game_date": g.get("game_date"), "venue": g.get("venue"),
        "points_for": g.get("points_for"), "points_against": g.get("points_against"),
        "totals_for": g.get("totals_for"), "totals_against": g.get("totals_against"),
        "minutes": g.get("minutes"),
    } for g in games]
    agg = aggregate_team_windows(records, league=league) or {}
    stats: Dict[str, Any] = {
        "gp": len(games),
        "wins": sum(1 for row in games if float(row["points_for"]) > float(row["points_against"])),
        "losses": 0,
        "pts_pg": agg.get("pts_pg"), "opp_pts_pg": agg.get("opp_pts_pg"),
        "pace": agg.get("pace") if agg.get("pace") is not None else float(league["pace"]),
        "ortg": agg.get("ortg"), "drtg": agg.get("drtg"), "net_rtg": agg.get("net_rtg"),
        "efg_pct": league["efg_pct"], "tov_pct": league["tov_pct"],
        "orb_pct": league["orb_pct"], "ft_rate": league["ft_rate"],
        "opp_efg_pct": league["opp_efg_pct"], "opp_tov_pct": league["opp_tov_pct"],
        "opp_orb_pct": league["opp_orb_pct"], "opp_ft_rate": league["opp_ft_rate"],
        "threep_ar": None, "opp_threep_ar": None,
        "source": "historical_score_rollup",
        "ff_opp_estimated": 1,
        "last_game_date": games[-1]["game_date"],
    }
    stats["losses"] = stats["gp"] - stats["wins"]
    for key, value in agg.items():
        if value is not None:
            stats[key] = value
    if not agg.get("poss_gp"):
        stats["source"] = "historical_score_rollup"

    try:
        days_since = (
            date.fromisoformat(game_date)
            - date.fromisoformat(str(games[-1]["game_date"]))
        ).days
    except ValueError:
        return None
    rest = max(days_since - 1, 0)
    return stats, rest, int(days_since == 1)


def bootstrap_samples(db, connector=None, days: int = 45,
                      max_games: int = 160,
                      progress: ProgressFn = None) -> Dict[str, Any]:
    """
    Construye muestras cronológicas solo con partidos previos al día evaluado.
    No usa estadísticas actuales para reconstruir partidos históricos.
    """
    _emit(progress, "Preparando muestras historicas...", 5)
    cutoff = (date.today() - timedelta(days=max(days, 7))).isoformat()
    games = db.query(
        "SELECT * FROM games WHERE status='Final' AND game_date>=? "
        "AND home_score IS NOT NULL AND away_score IS NOT NULL "
        "ORDER BY game_date, start_time, game_id",
        (cutoff,),
    )
    if not games:
        return {"created": 0, "reason": "sin partidos finales en la base"}
    targets = games[-max_games:]
    target_ids = {str(game["game_id"]) for game in targets}
    settled_ids = {
        str(row["game_id"])
        for row in db.query(
            "SELECT game_id FROM training_samples WHERE source='settled'"
        )
    }
    league = dict(LEAGUE_DEFAULTS)
    weights = db.get_active_weights()
    history: Dict[str, List[Dict[str, Any]]] = {}
    created = 0
    new_samples: List[Dict[str, Any]] = []
    games_by_day: Dict[str, List[Dict[str, Any]]] = {}
    for game in games:
        games_by_day.setdefault(str(game["game_date"]), []).append(game)
    processed = 0
    for game_day in sorted(games_by_day):
        day_games = games_by_day[game_day]
        for game in day_games:
            game_id = str(game["game_id"])
            home_abbr = str(game["home_abbr"])
            away_abbr = str(game["away_abbr"])
            home_context = _historical_team_stats(
                history.get(home_abbr, []), game_day, league
            )
            away_context = _historical_team_stats(
                history.get(away_abbr, []), game_day, league
            )

            if (
                game_id in target_ids
                and game_id not in settled_ids
                and home_context is not None
                and away_context is not None
            ):
                home_stats, home_rest, home_b2b = home_context
                away_stats, away_rest, away_b2b = away_context
                game_features = dict(game)
                game_features.update({
                    "home_rest": home_rest,
                    "home_b2b": home_b2b,
                    "away_rest": away_rest,
                    "away_b2b": away_b2b,
                })
                features = build_features(
                    home_stats, away_stats, game_features, injuries=[],
                    weights=weights, league=league,
                )
                features["meta"]["training_basis"] = "prior_completed_games"
                features["meta"]["stats_as_of"] = (
                    date.fromisoformat(game_day) - timedelta(days=1)
                ).isoformat()
                new_samples.append({
                    "game_id": game_id,
                    "game_date": game_day,
                    "features": features,
                    "actual_margin": int(game["home_score"]) - int(game["away_score"]),
                    "actual_total": int(game["home_score"]) + int(game["away_score"]),
                    "actual_home_score": int(game["home_score"]),
                    "actual_away_score": int(game["away_score"]),
                    "source": "rolling_bootstrap",
                })
                created += 1

            processed += 1
            if processed % 10 == 0:
                _emit(
                    progress, f"Muestras historicas: {created}",
                    5 + min(70, processed),
                )

        for game in day_games:
            home_abbr = str(game["home_abbr"])
            away_abbr = str(game["away_abbr"])
            home_score = int(game["home_score"])
            away_score = int(game["away_score"])
            # Totales reales si la fila trae boxscore (columna existente);
            # si no, quedan en None y el agregador usa ritmo de liga.
            _bs_raw = game.get("boxscore_json") or "{}"
            try:
                _bs = json.loads(_bs_raw) if isinstance(_bs_raw, str) else (_bs_raw or {})
            except Exception:
                _bs = {}
            _totals = team_totals_from_boxscore(_bs)
            _ps_raw = game.get("period_scores_json") or "{}"
            try:
                _ps = json.loads(_ps_raw) if isinstance(_ps_raw, str) else (_ps_raw or {})
            except Exception:
                _ps = {}
            _minutes = game_minutes({**game, "period_scores": _ps})
            history.setdefault(home_abbr, []).append({
                "game_date": game_day, "points_for": home_score,
                "points_against": away_score, "venue": "home",
                "totals_for": _totals.get(home_abbr), "totals_against": _totals.get(away_abbr),
                "minutes": _minutes,
            })
            history.setdefault(away_abbr, []).append({
                "game_date": game_day, "points_for": away_score,
                "points_against": home_score, "venue": "away",
                "totals_for": _totals.get(away_abbr), "totals_against": _totals.get(home_abbr),
                "minutes": _minutes,
            })
    _emit(progress, f"{created} muestras historicas creadas", 100)
    if new_samples:
        db.execute(
            "DELETE FROM training_samples WHERE source IN ('bootstrap', 'rolling_bootstrap')"
        )
        for sample in new_samples:
            db.save_training_sample(sample)
    elif int((db.query_one(
        "SELECT COUNT(*) AS count FROM training_samples "
        "WHERE source IN ('bootstrap', 'rolling_bootstrap')"
    ) or {}).get("count") or 0):
        return {
            "ok": False,
            "created": 0,
            "reason": "sin muestras cronologicas nuevas; se conservaron las anteriores",
            "total": db.count_training_samples(),
        }
    db.set_meta("training_samples_builder_version", "rolling_boxscore_v2")
    return {
        "ok": True,
        "rebuilt": True,
        "created": created,
        "total": db.count_training_samples(),
        "version": "rolling_boxscore_v2",
    }


# ============================================================================
# 3. CALIBRACION
# ============================================================================
def _recompute_metrics(samples: Sequence[Dict[str, Any]], weights: Dict[str, float]) -> Dict[str, float]:
    empty = {"n": 0, "mae_margin": None, "mae_total": None, "brier_ml": None,
             "log_loss_ml": None, "brier_reliability": None, "brier_resolution": None,
             "brier_uncertainty": None, "ada_ece": None,
             "rmse_margin": None, "rmse_total": None, "acc_ml": 0.0}
    if not samples:
        return dict(empty)
    err_m, err_t, briers, hits = [], [], [], []
    probs_list: list[float] = []
    outcomes: list[int] = []
    log_losses: list[float] = []
    for s in samples:
        try:
            proj = project(s["features"], weights)
            probs = market_probabilities(proj, None, weights)
        except Exception:
            continue
        am = _safe_float(s.get("actual_margin"))
        at = _safe_float(s.get("actual_total"))
        err_m.append(abs(am - _safe_float(proj.get("exp_margin"))))
        err_t.append(abs(at - _safe_float(proj.get("exp_total"))))
        outcome = 1 if am > 0 else 0
        p_home = float(probs.get("ml_home") or 0.5)
        p_home = min(0.999, max(0.001, p_home))
        briers.append(brier_score(p_home, outcome))
        hits.append(1 if (p_home >= 0.5) == (outcome == 1) else 0)
        probs_list.append(p_home)
        outcomes.append(outcome)
        log_losses.append(-(outcome * math.log(p_home) + (1 - outcome) * math.log(1.0 - p_home)))
    n = len(err_m)
    if not n:
        return dict(empty)

    # Murphy (1973) con cubetas de igual masa ordenadas por probabilidad.
    paired = sorted(zip(probs_list, outcomes), key=lambda x: x[0])
    n_bins = 10 if n >= 100 else 5 if n >= 50 else 3
    bin_size = max(1, n // n_bins)
    y_bar = sum(outcomes) / n if n else 0.0
    reliability = 0.0
    resolution = 0.0
    ada_ece = 0.0
    for start in range(0, n, bin_size):
        chunk = paired[start:start + bin_size]
        if not chunk:
            continue
        nk = len(chunk)
        p_k = sum(p for p, _ in chunk) / nk
        y_k = sum(o for _, o in chunk) / nk
        reliability += nk * (p_k - y_k) ** 2
        resolution += nk * (y_k - y_bar) ** 2
        ada_ece += (nk / n) * abs(p_k - y_k)
    reliability /= n
    resolution /= n

    return {
        "n": n,
        "mae_margin": round(sum(err_m) / n, 4),
        "mae_total": round(sum(err_t) / n, 4),
        "rmse_margin": round(math.sqrt(sum(e * e for e in err_m) / n), 4),
        "rmse_total": round(math.sqrt(sum(e * e for e in err_t) / n), 4),
        "brier_ml": round(sum(briers) / n, 6),
        "log_loss_ml": round(sum(log_losses) / n, 6),
        "brier_reliability": round(reliability, 6),
        "brier_resolution": round(resolution, 6),
        "brier_uncertainty": round(y_bar * (1.0 - y_bar), 6),
        "ada_ece": round(ada_ece, 6),
        "acc_ml": round(sum(hits) / n, 4),
    }


def _objective(metrics: Dict[str, float]) -> float:
    if not metrics.get("n"):
        return 1e9
    mae_m = metrics.get("mae_margin")
    mae_t = metrics.get("mae_total")
    brier = metrics.get("brier_ml")
    log_loss = metrics.get("log_loss_ml")
    reliability = metrics.get("brier_reliability")
    mae_m = 20.0 if mae_m is None else mae_m
    mae_t = 30.0 if mae_t is None else mae_t
    brier = 0.25 if brier is None else brier
    log_loss = 0.693 if log_loss is None else log_loss
    reliability = 0.01 if reliability is None else reliability
    # Sin accuracy: manda la calibración probabilística (Log-Loss + Brier/Murphy).
    return (mae_m / 12.0) + (mae_t / 18.0) + 0.45 * brier + 0.25 * log_loss + 0.20 * reliability


def _chronological_split(
    samples: Sequence[Dict[str, Any]], target_validation_size: int,
    min_train_size: int = 15, min_validation_size: int = 7,
) -> Optional[Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]]:
    split_index = max(min_train_size, len(samples) - target_validation_size)
    if split_index >= len(samples):
        return None
    boundary_date = samples[split_index].get("game_date")
    while split_index > 0 and samples[split_index - 1].get("game_date") == boundary_date:
        split_index -= 1
    train = list(samples[:split_index])
    validation = list(samples[split_index:])
    if len(train) < min_train_size or len(validation) < min_validation_size:
        return None
    last_train_date = train[-1].get("game_date")
    first_validation_date = validation[0].get("game_date")
    if (
        not last_train_date or not first_validation_date
        or str(last_train_date) >= str(first_validation_date)
    ):
        return None
    return train, validation


def _fit_sigmas(samples: Sequence[Dict[str, Any]], weights: Dict[str, float]) -> Tuple[float, float, float]:
    em, et, ett = [], [], []
    for s in samples:
        try:
            proj = project(s["features"], weights)
        except Exception:
            continue
        am = _safe_float(s.get("actual_margin"))
        at = _safe_float(s.get("actual_total"))
        em.append(am - _safe_float(proj.get("exp_margin")))
        et.append(at - _safe_float(proj.get("exp_total")))
        if s.get("actual_home_score") is not None:
            ett.append(_safe_float(s["actual_home_score"]) - _safe_float(proj.get("home_pts")))
        if s.get("actual_away_score") is not None:
            ett.append(_safe_float(s["actual_away_score"]) - _safe_float(proj.get("away_pts")))
    def sd(vals, default, lo, hi):
        if len(vals) < 5:
            return default
        try:
            v = statistics.pstdev(vals)
            return max(lo, min(hi, v))
        except Exception:
            return default
    return (
        round(sd(em, DEFAULT_WEIGHTS["margin_sd"], 11.0, 14.0), 2),
        round(sd(et, DEFAULT_WEIGHTS["total_sd"], 16.0, 20.0), 2),
        round(sd(ett, DEFAULT_WEIGHTS["team_total_sd"], 10.5, 14.0), 2),
    )


# Grid de calibracion SIN rating_shrink (Fase 6): esa dimension quedo
# inerte en Fase 2 (el shrinkage vive en _blend_team por muestra n/(n+k));
# buscarla solo gastaba evaluaciones y podia distorsionar la seleccion.
# La clave sigue existiendo en DEFAULT_WEIGHTS/model_weights por
# compatibilidad, pero calibrate ya no la optimiza ni la mezcla.
CALIBRATION_GRIDS: Dict[str, List[float]] = {
    "season_weight": [round(0.20 + 0.05 * i, 2) for i in range(15)],
    "home_court": [round(0.0 + 0.25 * i, 2) for i in range(13)],
    "b2b_penalty": [round(0.0 + 0.25 * i, 2) for i in range(13)],
    "rest_bonus": [round(0.0 + 0.25 * i, 2) for i in range(7)],
    "injury_factor": [round(0.20 + 0.10 * i, 2) for i in range(13)],
    "pace_blend": [round(0.55 + 0.05 * i, 2) for i in range(10)],
    "ff_weight": [round(0.0 + 0.1 * i, 2) for i in range(11)],
}
CALIBRATION_BLEND_KEYS = (
    "season_weight", "home_court", "b2b_penalty", "rest_bonus",
    "injury_factor", "pace_blend", "ff_weight",
)


def calibrate(db, progress: ProgressFn = None, force: bool = False) -> Dict[str, Any]:
    """
    Optimizacion por coordenadas con validacion temporal y versionado.
    Devuelve un resumen apto para mostrar en la UI.
    """
    samples = db.get_training_samples(2000)
    n = len(samples)
    if n < MIN_GAMES_FOR_TRAINING:
        return {
            "ok": False,
            "reason": "datos_insuficientes",
            "message": (
                f"Se necesitan {MIN_GAMES_FOR_TRAINING} partidos con resultado para "
                f"calibrar y validar cronológicamente (hay {n})."
                + (
                    " No se activa una calibración forzada sin muestra de validación."
                    if force else ""
                )
            ),
            "n": n,
        }
    _emit(progress, f"Calibrando con {n} partidos...", 5)
    # Mantener cada jornada junta evita que el mismo día aparezca en train y val.
    samples = sorted(samples, key=lambda s: (s.get("game_date") or "", s.get("game_id") or ""))
    if n >= 40:
        n_val = max(8, int(n * 0.30))
    else:
        n_val = max(7, int(n * 0.25))
    split = _chronological_split(samples, n_val)
    if split is None:
        return {
            "ok": False,
            "reason": "validacion_temporal_insuficiente",
            "message": "No hay suficientes jornadas separadas para reservar una validación temporal.",
            "n": n,
        }
    train, val = split
    old = dict(db.get_active_weights())
    old_train_metrics = _recompute_metrics(train, old)
    old_metrics = _recompute_metrics(val, old)
    old_score = _objective(old_metrics)

    current = dict(old)
    grids = CALIBRATION_GRIDS
    best_score = _objective(old_train_metrics)
    best = dict(current)
    passes = 2
    total_steps = passes * len(grids)
    step_i = 0
    for _pass in range(passes):
        for name, grid in grids.items():
            step_i += 1
            _emit(progress, f"Optimizando {name} (pasada {_pass + 1})", 5 + 85 * step_i / total_steps)
            local_best = best.get(name, DEFAULT_WEIGHTS.get(name))
            local_score = best_score
            for value in grid:
                cand = dict(best)
                cand[name] = value
                if name == "season_weight":
                    cand["l10_weight"] = round(max(0.10, min(0.80, 1.0 - value)), 3)
                metrics = _recompute_metrics(train, cand)
                score = _objective(metrics)
                if score < local_score - 1e-9:
                    local_score = score
                    local_best = value
            if local_best != best.get(name):
                best[name] = local_best
                if name == "season_weight":
                    best["l10_weight"] = round(max(0.10, min(0.80, 1.0 - local_best)), 3)
                best_score = local_score

    # calibracion controlada: acercarse al optimo sin saltos bruscos
    shrink = 0.70
    final = dict(old)
    for key in CALIBRATION_BLEND_KEYS:
        ov = _safe_float(old.get(key), DEFAULT_WEIGHTS[key])
        bv = _safe_float(best.get(key), ov)
        lo, hi = WEIGHT_BOUNDS.get(key, (None, None))
        blended = ov + shrink * (bv - ov)
        if lo is not None:
            blended = max(lo, min(hi, blended))
        final[key] = round(blended, 3)
    final["l10_weight"] = round(max(0.10, min(0.80, 1.0 - final["season_weight"])), 3)

    # Las desviaciones se ajustan solo con train; val queda intacto para evaluar.
    margin_sd, total_sd, tt_sd = _fit_sigmas(train, final)
    final["margin_sd"] = margin_sd
    final["total_sd"] = total_sd
    final["team_total_sd"] = tt_sd

    new_metrics = _recompute_metrics(val, final)
    new_score = _objective(new_metrics)
    improved = new_score < old_score - 1e-6
    version = db.next_weight_version()
    final["version"] = version
    notes = (
        f"Calibracion automatica: {n} partidos ({len(train)} train / {len(val)} val). "
        f"Objetivo {old_score:.4f} -> {new_score:.4f}. "
        f"{'Mejora' if improved else 'Sin mejora: version guardada inactiva'}."
    )
    db.save_model_weights(final, new_metrics, notes=notes, activate=bool(improved))
    _emit(progress, "Calibracion completada", 100)
    return {
        "ok": True,
        "version": version,
        "activated": bool(improved),
        "improved": improved,
        "n": n,
        "train_n": len(train),
        "val_n": len(val),
        "old_metrics": old_metrics,
        "new_metrics": new_metrics,
        "old_objective": round(old_score, 6),
        "new_objective": round(new_score, 6),
        "weights": final,
        "notes": notes,
    }


# ============================================================================
# 4. CICLO COMPLETO
# ============================================================================
def close_and_learn(db, connector=None, progress: ProgressFn = None,
                    auto_calibrate: bool = True,
                    force_calibrate: bool = False) -> Dict[str, Any]:
    """
    Ciclo post-partido: liquidar, crear muestras si faltan y calibrar.
    """
    result: Dict[str, Any] = {"ok": True}
    try:
        settle = settle_predictions(db, progress=progress)
        result["settle"] = settle
    except Exception as exc:
        result["ok"] = False
        result["settle_error"] = f"{type(exc).__name__}: {exc}"
        settle = {"settled": 0}

    samples = db.count_training_samples()
    bootstrap_result = {}
    if (
        db.get_meta("training_samples_builder_version") != "rolling_boxscore_v2"
        or samples < MIN_GAMES_FOR_TRAINING
    ):
        try:
            bootstrap_result = bootstrap_samples(
                db, connector, days=60, progress=progress
            )
            result["bootstrap"] = bootstrap_result
            samples = db.count_training_samples()
        except Exception as exc:
            result["bootstrap_error"] = f"{type(exc).__name__}: {exc}"

    active_version = int(db.get_active_weights().get("version") or 0)
    calibration_due = (
        force_calibrate or int((result.get("settle") or {}).get("settled") or 0) > 0
        or active_version == 0 or bool(bootstrap_result.get("rebuilt"))
    )
    if auto_calibrate and calibration_due and samples >= MIN_GAMES_FOR_TRAINING:
        try:
            result["calibration"] = calibrate(db, progress=progress)
        except Exception as exc:
            result["calibration"] = {
                "ok": False, "reason": "error", "message": f"{type(exc).__name__}: {exc}"
            }
    elif not calibration_due:
        result["calibration"] = {
            "ok": False,
            "reason": "sin_resultados_nuevos",
            "message": "No hay resultados nuevos desde la última calibración.",
            "n": samples,
        }
    else:
        result["calibration"] = {
            "ok": False,
            "reason": "datos_insuficientes",
            "message": f"Hay {samples} muestras; se requieren {MIN_GAMES_FOR_TRAINING}.",
            "n": samples,
        }
    result["samples"] = db.count_training_samples()
    return result


# ============================================================================
# 5. REPORTE DE RENDIMIENTO
# ============================================================================
def learning_insights(db, rows: Optional[List[Dict[str, Any]]] = None,
                      limit: int = 8) -> Dict[str, Any]:
    """Explica los fallos recientes y detecta patrones de error del modelo.

    No cambia pesos: produce un diagnóstico legible (qué se proyectó, qué pasó
    y qué contexto pudo pasarse por alto) para que el aprendizaje sea auditable.
    """
    rows = rows if rows is not None else db.get_market_performance()
    lessons: List[Dict[str, Any]] = []
    total_errors: List[float] = []
    margin_errors: List[float] = []
    upset_misses = 0
    injury_misses = 0
    b2b_misses = 0
    checked = 0

    def context_bits(home: str, away: str, hf: Dict[str, Any],
                     af: Dict[str, Any], feats: Dict[str, Any]) -> List[str]:
        bits: List[str] = []
        for abbr, team in ((home, hf), (away, af)):
            impact = float(team.get("inj_total") or 0)
            if impact >= 6:
                bits.append(f"{abbr} con {impact:.1f} pts de impacto por bajas")
            if int(team.get("b2b") or 0):
                bits.append(f"{abbr} en back-to-back")
            season = team.get("season_ortg")
            recent = team.get("recent_ortg")
            if season is not None and recent is not None:
                gap = float(recent) - float(season)
                if abs(gap) >= 4:
                    bits.append(
                        f"{abbr} {'mejor' if gap > 0 else 'peor'} ofensiva reciente "
                        f"({gap:+.1f} pts/100)"
                    )
        return bits

    for row in rows:
        home = str(row.get("home_abbr") or "")
        away = str(row.get("away_abbr") or "")
        if not home or not away:
            continue
        checked += 1
        getter = getattr(db, "get_prediction", None)
        prediction = (getter(str(row.get("game_id"))) if callable(getter) else None) or {}
        feats = prediction.get("features") or {}
        hf = feats.get("home") or {}
        af = feats.get("away") or {}
        context = context_bits(home, away, hf, af, feats)
        actual_margin = row.get("actual_margin")
        actual_total = row.get("actual_total")
        exp_margin = row.get("exp_margin")
        exp_total = row.get("exp_total")
        score = (
            f"{row.get('away_score')}–{row.get('home_score')}"
            if row.get("away_score") is not None and row.get("home_score") is not None
            else None
        )
        matchup = f"{away} @ {home}"

        if (
            row.get("res_total") == 0
            and actual_total is not None and exp_total is not None
            and row.get("total_line") is not None
        ):
            error = float(exp_total) - float(actual_total)
            total_errors.append(error)
            over_prob = float(row.get("prob_over") or 0)
            under_prob = float(row.get("prob_under") or 0)
            selection = "OVER" if over_prob >= under_prob else "UNDER"
            line = float(row.get("total_line"))
            bias = "subestimó" if error < 0 else "sobreestimó"
            side_word = "por debajo" if float(actual_total) < line else "por encima"
            why = (
                f"El pick {selection} {line:.1f} falló porque el total real "
                f"({float(actual_total):.1f}) quedó {side_word} de la línea "
                f"(el modelo {bias} la anotación en {abs(error):.1f} pts)."
            )
            lessons.append({
                "game_id": row.get("game_id"), "date": row.get("game_date"),
                "matchup": matchup, "score": score, "market": "total",
                "pick": f"{selection} {line:.1f}",
                "probability": max(over_prob, under_prob),
                "predicted": round(float(exp_total), 1),
                "actual": round(float(actual_total), 1),
                "error": round(error, 1),
                "why": why, "context": context,
            })

        if (
            row.get("res_spread") == 0
            and actual_margin is not None and exp_margin is not None
            and row.get("spread_line") is not None
        ):
            error = float(exp_margin) - float(actual_margin)
            margin_errors.append(error)
            home_prob = float(row.get("prob_home_spread") or 0)
            away_prob = float(row.get("prob_away_spread") or 0)
            side = "home" if home_prob >= away_prob else "away"
            team = home if side == "home" else away
            line = float(row.get("spread_line"))
            line_for_side = line if side == "home" else -line
            why = (
                f"El pick {team} {line_for_side:+.1f} no cubrió: el margen real "
                f"fue {float(actual_margin):+.1f} para {home} "
                f"(proyección {float(exp_margin):+.1f}, error {error:+.1f})."
            )
            lessons.append({
                "game_id": row.get("game_id"), "date": row.get("game_date"),
                "matchup": matchup, "score": score, "market": "spread",
                "pick": f"{team} {line_for_side:+.1f}",
                "probability": max(home_prob, away_prob),
                "predicted": round(float(exp_margin), 1),
                "actual": round(float(actual_margin), 1),
                "error": round(error, 1),
                "why": why, "context": context,
            })

        if row.get("res_ml") == 0 and actual_margin is not None:
            home_prob = float(row.get("prob_home_ml") or 0)
            away_prob = float(row.get("prob_away_ml") or 0)
            side = "home" if home_prob >= away_prob else "away"
            team = home if side == "home" else away
            winner = home if float(actual_margin) > 0 else away
            probability = max(home_prob, away_prob)
            if probability >= 0.65:
                upset_misses += 1
            impact = max(float(hf.get("inj_total") or 0), float(af.get("inj_total") or 0))
            if impact >= 8:
                injury_misses += 1
            if int(hf.get("b2b") or 0) or int(af.get("b2b") or 0):
                b2b_misses += 1
            why = (
                f"El pick {team} ML falló: ganó {winner} por "
                f"{abs(float(actual_margin)):.0f} pts ({score or 'sin marcador'})."
            )
            lessons.append({
                "game_id": row.get("game_id"), "date": row.get("game_date"),
                "matchup": matchup, "score": score, "market": "ml",
                "pick": f"{team} ML",
                "probability": probability,
                "predicted": round(float(exp_margin), 1),
                "actual": round(float(actual_margin), 1),
                "error": round(float(exp_margin) - float(actual_margin), 1),
                "why": why, "context": context,
            })

    lessons.sort(key=lambda item: (item.get("date") or "", item.get("market") or ""), reverse=True)
    patterns: List[Dict[str, Any]] = []
    if total_errors:
        avg = sum(total_errors) / len(total_errors)
        if abs(avg) >= 2:
            patterns.append({
                "title": "Sesgo de total",
                "detail": (
                    f"En {len(total_errors)} fallos el modelo "
                    f"{'se quedó corto' if avg < 0 else 'se pasó'} "
                    f"por {abs(avg):.1f} pts en promedio."
                ),
            })
    if margin_errors:
        avg = sum(margin_errors) / len(margin_errors)
        if abs(avg) >= 2:
            patterns.append({
                "title": "Sesgo de margen",
                "detail": (
                    f"El margen proyectado se desvió {abs(avg):.1f} pts en promedio "
                    f"en {len(margin_errors)} fallos de spread."
                ),
            })
    if upset_misses:
        patterns.append({
            "title": "Favoritos demasiado confiados",
            "detail": (
                f"{upset_misses} fallos con el favorito del modelo al 65% o más: "
                "revisar el ajuste por bajas y descanso antes de subir la confianza."
            ),
        })
    if injury_misses:
        patterns.append({
            "title": "Bajas subestimadas",
            "detail": (
                f"{injury_misses} fallos ocurrieron con 8+ pts de impacto por bajas; "
                "el peso de las ausencias pudo quedarse corto."
            ),
        })
    if b2b_misses:
        patterns.append({
            "title": "Back-to-back",
            "detail": (
                f"{b2b_misses} fallos en partidos con back-to-back; conviene revisar "
                "la penalización por descanso."
            ),
        })
    return {
        "checked": checked,
        "lessons": lessons[:limit],
        "patterns": patterns,
        "total_bias": round(sum(total_errors) / len(total_errors), 2) if total_errors else None,
        "margin_bias": round(sum(margin_errors) / len(margin_errors), 2) if margin_errors else None,
    }


def calibration_metrics(db) -> Dict[str, Any]:
    """
    Métricas de calibración walk-forward (sin filtrar datos futuros) sobre las
    predicciones ya liquidadas: Log Loss, Brier Score y ECE (Expected
    Calibration Error) del Moneyline local.
    """
    rows = db.query(
        "SELECT prob_home_ml, res_ml FROM predictions "
        "WHERE settled=1 AND prob_home_ml IS NOT NULL AND res_ml IS NOT NULL "
        "ORDER BY settled_at ASC"
    ) if hasattr(db, "query") else []

    pairs: List[Tuple[float, int]] = []
    for r in rows:
        p = r.get("prob_home_ml")
        y = r.get("res_ml")
        if p is None or y is None:
            continue
        try:
            p = float(p); y = int(y)
        except (TypeError, ValueError):
            continue
        if 0.0 <= p <= 1.0 and y in (0, 1):
            pairs.append((p, y))

    n = len(pairs)
    if n == 0:
        return {"n": 0, "log_loss": None, "brier": None, "ece": None, "bins": []}

    log_loss = 0.0
    brier = 0.0
    for p, y in pairs:
        pc = min(max(p, 1e-9), 1 - 1e-9)
        log_loss += -(y * math.log(pc) + (1 - y) * math.log(1 - pc))
        brier += (p - y) ** 2
    log_loss /= n
    brier /= n

    # ECE con 10 bins de igual ancho.
    bins = 10
    bucket: List[List[float]] = [[] for _ in range(bins)]
    for p, y in pairs:
        idx = min(bins - 1, int(p * bins))
        bucket[idx].append((p, y))
    ece = 0.0
    bin_out = []
    for i, b in enumerate(bucket):
        if not b:
            continue
        conf = sum(p for p, _ in b) / len(b)
        acc = sum(y for _, y in b) / len(b)
        ece += (len(b) / n) * abs(conf - acc)
        bin_out.append({
            "bin": f"{i/bins:.1f}-{(i+1)/bins:.1f}",
            "n": len(b), "conf": round(conf, 3), "acc": round(acc, 3),
        })

    return {
        "n": n,
        "log_loss": round(log_loss, 4),
        "brier": round(brier, 4),
        "ece": round(ece, 4),
        "bins": bin_out,
        "method": "platt+isotonic" if n >= 40 else "platt",
        "small_sample": n < 40,
        "closing_count": _count_col(db, "closing_spread"),
        "clv_count": _count_col(db, "clv_spread"),
    }


def _count_col(db, col: str) -> int:
    try:
        r = db.query_one(
            "SELECT COUNT(*) c FROM predictions WHERE %s IS NOT NULL" % col
        ) if hasattr(db, "query_one") else None
        return int((r or {}).get("c") or 0)
    except Exception:
        return 0


def _fit_platt(pairs: Sequence[Tuple[float, int]]) -> Tuple[float, float]:
    """Ajusta Platt (a,b) por gradiente sobre SOLO los pares dados (train)."""
    a, b = 1.0, 0.0
    if not pairs:
        return a, b
    lr = 0.1
    for _ in range(200):
        ga = gb = 0.0
        for p, y in pairs:
            lp = _logit(float(p))
            pr = 1.0 / (1.0 + math.exp(-(a * lp + b)))
            err = pr - float(y)
            ga += err * lp
            gb += err
        a -= lr * ga / len(pairs)
        b -= lr * gb / len(pairs)
    return a, b


def _apply_platt(p: float, a: float, b: float) -> float:
    z = float(a) * _logit(float(p)) + float(b)
    return min(max(1.0 / (1.0 + math.exp(-z)), 1e-9), 1.0 - 1e-9)


def _canonical_home_outcome(row: Dict[str, Any]) -> Optional[int]:
    """1 si gano el local, 0 si perdio, None si no evaluable.

    OJO: res_ml guardado es el resultado del lado ELEGIDO por el modelo
    (1 = acierto del lado), no del local. Para emparejar con
    prob_home_ml hay que usar el signo de actual_margin; solo si falta
    se deriva de res_ml invirtiendo cuando prob_home_ml < 0.5.
    """
    am = row.get("actual_margin")
    if am is not None:
        try:
            am_f = float(am)
        except (TypeError, ValueError):
            am_f = None
        if am_f is not None:
            return 1 if am_f > 0 else 0
    res = row.get("res_ml")
    p = row.get("prob_home_ml")
    if res is None or p is None:
        return None
    try:
        chosen_won = int(res) == 1
        p_f = float(p)
    except (TypeError, ValueError):
        return None
    if p_f >= 0.5:
        return 1 if chosen_won else 0
    return 0 if chosen_won else 1


def _ece_pairs(pairs: Sequence[Tuple[float, int]]) -> Optional[float]:
    """ECE en deciles ponderado por n (misma definicion que diagnosticos)."""
    if not pairs:
        return None
    bins: Dict[int, List[Tuple[float, int]]] = {}
    for p, y in pairs:
        bins.setdefault(min(9, max(0, int(float(p) * 10))), []).append((float(p), int(y)))
    total = len(pairs)
    return round(sum(len(v) * abs(
        sum(x[0] for x in v) / len(v) - sum(x[1] for x in v) / len(v)
    ) for v in bins.values()) / total, 4)


def _logloss_brier(pairs: Sequence[Tuple[float, int]]) -> Dict[str, Any]:
    if not pairs:
        return {"log_loss": None, "brier": None, "ece": None, "n": 0}
    ll = br = 0.0
    for p, y in pairs:
        pc = min(max(float(p), 1e-9), 1.0 - 1e-9)
        ll += -(y * math.log(pc) + (1 - y) * math.log(1.0 - pc))
        br += (pc - float(y)) ** 2
    m = len(pairs)
    return {"log_loss": round(ll / m, 4), "brier": round(br / m, 4),
            "ece": _ece_pairs(pairs), "n": m}


def walk_forward_eval(db) -> Dict[str, Any]:
    """
    Evaluación walk-forward: split cronológico 70/30 (pasado→futuro). Ajusta la
    calibración Platt/Isotónica con el pasado y mide Log Loss/Brier/ECE en el
    futuro (sin usar datos posteriores al corte).
    """
    rows = db.query(
        "SELECT prob_home_ml, res_ml, actual_margin FROM predictions "
        "WHERE settled=1 AND prob_home_ml IS NOT NULL AND res_ml IS NOT NULL "
        "ORDER BY settled_at ASC, game_id ASC"
    ) if hasattr(db, "query") else []
    pairs: List[Tuple[float, int]] = []
    for r in rows:
        # Outcome CANONICO del local (actual_margin): res_ml solo es el
        # acierto del lado elegido e invertiría los underdogs al emparejar.
        y = _canonical_home_outcome(r)
        if r.get("prob_home_ml") is None or y is None:
            continue
        try:
            pairs.append((float(r["prob_home_ml"]), int(y)))
        except (TypeError, ValueError):
            continue
    n = len(pairs)
    if n < 20:
        return {"n": n, "eligible": False,
                "message": f"Se requieren ≥20 partidos liquidados (hay {n})."}

    cut = int(n * 0.7)
    train, test = pairs[:cut], pairs[cut:]
    # Calibración Platt solo sobre el pasado (train); test queda intacto.
    a, b = _fit_platt(train)

    def _metrics(pairs2):
        if not pairs2:
            return {"log_loss": None, "brier": None, "ece": None, "n": 0}
        calibrated = [(_apply_platt(p, a, b), y) for p, y in pairs2]
        m = _logloss_brier(calibrated)
        return {"log_loss": m["log_loss"], "brier": m["brier"], "ece": m["ece"], "n": m["n"]}

    return {
        "n": n, "eligible": True,
        "train_n": len(train), "test_n": len(test),
        "platt_a": round(a, 4), "platt_b": round(b, 4),
        "method": "platt" if n >= 40 else "platt-smoothed",
        "small_sample": n < 40,
        "test": _metrics(test),
    }


def _logit(p: float) -> float:
    p = min(max(p, 1e-9), 1 - 1e-9)
    return math.log(p / (1 - p))


def shadow_platt_report(db) -> Dict[str, Any]:
    """Platt walk-forward en shadow: pre vs post en el split de test.

    Solo lectura. Split cronologico 70/30 sobre liquidadas (orden
    settled_at); Platt se ajusta SOLO en train. Compara log-loss/Brier/
    ECE de la prob. ML local cruda vs calibrada en test y el ROI ML flat
    1u (cuotas de odds_json, lado segun prob. de cada variante; EV>0
    sin termino push, ML no tiene push). Outcome canonico del local
    desde actual_margin (ver _canonical_home_outcome).
    """
    if not hasattr(db, "query"):
        return {"available": False, "reason": "db sin query()"}
    try:
        rows = db.query(
            "SELECT game_id, prob_home_ml, res_ml, actual_margin, odds_json "
            "FROM predictions WHERE settled=1 AND prob_home_ml IS NOT NULL "
            "ORDER BY settled_at ASC, game_id ASC"
        )
    except Exception as exc:
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}
    items: List[Dict[str, Any]] = []
    for r in rows:
        y = _canonical_home_outcome(r)
        if y is None or r.get("prob_home_ml") is None:
            continue
        try:
            odds_map = json.loads(r.get("odds_json") or "{}")
        except Exception:
            odds_map = {}
        items.append({"game_id": r.get("game_id"), "p": float(r["prob_home_ml"]),
                      "y": int(y), "odds": odds_map if isinstance(odds_map, dict) else {}})
    n = len(items)
    if n < 20:
        return {"available": False, "n": n, "reason": "muestras insuficientes (<20)"}
    cut = int(n * 0.7)
    train = [(it["p"], it["y"]) for it in items[:cut]]
    test = items[cut:]
    a, b = _fit_platt(train)

    def _roi(variant_pairs):
        bets = wins = 0
        profit = 0.0
        ev_bets = 0
        ev_profit = 0.0
        for it, p in variant_pairs:
            side_home = p >= 0.5
            dec = ((it["odds"].get("ml:home") if side_home else it["odds"].get("ml:away")) or {}).get("odds")
            try:
                dec_f = float(dec) if dec is not None else None
            except (TypeError, ValueError):
                dec_f = None
            if dec_f is None or dec_f <= 1.0:
                continue
            won = (it["y"] == 1) if side_home else (it["y"] == 0)
            pr = (dec_f - 1.0) if won else -1.0
            bets += 1
            wins += 1 if won else 0
            profit += pr
            if p * (dec_f - 1.0) - (1.0 - p) > 0:
                ev_bets += 1
                ev_profit += pr
        return {"bets": bets, "wins": wins, "profit": round(profit, 4),
                "roi_pct": round(100.0 * profit / bets, 2) if bets else None,
                "ev_bets": ev_bets, "ev_profit": round(ev_profit, 4),
                "ev_roi_pct": round(100.0 * ev_profit / ev_bets, 2) if ev_bets else None}

    pre_pairs = [(it["p"], it["y"]) for it in test]
    post_pairs = [(_apply_platt(it["p"], a, b), it["y"]) for it in test]
    return {
        "available": True, "n": n, "train_n": len(train), "test_n": len(test),
        "platt_a": round(a, 4), "platt_b": round(b, 4),
        "pre": _logloss_brier(pre_pairs),
        "post": _logloss_brier(post_pairs),
        "roi_ml_pre": _roi(list(zip(test, [it["p"] for it in test]))),
        "roi_ml_post": _roi([(it, _apply_platt(it["p"], a, b)) for it in test]),
        "note": "Platt de ML local; spread/total sin capa Platt en este shadow",
    }


def promotion_gate(*, n_samples: int, baseline: Dict[str, Any], candidate: Dict[str, Any],
                   roi_baseline: Optional[float] = None, roi_candidate: Optional[float] = None,
                   clv_baseline: Optional[float] = None, clv_candidate: Optional[float] = None,
                   clv_n_candidate: int = 0, min_samples: int = 300,
                   min_clv_n: int = 10) -> Dict[str, Any]:
    """Puerta auditable de promocion (fail-closed). Ninguna version nueva
    se activa salvo que se cumplan TODOS los criterios:
      - n_samples >= min_samples (300)
      - log_loss_ml, brier_ml, mae_margin y mae_total del candidato
        estrictamente mejores que el baseline en validacion OOS
      - ROI y CLV medio del candidato no peores que el baseline, y con
        CLV real evaluable (n>=min_clv_n); sin CLV evaluable no promueve.
    Devuelve {eligible, reasons[], criteria{}} para registrar en shadow.
    """
    reasons: List[str] = []
    criteria: Dict[str, Any] = {"min_samples": int(min_samples), "min_clv_n": int(min_clv_n)}
    if int(n_samples or 0) < int(min_samples):
        reasons.append(f"muestras {int(n_samples or 0)} < {int(min_samples)}")
    for key in ("log_loss_ml", "brier_ml", "mae_margin", "mae_total"):
        bv, cv = baseline.get(key), candidate.get(key)
        criteria[key] = {"baseline": bv, "candidate": cv}
        if bv is None or cv is None:
            reasons.append(f"{key}: metrica ausente (baseline={bv}, candidate={cv})")
        elif not (float(cv) < float(bv)):
            reasons.append(f"{key} no mejora: {cv} !< {bv}")
    criteria["roi"] = {"baseline": roi_baseline, "candidate": roi_candidate}
    if roi_baseline is None or roi_candidate is None:
        reasons.append("ROI no evaluable en shadow (faltan cuotas guardadas)")
    elif float(roi_candidate) < float(roi_baseline):
        reasons.append(f"ROI degrada: {roi_candidate} < {roi_baseline}")
    criteria["clv"] = {"baseline": clv_baseline, "candidate": clv_candidate,
                        "n_candidate": int(clv_n_candidate or 0)}
    if clv_baseline is None or clv_candidate is None or int(clv_n_candidate or 0) < int(min_clv_n):
        reasons.append(
            f"CLV no evaluable suficiente (n_real={int(clv_n_candidate or 0)} < {int(min_clv_n)})")
    elif float(clv_candidate) < float(clv_baseline):
        reasons.append(f"CLV degrada: {clv_candidate} < {clv_baseline}")
    return {"eligible": not reasons, "reasons": reasons, "criteria": criteria}


def market_confidence_factors(db, n_min: int = 20) -> Dict[str, Any]:
    """
    Factor de confianza por mercado (0.90–1.0) derivado de métricas recientes
    liquidadas (acierto y Brier). Solo mercados con n >= n_min. Atenúa el
    +EV/peso de mercados mal calibrados sin sobreajustar.
    """
    try:
        rows = db.get_market_performance()  # una fila por partido (res_*, prob_*)
    except Exception:
        return {}
    # (market, res_key, prob_key)
    specs = [
        ("ml", "res_ml", "prob_home_ml"),
        ("spread", "res_spread", "prob_home_spread"),
        ("total", "res_total", "prob_over"),
        ("tt_home", "res_home_tt", "prob_home_tt_over"),
        ("tt_away", "res_away_tt", "prob_away_tt_over"),
    ]
    agg: Dict[str, Dict[str, float]] = {
        m: {"n": 0, "hits": 0, "misses": 0, "brier_sum": 0.0, "brier_n": 0}
        for m, _, _ in specs
    }
    for r in rows:
        for m, res_key, prob_key in specs:
            res = r.get(res_key)
            if res is None:
                continue
            try:
                y = int(res)
            except (TypeError, ValueError):
                continue
            if y not in (0, 1):
                continue
            a = agg[m]
            a["n"] += 1
            if y == 1:
                a["hits"] += 1
            else:
                a["misses"] += 1
            p = r.get(prob_key)
            if p is not None:
                try:
                    a["brier_sum"] += (float(p) - y) ** 2
                    a["brier_n"] += 1
                except (TypeError, ValueError):
                    pass
    out: Dict[str, Any] = {}
    for m, a in agg.items():
        if a["n"] < n_min:
            continue
        decided = a["hits"] + a["misses"]
        acc = (a["hits"] / decided) if decided else None
        brier = (a["brier_sum"] / a["brier_n"]) if a["brier_n"] else None
        penalty = 0.0
        if acc is not None and acc < 0.5:
            penalty += (0.5 - acc) * 0.4
        if brier is not None and brier > 0.25:
            penalty += (brier - 0.25) * 0.4
        factor = max(0.90, min(1.0, 1.0 - penalty))
        out[m] = {
            "n": a["n"], "acc": round(acc, 4) if acc is not None else None,
            "brier": round(brier, 4) if brier is not None else None,
            "factor": round(factor, 4),
        }
    return out


def backtest_report(db) -> Dict[str, Any]:
    """
    Backtesting auditable por versión de modelo sobre predicciones liquidadas
    (solo lectura). Reporta n, Log Loss, Brier, acierto ML y CLV medio por versión.
    """
    try:
        rows = db.query(
            "SELECT model_version, prob_home_ml, res_ml, brier_ml, log_loss, "
            "clv_spread, clv_total FROM predictions "
            "WHERE settled=1 AND res_ml IS NOT NULL ORDER BY model_version, settled_at"
        ) if hasattr(db, "query") else []
    except Exception:
        return {"versions": []}
    by_ver: Dict[int, Dict[str, Any]] = {}
    for r in rows:
        v = int(r.get("model_version") or 0)
        a = by_ver.setdefault(v, {"n": 0, "hits": 0, "ll_sum": 0.0, "ll_n": 0,
                                   "brier_sum": 0.0, "brier_n": 0, "clv_sum": 0.0, "clv_n": 0})
        a["n"] += 1
        y = r.get("res_ml")
        if y == 1:
            a["hits"] += 1
        p = r.get("prob_home_ml")
        if p is not None and y in (0, 1):
            pc = min(max(float(p), 1e-9), 1 - 1e-9)
            a["ll_sum"] += -(y * math.log(pc) + (1 - y) * math.log(1 - pc))
            a["ll_n"] += 1
        b = r.get("brier_ml")
        if b is not None:
            a["brier_sum"] += float(b); a["brier_n"] += 1
        for ck in ("clv_spread", "clv_total"):
            cv = r.get(ck)
            if cv is not None:
                a["clv_sum"] += float(cv); a["clv_n"] += 1
    versions = []
    for v in sorted(by_ver):
        a = by_ver[v]
        versions.append({
            "version": v,
            "n": a["n"],
            "acc_ml": round(a["hits"] / a["n"], 4) if a["n"] else None,
            "log_loss": round(a["ll_sum"] / a["ll_n"], 4) if a["ll_n"] else None,
            "brier": round(a["brier_sum"] / a["brier_n"], 4) if a["brier_n"] else None,
            "clv": round(a["clv_sum"] / a["clv_n"], 4) if a["clv_n"] else None,
        })
    return {"versions": versions}


def sample_progress(db, goal: int = 200) -> Dict[str, Any]:
    """Progreso de muestra: liquidados por día (para saber si la calibración
    será fiable). Solo lectura."""
    try:
        rows = db.query(
            "SELECT g.game_date d, COUNT(*) c FROM predictions p "
            "JOIN games g ON g.game_id=p.game_id WHERE p.settled=1 "
            "GROUP BY g.game_date ORDER BY g.game_date DESC"
        ) if hasattr(db, "query") else []
    except Exception:
        return {"total": 0, "goal": goal, "per_day": []}
    per_day = [{"date": r["d"], "n": int(r["c"])} for r in rows]
    total = sum(x["n"] for x in per_day)
    return {"total": total, "goal": goal, "per_day": per_day,
            "pct": round(min(1.0, total / goal) * 100, 1) if goal else 0}


def compute_clv_by_market(rows: Iterable[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Agrega CLV real por mercado (total, spread, ml) excluyendo fallbacks sin cierre real.

    Nota de trazabilidad: el CLV se calcula a partir de las cuotas de cierre
    (``closing_spread``, ``closing_total``, ``closing_ml_home/away``) y las cuotas
    de apertura del mercado, NUNCA a partir de los picks mostrados en UI.
    Los picks marcados como ``informational`` o con etiqueta ``EV atípico / Revisión``
    son solo una señal de visualización; no entran en el cálculo de CLV, ROI ni
    promedios de métricas principales. Para NHL y fútbol, que no tienen captura
    de cierre equivalente a NBA, el estado de cobertura se expone vía
    ``sport_health`` en ``scripts/export_static_state.py`` (campos ``available``,
    ``games``, ``predictions``, ``source``) en lugar de asumir ``0.0``.
    """
    buckets: Dict[str, Dict[str, Any]] = {
        m: {"pcts": [], "beats": []} for m in ("total", "spread", "ml")
    }
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        specs = (
            ("total", r.get("closing_total") is not None, "clv_total_pct", "clv_total", "clv_total_beat"),
            ("spread", r.get("closing_spread") is not None, "clv_spread_pct", "clv_spread", "clv_spread_beat"),
            ("ml", (r.get("closing_ml_home") is not None or r.get("closing_ml_away") is not None), "clv_ml_pct", "clv_ml", "clv_ml_beat"),
        )
        for mkt, has_real, pct_k, val_k, beat_k in specs:
            if not has_real:
                continue
            pct_v = r.get(pct_k)
            if pct_v is None and r.get(val_k) is not None:
                try:
                    pct_v = float(r.get(val_k)) * 100.0
                except (TypeError, ValueError):
                    pct_v = None
            if pct_v is None:
                continue
            try:
                buckets[mkt]["pcts"].append(float(pct_v))
            except (TypeError, ValueError):
                continue
            if r.get(beat_k) is not None:
                try:
                    buckets[mkt]["beats"].append(int(float(r.get(beat_k))))
                except (TypeError, ValueError):
                    pass
    out: Dict[str, Dict[str, Any]] = {}
    for mkt, data in buckets.items():
        pcts = data["pcts"]
        beats = data["beats"]
        n = len(pcts)
        out[mkt] = {
            "mean_pct": round(sum(pcts) / n, 2) if n else None,
            "beat_pct": round(100.0 * sum(beats) / len(beats), 1) if beats else None,
            "n": n,
        }
    return out


def performance_report(db) -> Dict[str, Any]:
    summary = db.get_performance_summary()
    weights = db.get_active_weights()
    history = db.get_weight_history(30)
    rows = db.get_market_performance()
    by_version: Dict[int, List[Dict[str, Any]]] = {}
    for r in rows:
        by_version.setdefault(int(r.get("model_version") or 0), []).append(r)

    def acc(vals: Iterable[Any]) -> Optional[float]:
        v = [int(x) for x in vals if x is not None and int(x) >= 0]
        return round(sum(v) / len(v), 4) if v else None

    # Decodificar ev_json de cada fila para calcular ROI por mercado
    _ev_cache: Dict[str, Dict[str, float]] = {}
    for r in rows:
        ev_raw = r.get("ev_json")
        if ev_raw:
            try:
                r["_ev"] = json.loads(ev_raw) if isinstance(ev_raw, str) else (ev_raw or {})
            except (json.JSONDecodeError, TypeError):
                r["_ev"] = {}
        else:
            r["_ev"] = {}

    detail = {
        "acc_ml": acc(r.get("res_ml") for r in rows),
        "acc_spread": acc(
            r.get("res_spread") for r in rows if r.get("spread_line") is not None
        ),
        "acc_total": acc(
            r.get("res_total") for r in rows if r.get("total_line") is not None
        ),
        "acc_tt": acc(
            [r.get("res_home_tt") for r in rows if r.get("home_tt_line") is not None]
            + [r.get("res_away_tt") for r in rows if r.get("away_tt_line") is not None]
        ),
        "n": len(rows),
    }

    # ROI por mercado: promedio de EV de picks con línea publicada
    for mkt_key, line_key, detail_key in (
        ("ml:home", None, "roi_ml"),
        ("ml:away", None, "roi_ml"),
        ("spread:home", "spread_line", "roi_spread"),
        ("spread:away", "spread_line", "roi_spread"),
        ("total:over", "total_line", "roi_total"),
        ("total:under", "total_line", "roi_total"),
        ("tt_home:over", "home_tt_line", "roi_tt"),
        ("tt_away:over", "away_tt_line", "roi_tt"),
    ):
        evs = []
        for r in rows:
            if line_key is not None and r.get(line_key) is None:
                continue
            ev = r.get("_ev", {}).get(mkt_key)
            if ev is not None:
                try:
                    evs.append(float(ev))
                except (TypeError, ValueError):
                    pass
        if evs:
            detail[detail_key] = round(sum(evs) / len(evs), 4)
    from analytics_service import two_picks_from_prediction, effective_prediction_lines
    recent = []
    for row in rows[:8]:
        home, away = str(row.get("home_abbr") or ""), str(row.get("away_abbr") or "")
        pred_for_picks = effective_prediction_lines(db, dict(row))
        pred_for_picks["ev"] = row.get("_ev") or {}
        if pred_for_picks.get("actual_home_score") is None:
            pred_for_picks["actual_home_score"] = row.get("home_score")
        if pred_for_picks.get("actual_away_score") is None:
            pred_for_picks["actual_away_score"] = row.get("away_score")
        _active_w = None
        try:
            _active_w = db.get_active_weights() or None
        except Exception:
            _active_w = None
        picks = two_picks_from_prediction(pred_for_picks, home, away, weights=_active_w)
        evaluated = [pick for pick in picks if pick.get("result") in ("hit", "miss", "push")]
        recent.append({
            "game_id": row.get("game_id"),
            "date": row.get("game_date"),
            "matchup": f"{away} @ {home}",
            "score": (
                f"{row['away_score']}–{row['home_score']}"
                if row.get("away_score") is not None and row.get("home_score") is not None
                else None
            ),
            "hits": sum(pick["result"] == "hit" for pick in evaluated),
            "evaluated": len(evaluated),
            "picks": picks,
        })
    sample_count = db.count_training_samples()
    active_version = int(weights.get("version") or 0)
    active_record = next(
        (item for item in history if int(item.get("version") or 0) == active_version),
        {},
    )
    min_games = int(MIN_GAMES_FOR_TRAINING)
    
    # Aggregate CLV metrics from settled predictions (solo cierres reales)
    clv_rows = []
    for r in rows:
        clv_data = []
        if r.get("closing_spread") is not None and (r.get("clv_spread") is not None or r.get("clv_spread_pct") is not None):
            clv_data.append({
                "clv": r.get("clv_spread"),
                "clv_pct": r.get("clv_spread_pct"),
                "beat_closing": r.get("clv_spread_beat"),
                "pick_ev": r.get("kelly_spread_ev"),
            })
        if r.get("closing_total") is not None and (r.get("clv_total") is not None or r.get("clv_total_pct") is not None):
            clv_data.append({
                "clv": r.get("clv_total"),
                "clv_pct": r.get("clv_total_pct"),
                "beat_closing": r.get("clv_total_beat"),
                "pick_ev": r.get("kelly_total_ev"),
            })
        if (r.get("closing_ml_home") is not None or r.get("closing_ml_away") is not None) and (r.get("clv_ml") is not None or r.get("clv_ml_pct") is not None):
            clv_data.append({
                "clv": r.get("clv_ml"),
                "clv_pct": r.get("clv_ml_pct"),
                "beat_closing": r.get("clv_ml_beat"),
                "pick_ev": r.get("kelly_ml_ev"),
            })
        clv_rows.extend(clv_data)

    clv_aggregate = aggregate_clv_metrics(clv_rows) if clv_rows else {}
    clv_by_market = compute_clv_by_market(rows)
    
    learning = {
        "version": active_version,
        "training_samples": sample_count,
        "minimum_samples": min_games,
        "ready": sample_count >= min_games,
        "last_calibrated_at": active_record.get("created_at"),
        "message": (
            "Al liquidar nuevos partidos, recalibra automáticamente con sus marcadores y guarda versiones reversibles."
            if sample_count >= min_games
            else f"Reuniendo resultados: {sample_count} de {min_games} partidos requeridos."
        ),
    }
    return {
        "summary": summary,
        "detail": detail,
        "weights": weights,
        "history": history,
        "rows": rows,
        "recent": recent,
        "learning": learning,
        "insights": learning_insights(db, rows),
        "calibration": calibration_metrics(db),
        "walk_forward": walk_forward_eval(db),
        "market_confidence": market_confidence_factors(db),
        "backtest": backtest_report(db),
        "sample_progress": sample_progress(db),
        "clv_aggregate": clv_aggregate,
        "clv_by_market": clv_by_market,
    }


def shadow_roi_report(db) -> Dict[str, Any]:
    """ROI/CLV en sombra por mercado desde predicciones liquidadas.

    Solo lectura. Definicion (sin inventar cuotas): apuesta flat 1u al
    lado de mayor prob. almacenada por mercado, con la cuota decimal de
    odds_json de esa prediccion; profit win=odds-1, loss=-1, push=0
    (res_* ya liquidados en la BD: 1 gana el lado elegido, 0 pierde,
    -1 push). Sin cuota o sin res se cuenta como omitido, nunca se
    rellena. El subconjunto EV>0 usa EV sin termino push (las probs
    guardadas no traen push por separado). CLV primario: recomputado
    contra cierres REALES de market_lines (*_closing con odds decimales
    >1 en ambos lados); sin cierre real no hay CLV (a diferencia del
    fallback -110 historico de settle_predictions).
    """
    if not hasattr(db, "query"):
        return {"available": False, "reason": "db sin query()"}
    try:
        rows = db.query(
            "SELECT * FROM predictions WHERE settled=1 ORDER BY game_id"
        )
    except Exception as exc:
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}
    specs = [
        ("ml", "prob_home_ml", "prob_away_ml", "res_ml", "ml:home", "ml:away", None),
        ("spread", "prob_home_spread", "prob_away_spread", "res_spread",
         "spread:home", "spread:away", "spread_line"),
        ("total", "prob_over", "prob_under", "res_total",
         "total:over", "total:under", "total_line"),
        ("tt_home", "prob_home_tt_over", "prob_home_tt_under", "res_home_tt",
         "tt_home:over", "tt_home:under", "home_tt_line"),
        ("tt_away", "prob_away_tt_over", "prob_away_tt_under", "res_away_tt",
         "tt_away:over", "tt_away:under", "away_tt_line"),
    ]
    # Cierres reales por partido (solo lectura de market_lines)
    closing_by_game: Dict[str, Dict[str, float]] = {}
    get_lines = getattr(db, "get_market_lines", None)
    if callable(get_lines):
        for r in rows:
            gid = str(r.get("game_id") or "")
            try:
                lines = get_lines(gid) or {}
            except Exception:
                lines = {}
            cmap: Dict[str, float] = {}
            for key, v in lines.items():
                sel = str(key).partition(":")[2]
                if sel.endswith("_closing") and v.get("odds") is not None:
                    try:
                        ov = float(v["odds"])
                    except (TypeError, ValueError):
                        continue
                    if 1.0 < ov <= 20.0:  # decimal real plausible; americano (+130) se descarta
                        cmap[sel] = ov
            if cmap:
                closing_by_game[gid] = cmap

    markets: Dict[str, Any] = {}
    for market, pk_home, pk_away, rk, ok_home, ok_away, line_key in specs:
        agg = {"bets": 0, "wins": 0, "losses": 0, "pushes": 0, "profit": 0.0,
               "skipped_no_odds": 0, "skipped_no_res": 0, "skipped_no_line": 0,
               "ev_bets": 0, "ev_profit": 0.0,
               "clv_n_real": 0, "clv_pct_sum": 0.0, "clv_beat": 0}
        for r in rows:
            if line_key is not None and r.get(line_key) is None:
                agg["skipped_no_line"] += 1
                continue
            res = r.get(rk)
            if res is None:
                agg["skipped_no_res"] += 1
                continue
            try:
                odds_map = json.loads(r.get("odds_json") or "{}")
            except Exception:
                odds_map = {}
            if not isinstance(odds_map, dict):
                odds_map = {}
            p_home = _safe_float(r.get(pk_home), 0.5)
            p_away = _safe_float(r.get(pk_away), 1.0 - p_home)
            side_home = p_home >= p_away
            prob = p_home if side_home else p_away
            odds_key = ok_home if side_home else ok_away
            dec = (odds_map.get(odds_key) or {}).get("odds")
            try:
                dec_f = float(dec) if dec is not None else None
            except (TypeError, ValueError):
                dec_f = None
            if dec_f is None or dec_f <= 1.0:
                agg["skipped_no_odds"] += 1
                continue
            res_i = int(res)
            profit = (dec_f - 1.0) if res_i == 1 else (-1.0 if res_i == 0 else 0.0)
            agg["bets"] += 1
            if res_i == 1:
                agg["wins"] += 1
            elif res_i == 0:
                agg["losses"] += 1
            else:
                agg["pushes"] += 1
            agg["profit"] += profit
            ev_approx = prob * (dec_f - 1.0) - (1.0 - prob)
            if ev_approx > 0:
                agg["ev_bets"] += 1
                agg["ev_profit"] += profit
            # CLV recomputado solo con cierre realdecimal de ambos lados
            cmap = closing_by_game.get(str(r.get("game_id") or ""), {})
            sel_name = ok_home.split(":")[1] if side_home else ok_away.split(":")[1]
            opp_name = ok_away.split(":")[1] if side_home else ok_home.split(":")[1]
            closing_odds = cmap.get(f"{sel_name}_closing")
            opp_odds = cmap.get(f"{opp_name}_closing")
            if closing_odds and opp_odds:
                if market == "ml":
                    lines_map = {"ml_home": cmap.get("home_closing"), "ml_away": cmap.get("away_closing")}
                elif market == "spread":
                    lines_map = {"spread_home": cmap.get("home_closing"), "spread_away": cmap.get("away_closing")}
                elif market == "total":
                    lines_map = {"total_over": cmap.get("over_closing"), "total_under": cmap.get("under_closing")}
                else:
                    lines_map = {odds_key: closing_odds}
                lines_map = {k: v for k, v in lines_map.items() if v is not None}
                clv = calculate_clv_from_market(
                    pick_key=odds_key, pick_odds=dec_f, pick_prob=prob,
                    closing_lines=lines_map, market=market,
                )
                if clv:
                    agg["clv_n_real"] += 1
                    agg["clv_pct_sum"] += float(clv.get("clv_pct") or 0.0)
                    if clv.get("beat_closing"):
                        agg["clv_beat"] += 1
        decided = agg["bets"] - agg["pushes"]
        agg["profit"] = round(agg["profit"], 4)
        agg["roi_pct"] = round(100.0 * agg["profit"] / decided, 2) if decided > 0 else None
        agg["ev_profit"] = round(agg["ev_profit"], 4)
        agg["ev_roi_pct"] = (
            round(100.0 * agg["ev_profit"] / agg["ev_bets"], 2) if agg["ev_bets"] > 0 else None
        )
        agg["avg_clv_pct"] = (
            round(agg["clv_pct_sum"] / agg["clv_n_real"], 3) if agg["clv_n_real"] else None
        )
        agg["clv_beat_pct"] = (
            round(100.0 * agg["clv_beat"] / agg["clv_n_real"], 1) if agg["clv_n_real"] else None
        )
        agg.pop("clv_pct_sum", None)
        markets[market] = agg
    return {
        "available": True,
        "n_predictions": len(rows),
        "markets": markets,
        "definitions": {
            "bet": "flat 1u lado de mayor prob. almacenada; cuota de odds_json",
            "roi": "profit/(bets-pushes); sin cuota/res/line se omite y se cuenta",
            "clv": "recomputado solo con cierres decimales reales de market_lines (*_closing)",
        },
    }


def shadow_calibration_diagnostics(db) -> Dict[str, Any]:
    """Diagnostico de calibracion (solo lectura) para explicar sobreconfianza.

    Bins de prob. ML local en deciles, ECE por mercado (lado canonico:
    local en ML/spread, over en total), residuos de margen/total frente
    a las sigmas activas, y metricas por version de modelo.
    """
    if not hasattr(db, "query"):
        return {"available": False, "reason": "db sin query()"}
    try:
        rows = db.query(
            "SELECT model_version, prob_home_ml, prob_home_spread, prob_over, "
            "res_ml, actual_margin, actual_total, spread_line, total_line, "
            "err_margin, err_total, log_loss, brier_ml FROM predictions "
            "WHERE settled=1 AND prob_home_ml IS NOT NULL AND actual_margin IS NOT NULL"
        )
    except Exception as exc:
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}

    def _ece(pairs):
        if not pairs:
            return None
        bins: Dict[int, List[Tuple[float, int]]] = {}
        for p, y in pairs:
            bins.setdefault(min(9, max(0, int(float(p) * 10))), []).append((float(p), int(y)))
        total = len(pairs)
        return round(sum(len(v) * abs(
            sum(x[0] for x in v) / len(v) - sum(x[1] for x in v) / len(v)
        ) for v in bins.values()) / total, 4)

    ml_pairs, spread_pairs, total_pairs = [], [], []
    bins: Dict[int, List[Tuple[float, int]]] = {}
    by_version: Dict[Any, Dict[str, Any]] = {}
    err_m: List[float] = []
    err_t: List[float] = []
    for r in rows:
        am = _safe_float(r.get("actual_margin"))
        y_ml = 1 if am > 0 else 0
        p_ml = _safe_float(r.get("prob_home_ml"), 0.5)
        ml_pairs.append((p_ml, y_ml))
        bins.setdefault(min(9, max(0, int(p_ml * 10))), []).append((p_ml, y_ml))
        if r.get("spread_line") is not None and r.get("prob_home_spread") is not None:
            d = am + float(r["spread_line"])
            if abs(d) > 1e-9:
                spread_pairs.append((float(r["prob_home_spread"]), 1 if d > 0 else 0))
        if r.get("total_line") is not None and r.get("prob_over") is not None and r.get("actual_total") is not None:
            d = float(r["actual_total"]) - float(r["total_line"])
            if abs(d) > 1e-9:
                total_pairs.append((float(r["prob_over"]), 1 if d > 0 else 0))
        if r.get("err_margin") is not None:
            err_m.append(float(r["err_margin"]))
        if r.get("err_total") is not None:
            err_t.append(float(r["err_total"]))
        v = r.get("model_version")
        a = by_version.setdefault(v, {"n": 0, "ll": 0.0, "ll_n": 0, "brier": 0.0,
                                      "hits": 0, "prob_sum": 0.0, "y_sum": 0})
        a["n"] += 1
        a["prob_sum"] += p_ml
        a["y_sum"] += y_ml
        if (p_ml >= 0.5) == (y_ml == 1):
            a["hits"] += 1
        if r.get("log_loss") is not None:
            a["ll"] += float(r["log_loss"]); a["ll_n"] += 1
        if r.get("brier_ml") is not None:
            a["brier"] += float(r["brier_ml"])
    bin_rows = []
    for i in range(10):
        vals = bins.get(i, [])
        bin_rows.append({
            "bin": f"{i/10:.1f}-{(i+1)/10:.1f}", "n": len(vals),
            "mean_pred": round(sum(x[0] for x in vals) / len(vals), 4) if vals else None,
            "actual_rate": round(sum(x[1] for x in vals) / len(vals), 4) if vals else None,
        })
    versions = {}
    for v, a in by_version.items():
        versions[str(v)] = {
            "n": a["n"], "mean_prob_home": round(a["prob_sum"] / a["n"], 4) if a["n"] else None,
            "actual_rate": round(a["y_sum"] / a["n"], 4) if a["n"] else None,
            "acc_ml": round(a["hits"] / a["n"], 4) if a["n"] else None,
            "log_loss": round(a["ll"] / a["ll_n"], 4) if a["ll_n"] else None,
            "brier": round(a["brier"] / a["n"], 4) if a["n"] else None,
        }
    weights: Dict[str, Any] = {}
    try:
        weights = dict(db.get_active_weights() or {})
    except Exception:
        weights = {}
    return {
        "available": True,
        "n": len(rows),
        "active_weights": {k: weights.get(k) for k in ("version", "margin_sd", "total_sd", "team_total_sd")},
        "residual_sd": {
            "margin": round(statistics.pstdev(err_m), 3) if len(err_m) >= 5 else None,
            "total": round(statistics.pstdev(err_t), 3) if len(err_t) >= 5 else None,
            "n_margin": len(err_m), "n_total": len(err_t),
        },
        "ece": {"ml": _ece(ml_pairs), "spread_home": _ece(spread_pairs), "total_over": _ece(total_pairs)},
        "bins_ml": bin_rows,
        "by_version": versions,
    }


if __name__ == "__main__":
    from database import get_db

    db = get_db()
    print("Resumen:", performance_report(db)["detail"])
    print("Calibracion:", calibrate(db))
