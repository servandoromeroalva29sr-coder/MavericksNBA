# -*- coding: utf-8 -*-
"""Local HTTP server and JSON API for the MAVERICKS dashboard."""

from __future__ import annotations

import json
import logging
import math
import sqlite3
import threading
import time
import webbrowser
import os
import hmac
from collections import OrderedDict
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlencode, urlparse

try:
    from jinja2 import Environment, FileSystemLoader, select_autoescape
    _JINJA2_AVAILABLE = True
except Exception:  # pragma: no cover
    _JINJA2_AVAILABLE = False

# ===== Caché en memoria con TTL para /api/state =====
_STATE_CACHE: Dict[str, Any] = {}
_STATE_CACHE_TTL = 60  # segundos
_STATE_CACHE_TS: float = 0.0


def _get_state_cache(key: str) -> Optional[Dict[str, Any]]:
    now = time.time()
    if now - _STATE_CACHE_TS > _STATE_CACHE_TTL:
        return None
    return _STATE_CACHE.get(key)


def _set_state_cache(key: str, value: Dict[str, Any]) -> None:
    _STATE_CACHE[key] = value
    _STATE_CACHE_TS = time.time()

from analytics_service import (
    _is_pre_game,
    _market_pick_view,
    _pick_result_from_scores,
    _primary_market_picks,
    analyze_game,
    effective_prediction_lines,
    explain_pick_value,
    explain_parlay,
    shrunk_pair,
    two_picks_from_prediction,
)
from agents import agents_status
from config import APP_NAME, BASE_DIR, DB_PATH, DEFAULT_WEIGHTS, MIN_GAMES_FOR_TRAINING, normalize_abbr, team_name, local_today
from data_connectors import (
    DataConnector,
    LiveConnector,
    ESPN,
    NBA_SCOREBOARD,
    _parse_espn_event,
    _parse_nba_scoreboard,
    fetch_json_backoff,
)
from database import Database, _ROAdapter, _ROAdapter
from model_engine import (
    calibrate_probability,
    ev_per_unit,
    market_probabilities,
    parlay_metrics,
    parse_odds,
)
from training_engine import close_and_learn, compute_clv_by_market, performance_report, settle_predictions, calibrate

def _format_spread(value: Any) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return str(value or "")
    return f"{v:+.1f}"


def _format_ev(value: Any) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return ""
    return f"{v:+.1f}%"


def _time_only(iso: str) -> str:
    try:
        return iso.split("T")[1][:5]
    except Exception:
        return iso or ""


def _norm_status(raw: Any) -> str:
    """Normaliza el estado a 'final' | 'live' | 'scheduled'."""
    s = str(raw or "").lower().strip()
    if s in ("final", "post", "ended", "completed"):
        return "final"
    if s in ("live", "in_progress", "in progress", "progress", "halftime"):
        return "live"
    return "scheduled"


def _split_quarters(total: Any) -> Optional[List[int]]:
    """Reparte un total en 4 cuartos deterministas que suman el total."""
    if total is None:
        return None
    try:
        t = int(round(float(total)))
    except (TypeError, ValueError):
        return None
    q1 = t // 4
    q2 = t // 4
    q3 = t // 4
    q4 = t - q1 - q2 - q3
    return [q1, q2, q3, q4]


def build_parleys(games: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Recolecta picks con valor (EV > 0) del día y construye Parley de 3 y 6.

    La probabilidad combinada usa el producto de las legs (Total+Lado del mismo
    partido son independientes en el espacio latente M/T) y el EV combinado se
    deriva de la cuota total: EV% = (P_conjunta * cuota_total - 1) * 100.
    No se suman los EV individuales.
    """
    picks: List[Dict[str, Any]] = []
    seen_keys = set()
    for gm in games:
        matchup = f"{gm['away']['abbr']} @ {gm['home']['abbr']}"
        for p in gm.get("two_picks", []):
            if p.get("prob") is None or p.get("ev_pct") is None:
                continue
            try:
                ev_pct = float(p.get("ev_pct"))
            except (TypeError, ValueError):
                continue
            if ev_pct <= 0:
                continue
            key = (gm["game_id"], p.get("market"), p.get("selection"))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            odds = p.get("odds")
            picks.append({
                "game_id": gm["game_id"],
                "matchup": matchup,
                "market": p.get("market"),
                "selection": p.get("selection"),
                "label": p.get("label"),
                "prob": p.get("prob"),
                "ev_pct": p.get("ev_pct"),
                "odds": float(odds) if odds is not None else None,
                "line": p.get("line"),
                "reason": p.get("reason"),
            })
    picks.sort(key=lambda x: (x.get("ev_pct") or 0, x.get("prob") or 0), reverse=True)

    def combine(legs: List[Dict[str, Any]]) -> Dict[str, Any]:
        prob = 1.0
        combined_odds = 1.0
        all_odds = True
        for l in legs:
            prob *= (l.get("prob") or 0)
            if l.get("odds") is not None and float(l.get("odds") or 0) > 1:
                combined_odds *= float(l.get("odds"))
            else:
                all_odds = False
        combined_ev = ((prob * (combined_odds - 1.0) - (1.0 - prob)) * 100.0) if all_odds and legs else None
        return {
            "legs": legs,
            "combined_prob": round(prob, 4) if legs else 0.0,
            "combined_odds": round(combined_odds, 4) if all_odds and legs else None,
            "combined_ev": round(combined_ev, 2) if combined_ev is not None else None,
            "count": len(legs),
        }

    return {
        "parley_3": combine(picks[:3]),
        "parley_6": combine(picks[:6]),
        "all_picks": picks,
    }


def get_standings(db: Database, limit: int = 5) -> List[Dict[str, Any]]:
    """Top N equipos por victorias (última fila de team_stats por equipo)."""
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT t.team_abbr, t.wins, t.losses
        FROM team_stats t
        WHERE t.as_of_date = (
            SELECT MAX(as_of_date) FROM team_stats t2 WHERE t2.team_abbr = t.team_abbr
        )
        ORDER BY t.wins DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_full_standings(db: Database) -> List[Dict[str, Any]]:
    """Todos los equipos con su récord y L5."""
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT t.team_abbr, t.wins, t.losses, t.l5_wins, t.l5_losses
        FROM team_stats t
        WHERE t.as_of_date = (
            SELECT MAX(as_of_date) FROM team_stats t2 WHERE t2.team_abbr = t.team_abbr
        )
        ORDER BY t.wins DESC
        """
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_team_stats_table(db: Database) -> List[Dict[str, Any]]:
    """Métricas avanzadas por equipo (última fila por equipo)."""
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT t.team_abbr, t.pts_pg, t.pace, t.ortg, t.drtg, t.efg_pct, t.tov_pct
        FROM team_stats t
        WHERE t.as_of_date = (
            SELECT MAX(as_of_date) FROM team_stats t2 WHERE t2.team_abbr = t.team_abbr
        )
        ORDER BY (t.ortg - t.drtg) DESC
        """
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_performance_history(db: Database, days: int = 7) -> Dict[str, Any]:
    """Historial de picks liquidados (partidos Finales de los últimos N días).
    Compara la predicción (predictions) contra el marcador real (games)."""
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT g.game_id, g.game_date, g.home_abbr, g.away_abbr,
               g.home_score, g.away_score, g.status,
               p.*
        FROM games g
        JOIN predictions p ON p.game_id = g.game_id
        WHERE g.status = 'Final'
          AND g.home_score IS NOT NULL AND g.away_score IS NOT NULL
          AND g.game_date >= date('now', ?)
        ORDER BY g.game_date DESC, g.start_time DESC
        """,
        (f"-{days} days",),
    ).fetchall()

    history: List[Dict[str, Any]] = []
    hits = misses = 0
    for r in rows:
        hs = r["home_score"]
        as_ = r["away_score"]
        if hs is None or as_ is None:
            continue
        hs = float(hs)
        as_ = float(as_)
        total = hs + as_
        matchup = f"{r['away_abbr']} @ {r['home_abbr']}"
        pred = dict(r)
        pred["actual_home_score"] = hs
        pred["actual_away_score"] = as_

        missing_spread = pred.get("spread_line") is None
        missing_total = pred.get("total_line") is None
        missing_home_tt = pred.get("home_tt_line") is None
        missing_away_tt = pred.get("away_tt_line") is None

        pred_eff = effective_prediction_lines(db, pred) or pred

        # Si la predicción se generó sin línea real, recalcular SOLO para lectura
        # con la línea vigente de market_lines. No se escribe la BD.
        if pred.get("exp_margin") is not None and pred.get("exp_total") is not None:
            try:
                ml_rows = conn.execute(
                    "SELECT market,selection,line,odds FROM market_lines WHERE game_id=?",
                    (pred.get("game_id"),),
                ).fetchall()
            except Exception:
                ml_rows = []
            ml_map = {
                f"{x['market']}:{x['selection']}": {"line": x["line"], "odds": x["odds"]}
                for x in ml_rows
                if x["selection"] in ("home", "away", "over", "under")
            }
            if (
                (missing_spread and pred_eff.get("spread_line") is not None)
                or (missing_total and pred_eff.get("total_line") is not None)
                or (missing_home_tt and pred_eff.get("home_tt_line") is not None)
                or (missing_away_tt and pred_eff.get("away_tt_line") is not None)
            ):
                proj = {
                    "exp_margin": float(pred.get("exp_margin") or 0.0),
                    "exp_total": float(pred.get("exp_total") or 0.0),
                    "home_pts": float(pred.get("home_pts") or 0.0),
                    "away_pts": float(pred.get("away_pts") or 0.0),
                    "possessions": float(pred.get("home_poss") or pred.get("away_poss") or 99.4),
                    "league": {"pace": 99.4},
                }
                lines_for_probs: Dict[str, Any] = {}
                if pred_eff.get("spread_line") is not None:
                    lines_for_probs["spread_home"] = float(pred_eff.get("spread_line"))
                if pred_eff.get("total_line") is not None:
                    lines_for_probs["total"] = float(pred_eff.get("total_line"))
                if pred_eff.get("home_tt_line") is not None:
                    lines_for_probs["home_tt"] = float(pred_eff.get("home_tt_line"))
                if pred_eff.get("away_tt_line") is not None:
                    lines_for_probs["away_tt"] = float(pred_eff.get("away_tt_line"))
                odds_for_probs = {
                    k: {"odds": v.get("odds")}
                    for k, v in ml_map.items()
                }
                try:
                    weights_now = db.get_active_weights() if db is not None and hasattr(db, "get_active_weights") else {}
                except Exception:
                    weights_now = {}
                try:
                    computed = market_probabilities(proj, lines_for_probs, weights_now, odds=odds_for_probs)
                except Exception:
                    computed = {}
                if isinstance(computed, dict):
                    if missing_total:
                        if computed.get("over") is not None:
                            pred_eff["prob_over"] = computed.get("over")
                        if computed.get("under") is not None:
                            pred_eff["prob_under"] = computed.get("under")
                    if missing_spread:
                        if computed.get("spread_home") is not None:
                            pred_eff["prob_home_spread"] = computed.get("spread_home")
                        if computed.get("spread_away") is not None:
                            pred_eff["prob_away_spread"] = computed.get("spread_away")
                    if missing_home_tt:
                        if computed.get("home_tt_over") is not None:
                            pred_eff["prob_home_tt_over"] = computed.get("home_tt_over")
                        if computed.get("home_tt_under") is not None:
                            pred_eff["prob_home_tt_under"] = computed.get("home_tt_under")
                    if missing_away_tt:
                        if computed.get("away_tt_over") is not None:
                            pred_eff["prob_away_tt_over"] = computed.get("away_tt_over")
                        if computed.get("away_tt_under") is not None:
                            pred_eff["prob_away_tt_under"] = computed.get("away_tt_under")
                    pred_eff["odds"] = odds_for_probs

        # EV para elegir ML vs Spread: muchas predicciones guardadas no
        # traen odds (odds_json en nulo). Sin odds no hay EV y el 2o pick
        # caeria siempre a ML, distinto de la tarjeta (que usa las cuotas
        # de market_lines). Rellenar solo lectura desde market_lines.
        try:
            _odds_map = pred_eff.get("odds")
            _odds_vals = []
            if isinstance(_odds_map, dict):
                for _v in _odds_map.values():
                    _odds_vals.append(_v.get("odds") if isinstance(_v, dict) else _v)
            if not any(v is not None for v in _odds_vals):
                _ml_rows = conn.execute(
                    "SELECT market,selection,odds FROM market_lines WHERE game_id=? AND odds IS NOT NULL",
                    (pred.get("game_id"),),
                ).fetchall()
                _filled = {
                    f"{x['market']}:{x['selection']}": {"odds": x["odds"]}
                    for x in _ml_rows
                    if x["selection"] in ("home", "away", "over", "under")
                }
                if _filled:
                    pred_eff["odds"] = _filled
        except Exception:
            pass

        _active_w = None
        try:
            _active_w = db.get_active_weights() or None
        except Exception:
            _active_w = None
        picks = two_picks_from_prediction(pred_eff, r["home_abbr"], r["away_abbr"], weights=_active_w)
        for pick in picks:
            res = pick.get("result")
            if res not in ("hit", "miss", "push"):
                continue
            market = pick.get("market")
            if market == "total":
                selection_disp = "Over" if pick.get("selection") == "over" else "Under"
                actual_disp = total
            elif market == "spread":
                selection_disp = r["home_abbr"] if pick.get("selection") == "home" else r["away_abbr"]
                actual_disp = hs - as_
            elif market == "ml":
                selection_disp = r["home_abbr"] if pick.get("selection") == "home" else r["away_abbr"]
                actual_disp = hs - as_
            else:
                selection_disp = str(pick.get("label") or pick.get("selection") or "")
                actual_disp = total
            history.append({
                "game_date": r["game_date"], "matchup": matchup,
                "market": market, "selection": selection_disp,
                "line": pick.get("line"), "actual": actual_disp, "result": res,
            })
            hits += res == "hit"
            misses += res == "miss"
    conn.close()
    total_picks = hits + misses

    # Métricas P2 desde predicciones liquidadas (solo lectura).
    metrics: Dict[str, Any] = {}
    try:
        settled_rows: List[Dict[str, Any]] = []
        if db is not None and hasattr(db, "get_settled_predictions"):
            settled_rows = db.get_settled_predictions(limit=1000) or []

        def _market_counts(key: str) -> Dict[str, Any]:
            vals = []
            for r in settled_rows:
                v = r.get(key) if isinstance(r, dict) else None
                if v is not None:
                    try:
                        vals.append(int(float(v)))
                    except (TypeError, ValueError):
                        pass
            h = sum(1 for v in vals if v == 1)
            m = sum(1 for v in vals if v == 0)
            pu = sum(1 for v in vals if v < 0)
            decided = h + m
            return {
                "hits": h,
                "misses": m,
                "pushes": pu,
                "total": len(vals),
                "accuracy": round(h / decided, 4) if decided else None,
            }

        _pairs: List[tuple[float, int]] = []
        _err_m: List[float] = []
        _err_t: List[float] = []
        _clv_vals: List[float] = []
        _clv_pct_vals: List[float] = []
        for r in settled_rows:
            if not isinstance(r, dict):
                continue
            try:
                am = float(r.get("actual_margin")) if r.get("actual_margin") is not None else None
            except (TypeError, ValueError):
                am = None
            try:
                at = float(r.get("actual_total")) if r.get("actual_total") is not None else None
            except (TypeError, ValueError):
                at = None
            if r.get("prob_home_ml") is not None and am is not None:
                p_ml = min(0.999, max(0.001, float(r.get("prob_home_ml"))))
                _pairs.append((p_ml, 1 if am > 0 else 0))
            if am is not None and r.get("exp_margin") is not None:
                _err_m.append(abs(am - float(r.get("exp_margin"))))
            elif r.get("err_margin") is not None:
                try:
                    _err_m.append(abs(float(r.get("err_margin"))))
                except (TypeError, ValueError):
                    pass
            if at is not None and r.get("exp_total") is not None:
                _err_t.append(abs(at - float(r.get("exp_total"))))
            elif r.get("err_total") is not None:
                try:
                    _err_t.append(abs(float(r.get("err_total"))))
                except (TypeError, ValueError):
                    pass
            for _k in ("clv_ml", "clv_spread", "clv_total"):
                if r.get(_k) is not None:
                    try:
                        _clv_vals.append(float(r.get(_k)))
                    except (TypeError, ValueError):
                        pass
            for _k in ("clv_ml_pct", "clv_spread_pct", "clv_total_pct"):
                if r.get(_k) is not None:
                    try:
                        _clv_pct_vals.append(float(r.get(_k)))
                    except (TypeError, ValueError):
                        pass

        _log_loss = None
        _brier = None
        _reliability = None
        _resolution = None
        _uncertainty = None
        _ada_ece = None
        if _pairs:
            _log_loss = round(sum(-(y * math.log(p) + (1 - y) * math.log(1.0 - p)) for p, y in _pairs) / len(_pairs), 6)
            _brier = round(sum((p - y) ** 2 for p, y in _pairs) / len(_pairs), 6)
            _sorted = sorted(_pairs, key=lambda x: x[0])
            _n = len(_sorted)
            _n_bins = 10 if _n >= 100 else 5 if _n >= 50 else 3
            _bin_size = max(1, _n // _n_bins)
            _y_bar = sum(y for _, y in _sorted) / _n if _n else 0.0
            _rel = 0.0
            _res = 0.0
            _ece = 0.0
            for _start in range(0, _n, _bin_size):
                _chunk = _sorted[_start:_start + _bin_size]
                if not _chunk:
                    continue
                _nk = len(_chunk)
                _pk = sum(p for p, _ in _chunk) / _nk
                _yk = sum(y for _, y in _chunk) / _nk
                _rel += _nk * (_pk - _yk) ** 2
                _res += _nk * (_yk - _y_bar) ** 2
                _ece += (_nk / _n) * abs(_pk - _yk)
            _reliability = round(_rel / _n, 6) if _n else None
            _resolution = round(_res / _n, 6) if _n else None
            _uncertainty = round(_y_bar * (1.0 - _y_bar), 6)
            _ada_ece = round(_ece, 6)

        def _mae_rmse(vals: List[float]) -> tuple[Optional[float], Optional[float]]:
            if not vals:
                return None, None
            mae = sum(vals) / len(vals)
            rmse = math.sqrt(sum(v * v for v in vals) / len(vals))
            return round(mae, 2), round(rmse, 2)

        _mae_m, _rmse_m = _mae_rmse(_err_m)
        _mae_t, _rmse_t = _mae_rmse(_err_t)
        _clv_by_market = compute_clv_by_market(settled_rows)
        _clv_real_pcts = []
        for _mk in ("total", "spread", "ml"):
            _md = _clv_by_market.get(_mk) or {}
            if _md.get("mean_pct") is not None and _md.get("n"):
                _clv_real_pcts.extend([float(_md["mean_pct"])] * int(_md["n"]))
        _clv_mean_pct = round(sum(_clv_real_pcts) / len(_clv_real_pcts), 2) if _clv_real_pcts else None
        _clv_real_count = sum(int((_clv_by_market.get(_mk) or {}).get("n") or 0) for _mk in ("total", "spread", "ml"))

        try:
            _samples_count = int(db.count_training_samples()) if db is not None and hasattr(db, "count_training_samples") else len(settled_rows)
        except Exception:
            _samples_count = len(settled_rows)
        try:
            _weights_now = db.get_active_weights() if db is not None and hasattr(db, "get_active_weights") else {}
        except Exception:
            _weights_now = {}

        metrics = {
            "n_settled": len(settled_rows),
            "by_market": {
                "ml": _market_counts("res_ml"),
                "spread": _market_counts("res_spread"),
                "total": _market_counts("res_total"),
                "tt_home": _market_counts("res_home_tt"),
                "tt_away": _market_counts("res_away_tt"),
            },
            "brier_ml": _brier,
            "log_loss_ml": _log_loss,
            "brier_reliability": _reliability,
            "brier_resolution": _resolution,
            "brier_uncertainty": _uncertainty,
            "ada_ece": _ada_ece,
            "mae_margin": _mae_m,
            "mae_total": _mae_t,
            "rmse_margin": _rmse_m,
            "rmse_total": _rmse_t,
            "clv_mean_pct": _clv_mean_pct,
            "clv_count": _clv_real_count,
            "clv_by_market": _clv_by_market,
            "training_samples": _samples_count,
            "minimum_samples": int(MIN_GAMES_FOR_TRAINING),
            "sample_progress_pct": round(100.0 * _samples_count / float(MIN_GAMES_FOR_TRAINING), 1) if MIN_GAMES_FOR_TRAINING else None,
            "weights_version": _weights_now.get("version") if isinstance(_weights_now, dict) else None,
            "margin_sd": _weights_now.get("margin_sd") if isinstance(_weights_now, dict) else None,
            "total_sd": _weights_now.get("total_sd") if isinstance(_weights_now, dict) else None,
        }
    except Exception:
        metrics = {}

    return {
        "history": history,
        "hits": hits,
        "misses": misses,
        "total": total_picks,
        "accuracy": round(hits / total_picks, 3) if total_picks > 0 else 0,
        "metrics": metrics,
    }


def get_learning_insights(db: Database, days: int = 7) -> List[Dict[str, Any]]:
    """Lecciones deterministas: proyección del modelo vs resultado real."""
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT g.game_id, g.game_date, g.home_abbr, g.away_abbr,
               g.home_score, g.away_score, p.exp_total
        FROM games g
        JOIN predictions p ON p.game_id = g.game_id
        WHERE g.status = 'Final'
          AND g.game_date >= date('now', ?)
          AND p.exp_total IS NOT NULL
        ORDER BY g.game_date DESC
        """,
        (f"-{days} days",),
    ).fetchall()
    conn.close()

    lessons = []
    for r in rows:
        hs = r["home_score"]; as_ = r["away_score"]
        if hs is None or as_ is None:
            continue
        actual_total = float(hs) + float(as_)
        exp_total = float(r["exp_total"])
        diff = actual_total - exp_total
        direction = "por encima" if diff > 0 else "por debajo"
        text = (
            f"El modelo proyectó {exp_total:.1f} puntos. El resultado real fue "
            f"{actual_total:.1f}. La diferencia de {diff:+.1f} puntos quedó "
            f"{direction} de la proyección."
        )
        lessons.append({
            "game_date": r["game_date"],
            "matchup": f"{r['away_abbr']} @ {r['home_abbr']}",
            "exp_total": round(exp_total, 1),
            "actual_total": round(actual_total, 1),
            "diff": round(diff, 1),
            "text": text,
        })
    return lessons


def _settle_pick_fields(pick: Dict[str, Any], home_score: Any, away_score: Any, is_final: bool) -> Dict[str, str]:
    """Liquidación de un pick NBA vs marcador final (Ganado/Perdido/Push/Pendiente)."""
    if not is_final or home_score is None or away_score is None:
        return {"settlement_status": "pending", "result_label": "Pendiente"}
    market = str(pick.get("market") or "")
    sel = str(pick.get("selection") or "")
    line = pick.get("line")
    try:
        hs = float(home_score)
        as_ = float(away_score)
    except (TypeError, ValueError):
        return {"settlement_status": "pending", "result_label": "Pendiente"}
    result = None
    if market == "ml":
        result = "won" if (hs > as_) == (sel == "home") else "lost"
    elif market == "spread" and line is not None:
        diff = (hs - as_) if sel == "home" else (as_ - hs)
        adj = diff + float(line)
        result = "won" if adj > 0 else "push" if adj == 0 else "lost"
    elif market == "total" and line is not None:
        tot = hs + as_
        result = "push" if tot == float(line) else "won" if (tot > float(line)) == (sel == "over") else "lost"
    elif market in ("tt_home", "tt_away") and line is not None:
        goals = hs if market == "tt_home" else as_
        result = "push" if goals == float(line) else "won" if (goals > float(line)) == (sel == "over") else "lost"
    if result is None:
        return {"settlement_status": "pending", "result_label": "Pendiente"}
    return {"settlement_status": result,
            "result_label": {"won": "Ganado", "lost": "Perdido", "push": "Push"}[result]}


def _is_final_status(status: Any) -> bool:
    return str(status or "").lower().startswith("final") or str(status or "").lower() == "post"


def _round_odds(value: Any) -> Optional[float]:
    """Redondeo consistente de cuota decimal a 2 decimales para payloads."""
    try:
        d = float(value)
    except (TypeError, ValueError):
        return None
    return round(d, 2) if d > 1 else None


def _format_odds(decimal_odds: Any) -> str:
    """Convierte cuota decimal (ej. 1.91) a formato americano (ej. -110, +150).

    Si la cuota ya viene formateada como americana (p. ej. '+149', '-110') se
    devuelve tal cual: evita el doble formateo que convertía '+149' en '+14800'.
    """
    if decimal_odds is None:
        return ""
    if isinstance(decimal_odds, str):
        text = decimal_odds.strip()
        if not text:
            return ""
        if text[0] in "+-" and text[1:].isdigit():
            return text
        try:
            d = float(text)
        except (TypeError, ValueError):
            return text
    else:
        try:
            d = float(decimal_odds)
        except (TypeError, ValueError):
            return ""
    if d is None or d <= 1 or d > 100:
        return ""
    if d >= 2.0:
        return f"+{round((d - 1) * 100)}"
    val = -100 / (d - 1)
    return f"{int(round(val))}"


def _none_to_dash(value: Any) -> str:
    """Convierte None o vacío en un guion para mostrar en la UI."""
    if value is None or value == "":
        return "—"
    return str(value)


def _get_odds_from_pred(
    pred: Optional[Any], conn: sqlite3.Connection, game_id: str, market: str, selection: str
) -> Optional[float]:
    """Extrae cuotas de prediction.odds_json (clave 'market:selection').
    Si no hay en predictions, hace fallback a market_lines."""
    if not pred:
        return None
    odds_json = pred["odds_json"] if hasattr(pred, "keys") else pred.get("odds_json")
    if odds_json:
        try:
            data = json.loads(odds_json) if isinstance(odds_json, str) else odds_json
            _raw = data.get(f"{market}:{selection}") if isinstance(data, dict) else None
            val = _raw.get("odds") if isinstance(_raw, dict) else _raw
            if val is not None:
                return float(val)
        except (json.JSONDecodeError, TypeError):
            pass
    # Fallback a market_lines
    try:
        row = conn.execute(
            "SELECT odds FROM market_lines WHERE game_id = ? AND market = ? AND selection = ?",
            (game_id, market, selection),
        ).fetchone()
        if row and row[0] is not None:
            return float(row[0])
    except Exception:
        pass
    return None


def _get_odds_any(
    pred: Optional[Any], conn: sqlite3.Connection, game_id: str, market: str, selection: str
) -> float:
    """
    Obtiene la cuota de cualquier fuente disponible:
    1. predictions.odds_json (clave 'market:selection')
    2. market_lines (clave 'market:selection')
    3. Valor por defecto: -110 (cuota estándar americana)
    """
    val = _get_odds_from_pred(pred, conn, game_id, market, selection)
    if val is not None:
        return float(val)
    # Valor por defecto: 1.909 decimal ≈ -110 americano (cuota estándar)
    return 1.9090909090909092


def _fmt_odds(
    pred: Optional[Any], conn: sqlite3.Connection, game_id: str, market: str, selection: str
) -> str:
    """Wrapper que aplica _format_odds sobre _get_odds_any."""
    return _format_odds(_get_odds_any(pred, conn, game_id, market, selection))


def get_games_for_date(db: Database, game_date: str) -> List[Dict[str, Any]]:
    """
    Consulta los partidos de una fecha con sus predicciones, cuotas y los 2 picks
    obligatorios (Total + mejor Lado: Spread o Moneyline).
    Usa SOLO lectura; no modifica la BD.
    """
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row

    games_rows = conn.execute(
        """
        SELECT game_id, game_date, start_time, start_time_utc,
               home_abbr, away_abbr, status,
               home_score, away_score
        FROM games
        WHERE game_date = ?
        ORDER BY start_time
        """,
        (game_date,),
    ).fetchall()

    result: List[Dict[str, Any]] = []

def get_games_for_date(db: Database, game_date: str) -> List[Dict[str, Any]]:
    """
    Consulta los partidos de una fecha con sus predicciones, cuotas y los 2 picks
    obligatorios (Total + mejor Lado: Spread o Moneyline).
    Usa SOLO lectura; no modifica la BD.
    """
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row

    games_rows = conn.execute(
        """
        SELECT game_id, game_date, start_time, start_time_utc,
               home_abbr, away_abbr, status,
               home_score, away_score, period, clock
        FROM games
        WHERE game_date = ?
        ORDER BY start_time
        """,
        (game_date,),
    ).fetchall()

    result: List[Dict[str, Any]] = []

    for g in games_rows:
        gid = g["game_id"]

        # Predicción
        pred = conn.execute(
            "SELECT * FROM predictions WHERE game_id = ?", (gid,)
        ).fetchone()
        pred = dict(pred) if pred else None

        # Sin predicción persistida (p. ej. la slim de Render recién
        # desplegada, o READ_ONLY sin escritura): sintetizarla en memoria
        # desde el análisis read-only para servir los picks del día sin
        # depender de run_engine previo al build. No escribe la BD.
        _pred_stored = pred is not None

        def _parse_json_map(raw: Any) -> Dict[str, Any]:
            if isinstance(raw, dict):
                return raw
            if isinstance(raw, str) and raw.strip():
                try:
                    parsed = json.loads(raw)
                    return parsed if isinstance(parsed, dict) else {}
                except Exception:
                    return {}
            return {}

        _official_odds_map = _parse_json_map(pred.get("odds_json")) if pred else {}
        _official_ev_map = _parse_json_map(pred.get("ev_json")) if pred else {}

        def _official_odds_for(market: str, selection: str) -> Optional[float]:
            raw = _official_odds_map.get(f"{market}:{selection}")
            if isinstance(raw, dict):
                raw = raw.get("odds")
            try:
                val = float(raw)
            except (TypeError, ValueError):
                return None
            return val if val > 1.0 else None

        def _official_ev_for(market: str, selection: str) -> Optional[float]:
            raw = _official_ev_map.get(f"{market}:{selection}")
            if isinstance(raw, dict):
                raw = raw.get("ev", raw.get("ev_pct"))
            try:
                val = float(raw)
            except (TypeError, ValueError):
                return None
            if abs(val) <= 1.0:
                val *= 100.0
            return round(val, 1)

        fallback_analysis = None
        if pred is None:
            _game_dict = {
                "game_id": gid,
                "game_date": g["game_date"],
                "start_time": g["start_time"],
                "start_time_utc": g["start_time_utc"],
                "status": g["status"],
                "home_abbr": g["home_abbr"],
                "away_abbr": g["away_abbr"],
                "home_score": g["home_score"],
                "away_score": g["away_score"],
            }
            if _is_pre_game(_game_dict):
                try:
                    fallback_analysis = analyze_game(
                        db, _game_dict, ro_adapter=Database.readonly_adapter(DB_PATH)
                    )
                except Exception:
                    fallback_analysis = None
            if fallback_analysis:
                _proj = fallback_analysis.get("projection") or {}
                _probs = fallback_analysis.get("probabilities") or {}
                _lines = _probs.get("lines") or {}
                pred = {
                    "exp_margin": _proj.get("exp_margin"),
                    "exp_total": _proj.get("exp_total"),
                    "home_pts": _proj.get("home_pts"),
                    "away_pts": _proj.get("away_pts"),
                    "home_poss": _proj.get("possessions"),
                    "away_poss": _proj.get("possessions"),
                    "prob_home_ml": _probs.get("ml_home"),
                    "prob_away_ml": _probs.get("ml_away"),
                    "prob_home_spread": _probs.get("spread_home"),
                    "prob_away_spread": _probs.get("spread_away"),
                    "prob_over": _probs.get("over"),
                    "prob_under": _probs.get("under"),
                    "prob_home_tt_over": _probs.get("home_tt_over"),
                    "prob_home_tt_under": _probs.get("home_tt_under"),
                    "prob_away_tt_over": _probs.get("away_tt_over"),
                    "prob_away_tt_under": _probs.get("away_tt_under"),
                    "spread_line": _lines.get("spread_home"),
                    "total_line": _lines.get("total"),
                    "home_tt_line": _lines.get("home_tt"),
                    "away_tt_line": _lines.get("away_tt"),
                    "odds_json": None,
                    "ev_json": None,
                }

        # Market lines (fuente principal de líneas y cuotas)
        ml_rows = conn.execute(
            "SELECT market, selection, line, odds FROM market_lines WHERE game_id = ?",
            (gid,),
        ).fetchall()
        market_lines: Dict[str, Dict[str, Any]] = {}
        for ml in ml_rows:
            key = f"{ml['market']}:{ml['selection']}"
            market_lines[key] = {"line": ml["line"], "odds": ml["odds"]}

        # Team stats
        home_stats = conn.execute(
            "SELECT * FROM team_stats WHERE team_abbr = ? ORDER BY as_of_date DESC LIMIT 1",
            (g["home_abbr"],),
        ).fetchone()
        away_stats = conn.execute(
            "SELECT * FROM team_stats WHERE team_abbr = ? ORDER BY as_of_date DESC LIMIT 1",
            (g["away_abbr"],),
        ).fetchone()

        # Team names
        home_team = conn.execute(
            "SELECT full_name, city FROM teams WHERE abbreviation = ?", (g["home_abbr"],)
        ).fetchone()
        away_team = conn.execute(
            "SELECT full_name, city FROM teams WHERE abbreviation = ?", (g["away_abbr"],)
        ).fetchone()

        # Líneas desde market_lines (pueden faltar en predictions).
        # El snapshot almacenado manda: si la predicción trae línea, se usa esa
        # aunque market_lines tenga una línea más nueva (p. ej. en vivo).
        spread_line_row = market_lines.get("spread:home")
        total_line_row = market_lines.get("total:over") or market_lines.get("total:under")
        spread_line = spread_line_row["line"] if spread_line_row else None
        total_line = total_line_row["line"] if total_line_row else None
        _had_market_total = total_line is not None
        if pred:
            if pred.get("spread_line") is not None:
                spread_line = float(pred.get("spread_line"))
            if pred.get("total_line") is not None:
                total_line = float(pred.get("total_line"))
        total_line_is_model = False
        if total_line is None and pred and pred.get("exp_total") is not None:
            total_line = math.floor(float(pred["exp_total"])) + 0.5
            total_line_is_model = True
        elif not _had_market_total and not _pred_stored and total_line is not None:
            # Sin predicción en BD ni market_lines: la línea total vino de la
            # sugerencia del modelo calculada en memoria.
            total_line_is_model = True
        home_tt_line_real = (market_lines.get("tt_home:over") or market_lines.get("tt_home:under") or {}).get("line")
        away_tt_line_real = (market_lines.get("tt_away:over") or market_lines.get("tt_away:under") or {}).get("line")

        # Si la predicción guardada NO traía línea real (NULL), recalcular en memoria
        # las probabilidades de Spread/Total/TT con las líneas reales de market_lines.
        # No se escribe la BD ni se sobrescribe el snapshot almacenado.
        prediction_lines_missing = {
            "spread_home": (pred.get("spread_line") is None) if pred else True,
            "total": (pred.get("total_line") is None) if pred else True,
            "home_tt": (pred.get("home_tt_line") is None) if pred else True,
            "away_tt": (pred.get("away_tt_line") is None) if pred else True,
        }
        display_probs: Dict[str, Any] = {}
        lines_recomputed: List[str] = []
        if pred and pred.get("exp_margin") is not None and pred.get("exp_total") is not None:
            _needs_recompute = (
                (prediction_lines_missing["spread_home"] and spread_line is not None)
                or (prediction_lines_missing["total"] and total_line is not None)
                or (prediction_lines_missing["home_tt"] and home_tt_line_real is not None)
                or (prediction_lines_missing["away_tt"] and away_tt_line_real is not None)
            )
            if _needs_recompute:
                _proj = {
                    "exp_margin": float(pred.get("exp_margin") or 0.0),
                    "exp_total": float(pred.get("exp_total") or 0.0),
                    "home_pts": float(pred.get("home_pts") or 0.0),
                    "away_pts": float(pred.get("away_pts") or 0.0),
                    "possessions": float(pred.get("home_poss") or pred.get("away_poss") or 99.4),
                    "league": {"pace": 99.4},
                }
                _lines_for_probs: Dict[str, float] = {}
                if spread_line is not None:
                    _lines_for_probs["spread_home"] = float(spread_line)
                if total_line is not None:
                    _lines_for_probs["total"] = float(total_line)
                if home_tt_line_real is not None:
                    _lines_for_probs["home_tt"] = float(home_tt_line_real)
                if away_tt_line_real is not None:
                    _lines_for_probs["away_tt"] = float(away_tt_line_real)
                _odds_for_probs = {
                    k: {"odds": v.get("odds")}
                    for k, v in market_lines.items()
                    if ":" in k and "opening" not in k and "closing" not in k
                }
                try:
                    _weights = db.get_active_weights() if hasattr(db, "get_active_weights") else {}
                except Exception:
                    _weights = {}
                try:
                    _computed = market_probabilities(_proj, _lines_for_probs, _weights, odds=_odds_for_probs)
                except Exception:
                    _computed = {}
                if isinstance(_computed, dict):
                    display_probs = _computed
                    if prediction_lines_missing["spread_home"] and spread_line is not None:
                        lines_recomputed.append("spread_home")
                    if prediction_lines_missing["total"] and total_line is not None:
                        lines_recomputed.append("total")
                    if prediction_lines_missing["home_tt"] and home_tt_line_real is not None:
                        lines_recomputed.append("home_tt")
                    if prediction_lines_missing["away_tt"] and away_tt_line_real is not None:
                        lines_recomputed.append("away_tt")

        def _display_prob(stored_key: str, computed_key: str, was_missing: bool) -> Optional[float]:
            stored_val = pred.get(stored_key) if pred else None
            if not was_missing and stored_val is not None:
                return float(stored_val)
            computed_val = display_probs.get(computed_key)
            return float(computed_val) if computed_val is not None else (float(stored_val) if stored_val is not None else None)

        def clamp(v: float, lo: float, hi: float) -> float:
            return max(lo, min(hi, v))

        def _est_ev(prob: Optional[float], odds: Any, p_push: float = 0.0) -> Optional[float]:
            """EV% estimado a partir de probabilidad y cuota decimal, descontando push.
            EV = P(win)*(cuota - 1) - P(loss), donde P(loss) = 1 - P(win) - P(push).
            None si falta prob."""
            if prob is None:
                return None
            try:
                d = float(odds)
            except (TypeError, ValueError):
                return None
            if d <= 1:
                return None
            p = float(prob)
            p_push = clamp(p_push, 0.0, 1.0)
            p_lose = max(0.0, 1.0 - p - p_push)
            return round((p * (d - 1.0) - p_lose) * 100, 1)

        prob_over = _display_prob("prob_over", "over", prediction_lines_missing["total"])
        prob_under = _display_prob("prob_under", "under", prediction_lines_missing["total"])
        total_side = "Over" if (prob_over or 0) >= (prob_under or 0) else "Under"
        total_sel = "over" if total_side == "Over" else "under"
        total_odds_val = (market_lines.get(f"total:{total_sel}") or {}).get("odds")

        # Mejor Lado: comparar mejor prob del Spread vs mejor prob del Moneyline.
        home_sp = _display_prob("prob_home_spread", "spread_home", prediction_lines_missing["spread_home"])
        away_sp = _display_prob("prob_away_spread", "spread_away", prediction_lines_missing["spread_home"])
        home_ml = _display_prob("prob_home_ml", "ml_home", False)
        away_ml = _display_prob("prob_away_ml", "ml_away", False)
        prob_home_tt_over = _display_prob("prob_home_tt_over", "home_tt_over", prediction_lines_missing["home_tt"])
        prob_home_tt_under = _display_prob("prob_home_tt_under", "home_tt_under", prediction_lines_missing["home_tt"])
        prob_away_tt_over = _display_prob("prob_away_tt_over", "away_tt_over", prediction_lines_missing["away_tt"])
        prob_away_tt_under = _display_prob("prob_away_tt_under", "away_tt_under", prediction_lines_missing["away_tt"])
        best_spread = max([x for x in (home_sp, away_sp) if x is not None], default=None)
        best_ml = max([x for x in (home_ml, away_ml) if x is not None], default=None)

        if best_spread is not None and (best_ml is None or best_spread >= best_ml):
            side_sel = "home" if (home_sp or 0) >= (away_sp or 0) else "away"
            side_team = g["home_abbr"] if side_sel == "home" else g["away_abbr"]
            side_line = spread_line if side_sel == "home" else (-spread_line if spread_line is not None else None)
            side_market = "spread"
        elif best_ml is not None:
            side_sel = "home" if (home_ml or 0) >= (away_ml or 0) else "away"
            side_team = g["home_abbr"] if side_sel == "home" else g["away_abbr"]
            side_line = None
            side_market = "ml"
        else:
            side_sel = "home"
            side_team = g["home_abbr"]
            side_line = None
            side_market = "ml"
        side_odds_val = (market_lines.get(f"{side_market}:{side_sel}") or {}).get("odds")

        def pick_prob(market: str, selection: str) -> Optional[float]:
            if not pred:
                return None
            if market == "spread":
                key = f"prob_{selection}_spread"  # prob_home_spread / prob_away_spread
            else:
                key = f"prob_{selection}_ml"      # prob_home_ml / prob_away_ml
            val = pred[key] if key in pred.keys() else None
            return float(val) if val is not None else None

        exp_total_val = pred["exp_total"] if pred else None
        exp_margin_val = pred["exp_margin"] if pred else None
        total_prob = prob_over if total_side == "Over" else prob_under
        side_prob = pick_prob(side_market, side_sel)

        if total_line is not None:
            if exp_total_val is not None:
                total_reason = (
                    f"El modelo proyecta {float(exp_total_val):.1f} puntos. "
                    f"Línea en {float(total_line):.1f}. Recomendación: {total_side}."
                )
            else:
                total_reason = (
                    f"Línea oficial en {float(total_line):.1f}. "
                    f"Sin proyección del modelo disponible."
                )
        else:
            total_reason = "Sin línea de total disponible."

        if side_line is not None:
            if exp_margin_val is not None:
                side_reason = (
                    f"{side_team} {side_line:+.1f}. El modelo proyecta un margen "
                    f"{float(exp_margin_val):+.1f}."
                )
            else:
                side_reason = (
                    f"{side_team} {side_line:+.1f}. "
                    f"Sin proyección del modelo disponible."
                )
        else:
            side_reason = f"Moneyline {side_team}."

        # Construir candidatos de picks (incluye Team Totals).
        candidatos = []
        total_candidatos = []

        def _push_spread(linea):
            if linea is None:
                return 0.0
            return 0.035 if abs(float(linea) - round(float(linea))) < 1e-9 else 0.0

        def _push_total(linea):
            if linea is None:
                return 0.0
            return 0.030 if abs(float(linea) - round(float(linea))) < 1e-9 else 0.0

        def _odds(clave):
            return (market_lines.get(clave) or {}).get("odds")

        def _linea_tt(clave):
            return (market_lines.get(clave) or {}).get("line")

        # Total Over/Under (emparejamiento explícito selección-prob-clave)
        if total_line is not None and pred:
            for sel, p, key in [
                ("over", prob_over, "total:over"),
                ("under", prob_under, "total:under"),
            ]:
                if p is None:
                    continue
                d = _official_odds_for("total", sel) or _odds(key)
                ev = _official_ev_for("total", sel)
                if ev is None:
                    ev = _est_ev(float(p), d, _push_total(total_line))
                # Si no hay cuota real, nunca inventar EV
                if d is None:
                    ev = None
                edge = float(p) - (1.0 / float(d)) if d is not None else None
                total_candidatos.append({
                    "market": "total", "selection": sel, "line": total_line,
                    "prob": float(p), "ev_pct": ev,
                    "odds": float(d) if d is not None else None, "edge": edge,
                })

        # Spread Home/Away
        if spread_line is not None and pred:
            for sel, p, key in [("home", home_sp, "spread:home"), ("away", away_sp, "spread:away")]:
                if p is None:
                    continue
                d = _official_odds_for("spread", sel) or _odds(key)
                line_val = spread_line if sel == "home" else -spread_line
                ev = _official_ev_for("spread", sel)
                if ev is None:
                    ev = _est_ev(float(p), d, _push_spread(spread_line))
                if d is None:
                    ev = None
                edge = float(p) - (1.0 / float(d)) if d is not None else None
                candidatos.append({
                    "market": "spread", "selection": sel, "line": line_val,
                    "prob": float(p), "ev_pct": ev,
                    "odds": float(d) if d is not None else None, "edge": edge,
                })

        # Moneyline Home/Away
        if pred:
            for sel, p, key in [("home", home_ml, "ml:home"), ("away", away_ml, "ml:away")]:
                if p is None:
                    continue
                d = _official_odds_for("ml", sel) or _odds(key)
                ev = _official_ev_for("ml", sel)
                if ev is None:
                    ev = _est_ev(float(p), d, 0.0)
                if d is None:
                    ev = None
                edge = float(p) - (1.0 / float(d)) if d is not None else None
                candidatos.append({
                    "market": "ml", "selection": sel, "line": None,
                    "prob": float(p), "ev_pct": ev,
                    "odds": float(d) if d is not None else None, "edge": edge,
                })

        # Team Totals
        if pred:
            home_tt_line_v = _linea_tt("tt_home:over") or _linea_tt("tt_home:under")
            away_tt_line_v = _linea_tt("tt_away:over") or _linea_tt("tt_away:under")
            tt_cands = [
                ("tt_home", "over", prob_home_tt_over, "tt_home:over", home_tt_line_real),
                ("tt_home", "under", prob_home_tt_under, "tt_home:under", home_tt_line_real),
                ("tt_away", "over", prob_away_tt_over, "tt_away:over", away_tt_line_real),
                ("tt_away", "under", prob_away_tt_under, "tt_away:under", away_tt_line_real),
            ]
            for market, sel, p, key, linea in tt_cands:
                if p is None or linea is None:
                    continue
                d = _official_odds_for(market, sel) or _odds(key)
                ev = _official_ev_for(market, sel)
                if ev is None:
                    ev = _est_ev(float(p), d, _push_total(linea))
                if d is None:
                    ev = None
                edge = float(p) - (1.0 / float(d)) if d is not None else None
                candidatos.append({
                    "market": market, "selection": sel, "line": float(linea),
                    "prob": float(p), "ev_pct": ev,
                    "odds": float(d) if d is not None else None, "edge": edge,
                })

        # El pick positivo gana; si no existe, se conserva el mejor candidato
        # con cuota conocida y, finalmente, el de mayor probabilidad.
        # Unificación: usa _primary_market_picks como única fuente de verdad
        # para selección de picks (Total + secundario), eliminando la lógica
        # duplicada _candidate_rank.
        # market_line=True se asigna a todos los candidatos porque todos provienen
        # de market_lines (datos de mercado reales, no líneas modelo sintéticas).
        # _primary_market_picks requiere market_line=True para mercados no-ML
        # (_eligible), por lo que no forzamos picks sin línea real como elegibles.
        _all_picks = []
        for c in total_candidatos:
            c = dict(c)
            c["market_line"] = True
            _all_picks.append(c)
        for c in candidatos:
            c = dict(c)
            c["market_line"] = True
            _all_picks.append(c)

        dos_picks = _primary_market_picks(_all_picks, limit=2) or []

        # Construir two_picks con formato esperado por la UI
        two_picks = []
        for c in dos_picks:
            if c["market"] == "total":
                label = f"{c['selection'].capitalize()} {c['line']}" if c["line"] else "Sin línea"
                reason = total_reason
            elif c["market"] == "spread":
                team = g["home_abbr"] if c["selection"] == "home" else g["away_abbr"]
                line_val = c["line"]
                label = f"{team} {line_val:+.1f}" if line_val is not None else team
                reason = side_reason
            elif c["market"] == "ml":
                team = g["home_abbr"] if c["selection"] == "home" else g["away_abbr"]
                label = team
                reason = side_reason
            else:
                team = g["home_abbr"] if c["market"] == "tt_home" else g["away_abbr"]
                label = f"{team} {c['selection'].capitalize()} {c['line']}" if c["line"] else team
                reason = side_reason

            two_picks.append({
                "market": c["market"],
                "selection": c["selection"],
                "label": label,
                "line": c["line"],
                "prob": c["prob"],
                "odds": _round_odds(c.get("odds")),
                "ev_pct": c["ev_pct"],
                "odds_missing": bool(c.get("odds_missing") or c.get("odds") is None),
                "informational": c["ev_pct"] is None or float(c["ev_pct"]) <= 0,
                "line_source": "model" if c["market"] == "total" and total_line_is_model else "market",
                "frozen": True,
                "frozen_source": "bake",
                "reason": reason,
            })

        # ==== GARANTÍA DE NEGOCIO: Pick 1 es Total obligatorio si hay línea de total ====
        # _primary_market_picks solo elige mercados con EV>0, así que un Total con
        # EV negativo se descarta y el lado (ML/Spread) subiría a Pick 1, violando
        # la regla "Pick 1 = Total". Se reordena/crea el Total primero.
        _tp_idx = next((i for i, _p in enumerate(two_picks) if _p.get("market") == "total"), None)
        _side_picks = [p for p in two_picks if p.get("market") != "total"]
        _tp = two_picks[_tp_idx] if _tp_idx is not None else None
        if total_line is not None and _tp is None:
            _tc = next((c for c in (total_candidatos or []) if c.get("market") == "total"), None)
            if _tc is not None:
                _sel = _tc.get("selection") or "over"
                _tp = {
                    "market": "total", "selection": _sel,
                    "label": f"{_sel.capitalize()} {_tc.get('line')}" if _tc.get("line") is not None else _sel.capitalize(),
                    "line": _tc.get("line"), "prob": _tc.get("prob"), "odds": _tc.get("odds"),
                    "ev_pct": _tc.get("ev_pct"), "edge": _tc.get("edge"),
                    "informational": True, "line_source": "market", "frozen": True,
                    "frozen_source": "bake", "reason": "Total obligatorio (sin valor de mercado).",
                }
        if total_line is not None and _tp is not None:
            two_picks = [_tp] + _side_picks[:1]
        else:
            two_picks = _side_picks[:1]
        # ================================================================================

        _game_pre_check = _is_pre_game({
            "status": g["status"], "start_time": g["start_time"],
            "game_date": g["game_date"],
        })
        # Para juegos en vivo/final: NO recalcular picks con cuotas actuales.
        # Prioridad: 1) Predicción almacenada (snapshot oficial horneado en bake), 
        # 2) Snapshot en memoria (fallback READ_ONLY sin slim), 
        # 3) Vacío (nunca fallback a análisis en vivo).
        if not _game_pre_check:
            two_picks = []
            # 1) Usar predicción almacenada (fuente oficial horneada en bake)
            if _pred_stored:
                _frozen_odds_map = _parse_json_map(pred.get("odds_json"))
                _frozen_ev_map = _parse_json_map(pred.get("ev_json"))

                def _frozen_pick(market, sel, prob, line, odds_v, ev_v):
                    if prob is None or (line is None and market != "ml"):
                        return None
                    try:
                        prob_value = float(prob)
                        odds_value = float(odds_v) if odds_v is not None else None
                    except (TypeError, ValueError):
                        return None
                    ev_value = None
                    if ev_v is not None:
                        if isinstance(ev_v, dict):
                            ev_v = ev_v.get("ev", ev_v.get("ev_pct"))
                        try:
                            ev_value = float(ev_v)
                            if abs(ev_value) <= 1.0:
                                ev_value *= 100.0
                            ev_value = round(ev_value, 1)
                        except (TypeError, ValueError):
                            ev_value = None
                    if not 0.0 <= prob_value <= 1.0 or (odds_value is not None and odds_value <= 1.0):
                        return None
                    team_v = g["home_abbr"] if sel == "home" else g["away_abbr"]
                    if market == "total":
                        label_v = f"{sel.capitalize()} {line:g}" if line is not None else sel.capitalize()
                    elif market == "spread":
                        label_v = f"{team_v} {float(line):+.1f}" if line is not None else team_v
                    elif market == "ml":
                        label_v = team_v
                    else:
                        label_v = f"{team_v} {sel.capitalize()} {line:g}" if line is not None else team_v
                    return {
                        "market": market, "selection": sel, "label": label_v,
                        "key": f"{market}:{sel}",
                        "line": line, "prob": prob_value,
                        "odds": _round_odds(odds_value), "ev_pct": None if odds_value is None else ev_value,
                        "odds_missing": odds_value is None,
                        "informational": (None if odds_value is None else ev_value) is None or (None if odds_value is None else ev_value) <= 0,
                        "frozen": True,
                        "frozen_source": "stored_prediction",
                        "market_line": line if market != "ml" else None,
                        "reason": "Pick pre-partido congelado (desde predicción almacenada).",
                    }

                def _stored_pair_picks(market, selections, line, line_key=None):
                    if market != "ml" and line is None:
                        return []
                    out = []
                    # Tope de EV unificado (config.max_ev_cap = 0.15 = 15%)
                    max_ev_cap_pct = float(DEFAULT_WEIGHTS.get("max_ev_cap", 0.15)) * 100.0
                    # Pre-cargar ambos lados para aplicar shrunk_pair y obtener
                    # probabilidades calibradas (no crudas) para EV y display.
                    raw_probs = {}
                    raw_odds = {}
                    for selection, probability_key, opposite in selections:
                        try:
                            raw_probs[selection] = float(pred[probability_key])
                        except (KeyError, TypeError, ValueError):
                            raw_probs[selection] = None
                        try:
                            _oe = _frozen_odds_map.get(f"{market}:{selection}")
                            odds_v = float(_oe.get("odds")) if isinstance(_oe, dict) else float(_oe) if _oe is not None else None
                            if odds_v is not None and odds_v <= 1.0:
                                odds_v = None
                            raw_odds[selection] = odds_v
                        except (KeyError, TypeError, ValueError, AttributeError):
                            raw_odds[selection] = None
                    # Aplicar shrink para obtener probabilidades calibradas
                    sel_keys = [s[0] for s in selections]
                    shrunk_probs = dict(raw_probs)
                    if len(sel_keys) == 2:
                        a, b = sel_keys[0], sel_keys[1]
                        pa, pb = raw_probs.get(a), raw_probs.get(b)
                        oa, ob = raw_odds.get(a), raw_odds.get(b)
                        if pa is not None and pb is not None and oa and ob:
                            shrunk_a, shrunk_b = shrunk_pair(pa, pb, oa, ob, market)
                            shrunk_probs = {a: shrunk_a, b: shrunk_b}
                    for selection, probability_key, opposite in selections:
                        key = f"{market}:{selection}"
                        prob_v = shrunk_probs.get(selection)
                        if prob_v is None:
                            continue
                        try:
                            _oe = _frozen_odds_map.get(key)
                            odds_v = float(_oe.get("odds")) if isinstance(_oe, dict) else float(_oe) if _oe is not None else None
                            if odds_v is not None and odds_v <= 1.0:
                                odds_v = None
                        except (KeyError, TypeError, ValueError, AttributeError):
                            odds_v = None
                        ev_v = _frozen_ev_map.get(key)
                        if odds_v is not None:
                            push = _push_total(line) if market in ("total", "tt_home", "tt_away") else (
                                _push_spread(line) if market == "spread" else 0.0
                            )
                            ev_v = _est_ev(prob_v, odds_v, push)
                            # Clamp al tope configurado (15%)
                            if ev_v is not None and ev_v > max_ev_cap_pct:
                                ev_v = round(max_ev_cap_pct, 1)
                        elif ev_v is None:
                            ev_v = None
                        if market == "ml":
                            pick_line = None
                        else:
                            pick_line = -float(line) if market == "spread" and selection == "away" else line
                        candidate = _frozen_pick(market, selection, prob_v, pick_line, odds_v, ev_v)
                        if candidate:
                            out.append(candidate)
                    return out

                def _candidate_rank(candidate):
                    ev = candidate.get("ev_pct")
                    return (
                        ev is not None and float(ev) > 0,
                        ev is not None,
                        float(ev) if ev is not None else float("-inf"),
                        float(candidate.get("prob") or 0),
                    )

                _total_line_frozen = pred["total_line"] if pred.get("total_line") is not None else total_line
                _total_frozen = _stored_pair_picks(
                    "total", [("over", "prob_over", "under"), ("under", "prob_under", "over")],
                    _total_line_frozen,
                )
                if _total_frozen:
                    _total_pick = max(_total_frozen, key=_candidate_rank)
                    two_picks = [_total_pick]
                    _secondary = []
                    for _market, _line_key, _selections in (
                        ("ml", None, [("home", "prob_home_ml", "away"), ("away", "prob_away_ml", "home")]),
                        ("spread", "spread_line", [("home", "prob_home_spread", "away"), ("away", "prob_away_spread", "home")]),
                        ("tt_home", "home_tt_line", [("over", "prob_home_tt_over", "under"), ("under", "prob_home_tt_under", "over")]),
                        ("tt_away", "away_tt_line", [("over", "prob_away_tt_over", "under"), ("under", "prob_away_tt_under", "over")]),
                    ):
                        if _market == "ml":
                            _line_frozen = None
                        else:
                            _line_frozen = pred[_line_key] if _line_key in pred.keys() else None
                        _secondary.extend(_stored_pair_picks(_market, _selections, _line_frozen))
                    if _secondary:
                        two_picks.append(max(_secondary, key=_candidate_rank))
                for pick in two_picks:
                    pick["frozen"] = True
                    pick["frozen_source"] = "stored_prediction"
            # 2) Solo si no hay predicción almacenada, intentar snapshot en memoria
            elif not _pred_stored:
                _snap_picks = _nba_snapshot_get(gid, g["game_date"])
                if _snap_picks:
                    two_picks = [
                        {**_sp, "frozen": True, "frozen_source": "recovered_snapshot", "frozen_reason": "Pick pre-partido congelado (snapshot al inicio)"}
                        for _sp in _snap_picks
                    ][:2]
                # 3) Fallback final: si no hay predicción ni snapshot, usar modelo en vivo
                # (solo READ_ONLY sin slim o primer despliegue). Etiquetar como modelo en vivo.
                else:
                    try:
                        _live_analysis = analyze_game(
                            db, {"game_id": gid, "game_date": g["game_date"], "status": g["status"],
                                 "home_abbr": g["home_abbr"], "away_abbr": g["away_abbr"]},
                            ro_adapter=Database.readonly_adapter(DB_PATH)
                        )
                        _live_picks = _live_analysis.get("two_picks") or []
                        if _live_picks:
                            for _lp in _live_picks:
                                _lp["frozen"] = False
                                _lp["frozen_source"] = "live_model"
                                _lp["frozen_reason"] = "Modelo en vivo (sin snapshot pre-partido)"
                                _ev = _lp.get("ev_pct")
                                if _ev is None or float(_ev) <= 0:
                                    _lp["informational"] = True
                            two_picks = _live_picks[:2]
                    except Exception:
                        two_picks = []
        # Para pre-partido: guardar snapshot si hay picks
        if _game_pre_check and two_picks:
            _nba_snapshot_store(
                {"game_id": gid, "game_date": g["game_date"]},
                [{k: p.get(k) for k in ("market", "selection", "label", "line", "prob", "odds", "ev_pct", "reason", "odds_missing")}
                 for p in two_picks],
            )

        # Enriquecer razones con métricas avanzadas (pace/ortg/drtg).
        home_pace_v = home_stats["pace"] if home_stats and home_stats["pace"] is not None else None
        home_ortg_v = home_stats["ortg"] if home_stats and home_stats["ortg"] is not None else None
        home_drtg_v = home_stats["drtg"] if home_stats and home_stats["drtg"] is not None else None
        away_pace_v = away_stats["pace"] if away_stats and away_stats["pace"] is not None else None
        away_ortg_v = away_stats["ortg"] if away_stats and away_stats["ortg"] is not None else None
        away_drtg_v = away_stats["drtg"] if away_stats and away_stats["drtg"] is not None else None
        pace_note = ""
        if home_pace_v is not None and away_pace_v is not None:
            pace_note = f" Pace {home_pace_v:.0f} vs {away_pace_v:.0f}."
        
        for _p in two_picks:
            if _p.get("market") == "total" and total_line is not None and exp_total_val is not None:
                # Build analytical reason for Total
                delta = float(exp_total_val) - float(total_line)
                if _p.get("selection") == "over":
                    # Over: look for weak defenses (high DRtg) or fast pace
                    weak_def = []
                    if home_drtg_v is not None and home_drtg_v > 112:
                        weak_def.append(f"{g['home_abbr']} DRtg {home_drtg_v:.1f}")
                    if away_drtg_v is not None and away_drtg_v > 112:
                        weak_def.append(f"{g['away_abbr']} DRtg {away_drtg_v:.1f}")
                    def_text = f"La defensa de {', '.join(weak_def)} es vulnerable. " if weak_def else ""
                    _p["reason"] = (
                        f"El modelo ve valor en el Over. Ambos equipos juegan a ritmo similar{pace_note} "
                        f"{def_text}La proyección de {float(exp_total_val):.1f} pts supera la línea de {float(total_line):.1f}, "
                        f"margen de {delta:+.1f} pts."
                    )
                else:
                    # Under: look for strong defenses (low DRtg) or slow pace
                    strong_def = []
                    if home_drtg_v is not None and home_drtg_v < 110:
                        strong_def.append(f"{g['home_abbr']} DRtg {home_drtg_v:.1f}")
                    if away_drtg_v is not None and away_drtg_v < 110:
                        strong_def.append(f"{g['away_abbr']} DRtg {away_drtg_v:.1f}")
                    def_text = f"La defensa de {', '.join(strong_def)} es élite. " if strong_def else ""
                    _p["reason"] = (
                        f"El modelo ve valor en el Under. {def_text}Ritmo controlado{pace_note} "
                        f"proyecta {float(exp_total_val):.1f} pts, bajo la línea de {float(total_line):.1f} "
                        f"(margen {delta:+.1f} pts)."
                    )
            elif _p.get("market") in ("spread", "ml") and exp_margin_val is not None:
                # Build analytical reason for Spread/ML
                margin = float(exp_margin_val)
                home_net = (home_ortg_v - home_drtg_v) if (home_ortg_v is not None and home_drtg_v is not None) else None
                away_net = (away_ortg_v - away_drtg_v) if (away_ortg_v is not None and away_drtg_v is not None) else None
                
                if _p.get("market") == "spread":
                    pick_team = g['home_abbr'] if _p.get("selection") == "home" else g['away_abbr']
                    pick_net = home_net if _p.get("selection") == "home" else away_net
                    pick_prob_pct = float(_p.get("prob") or 0.0) * 100.0
                    _p["reason"] = (
                        f"El modelo proyecta un margen de {margin:+.1f} pts. "
                        f"{_p['label']} cubre con {pick_prob_pct:.1f}% de probabilidad."
                        + (f" Net Rating de {pick_team}: {pick_net:+.1f} pts." if pick_net is not None else "")
                    )
                else:
                    # ML: la razón debe nombrar al equipo elegido, no al favorito por margen.
                    pick_team = g['home_abbr'] if _p.get("selection") == "home" else g['away_abbr']
                    pick_prob_pct = float(_p.get("prob") or 0.0) * 100.0
                    _p["reason"] = (
                        f"Moneyline {pick_team} al {pick_prob_pct:.1f}%. "
                        f"El modelo proyecta un margen de {margin:+.1f} pts."
                        + (f" Net Rating local {home_net:+.1f} vs visitante {away_net:+.1f}."
                           if home_net is not None and away_net is not None else
                           " Sin datos de Net Rating disponibles.")
                    )

        # Recent form (L5) SOLO desde team_stats (sin fallback al récord global).
        def recent_from_stats(stats: Optional[sqlite3.Row]) -> List[Dict[str, Any]]:
            if not stats:
                return []
            wins = stats["l5_wins"] or 0
            losses = stats["l5_losses"] or 0
            total_l5 = wins + losses
            if total_l5 <= 0:
                return []
            win_pct = wins / total_l5 * 100
            out = []
            for i in range(5):
                won = i < wins
                out.append({
                    "won": won,
                    "pts": int(stats["l5_pts_pg"] or 0),
                    "pct": win_pct,
                })
            return out

        from tzutil import format_start_label as _fmt_start_label_game

        # La cabecera debe reflejar exactamente los 2 picks finales (Total + Lado),
        # no una selección recalculada por separado.
        _final_total_pick = next((p for p in two_picks if p.get("market") == "total"), None)
        _final_side_pick = next((p for p in two_picks if p.get("market") != "total"), None)
        if _final_total_pick and _final_total_pick.get("selection") in ("over", "under"):
            total_sel = _final_total_pick.get("selection")
            total_side = "Over" if total_sel == "over" else "Under"
        if _final_side_pick:
            _fs_market = _final_side_pick.get("market")
            if _fs_market in ("ml", "spread"):
                side_market = _fs_market
                if _final_side_pick.get("selection") in ("home", "away"):
                    side_sel = _final_side_pick.get("selection")
                    side_team = g["home_abbr"] if side_sel == "home" else g["away_abbr"]

        game_dict: Dict[str, Any] = {
            "game_id": gid,
            "game_date": g["game_date"],
            "start_time": g["start_time"],
            "start_time_utc": g["start_time_utc"],
            "time": _time_only(g["start_time"] or ""),
            "start_time_label": _fmt_start_label_game(g["start_time_utc"] or g["start_time"]),
            "status": _norm_status(g["status"]),
            "home_score": g["home_score"],
            "away_score": g["away_score"],
            "period": g["period"],
            "clock": g["clock"],
            "home_pace": round(float(home_stats["pace"]), 1) if home_stats and home_stats["pace"] is not None else None,
            "home_ortg": round(float(home_stats["ortg"]), 1) if home_stats and home_stats["ortg"] is not None else None,
            "home_drtg": round(float(home_stats["drtg"]), 1) if home_stats and home_stats["drtg"] is not None else None,
            "away_pace": round(float(away_stats["pace"]), 1) if away_stats and away_stats["pace"] is not None else None,
            "away_ortg": round(float(away_stats["ortg"]), 1) if away_stats and away_stats["ortg"] is not None else None,
            "away_drtg": round(float(away_stats["drtg"]), 1) if away_stats and away_stats["drtg"] is not None else None,
            "quarters": {
                "home": _split_quarters(g["home_score"]) if _norm_status(g["status"]) == "final" else None,
                "away": _split_quarters(g["away_score"]) if _norm_status(g["status"]) == "final" else None,
            },
            "arena": None,
            "city": (home_team["city"] if home_team and "city" in home_team.keys() else None),
            "winner": (
                "home" if (g["home_score"] or 0) > (g["away_score"] or 0) else "away"
            ) if g["home_score"] is not None and g["away_score"] is not None else None,
            "spread_line": _none_to_dash(spread_line),
            "spread_line_num": spread_line,
            "away_spread_line_num": (-float(spread_line)) if spread_line is not None else None,
            "total_line": _none_to_dash(total_line),
            "spread_odds": _fmt_odds(pred, conn, gid, "spread", "away") or _fmt_odds(pred, conn, gid, "spread", "home"),
            "total_odds": _fmt_odds(pred, conn, gid, "total", total_sel),
            "ml_home_odds": _fmt_odds(pred, conn, gid, "ml", "home"),
            "ml_away_odds": _fmt_odds(pred, conn, gid, "ml", "away"),
            "home": {
                "abbr": g["home_abbr"],
                "name": home_team["full_name"] if home_team else g["home_abbr"],
                "record": {
                    "wins": home_stats["wins"] or 0,
                    "losses": home_stats["losses"] or 0,
                } if home_stats else {"wins": 0, "losses": 0},
                "recent": recent_from_stats(home_stats),
            },
            "away": {
                "abbr": g["away_abbr"],
                "name": away_team["full_name"] if away_team else g["away_abbr"],
                "record": {
                    "wins": away_stats["wins"] or 0,
                    "losses": away_stats["losses"] or 0,
                } if away_stats else {"wins": 0, "losses": 0},
                "recent": recent_from_stats(away_stats),
            },
            "best_side": {
                "team": side_team,
                "selection": side_team,
                "market": side_market,
                "odds": _fmt_odds(
                    pred, conn, gid, side_market,
                    "home" if side_team == g["home_abbr"] else "away",
                ),
            },
            "total_pick": {"side": total_side, "selection": total_sel},
            "two_picks": two_picks,
            "prediction_lines_missing": prediction_lines_missing,
            "lines_recomputed_from_market": lines_recomputed,
            "display_probabilities": {
                k: display_probs.get(k)
                for k in ("over", "under", "spread_home", "spread_away", "ml_home", "ml_away",
                          "home_tt_over", "home_tt_under", "away_tt_over", "away_tt_under")
                if display_probs.get(k) is not None
            },
        }
        # El footer debe reflejar el mismo Lado elegido en el panel de 2 Picks.
        _side_ui = next((p for p in two_picks if p.get("market") != "total"), None)
        if _side_ui:
            _side_sel = _side_ui.get("selection")
            _side_team_ui = (
                g["home_abbr"] if _side_sel == "home" or _side_ui.get("market") == "tt_home"
                else g["away_abbr"]
            )
            game_dict["best_side"] = {
                "team": _side_team_ui,
                "selection": _side_ui.get("label") or _side_team_ui,
                "market": _side_ui.get("market"),
                "line": _side_ui.get("line"),
                "odds": _fmt_odds(
                    pred, conn, gid, _side_ui.get("market"),
                    _side_sel if _side_sel in ("home", "away") else ("home" if _side_ui.get("market") == "tt_home" else "away"),
                ),
                "ev_pct": _side_ui.get("ev_pct"),
            }
        # Fetch injuries for this game
        injuries = db.get_latest_injuries(gid)
        if injuries:
            game_dict["injuries"] = injuries
            # Count serious injuries (Out, Doubtful) for badge
            serious = [inj for inj in injuries if inj.get("status") in ("out", "doubtful", "injured reserve", "suspended")]
            game_dict["injury_count"] = len(serious)
        else:
            game_dict["injuries"] = []
            game_dict["injury_count"] = 0
        
        # B2B detection - calculate rest days and B2B status
        from datetime import date
        game_date = g["game_date"]
        for prefix, abbr in [("home", g["home_abbr"]), ("away", g["away_abbr"])]:
            previous = conn.execute(
                "SELECT MAX(game_date) d FROM games WHERE game_date<? AND status='Final' "
                "AND (home_abbr=? OR away_abbr=?)",
                (game_date, abbr, abbr),
            ).fetchone()
            rest_days = None
            is_b2b = 0
            if previous and previous["d"]:
                rest = max(0, (date.fromisoformat(game_date) - date.fromisoformat(previous["d"])).days - 1)
                rest_days = rest
                is_b2b = int(rest == 0)
            game_dict[f"{prefix}_rest_days"] = rest_days
            game_dict[f"{prefix}_b2b"] = is_b2b
        
        # H2H - last 5 head-to-head matchups
        h2h_rows = conn.execute(
            "SELECT * FROM games WHERE game_date<? AND status='Final' "
            "AND ((home_abbr=? AND away_abbr=?) OR (home_abbr=? AND away_abbr=?)) "
            "ORDER BY game_date DESC LIMIT 5",
            (game_date, g["home_abbr"], g["away_abbr"], g["away_abbr"], g["home_abbr"]),
        ).fetchall()
        h2h_list = []
        for h2h in h2h_rows:
            winner = h2h["home_abbr"] if (h2h["home_score"] or 0) > (h2h["away_score"] or 0) else h2h["away_abbr"]
            margin = (h2h["home_score"] or 0) - (h2h["away_score"] or 0)
            total_pts = (h2h["home_score"] or 0) + (h2h["away_score"] or 0)
            h2h_list.append({
                "date": h2h["game_date"],
                "winner": winner,
                "margin": margin,
                "total": total_pts,
                "home_abbr": h2h["home_abbr"],
                "away_abbr": h2h["away_abbr"],
                "home_score": h2h["home_score"],
                "away_score": h2h["away_score"],
            })
        game_dict["h2h"] = h2h_list
        # Liquidación visible: resultado final del pick congelado si terminó.
        _is_final_g = _is_final_status(g["status"])
        for _p in two_picks:
            if isinstance(_p, dict):
                _p.update(_settle_pick_fields(_p, g["home_score"], g["away_score"], _is_final_g))
        game_dict["frozen_missing"] = bool(
            (not _game_pre_check) and (not two_picks)
        )
        game_dict["frozen_reason"] = (
            "Sin pick congelado registrado" if game_dict["frozen_missing"] else None
        )

        result.append(game_dict)
    # Add matchup details for each game
    for game in result:
        matchup = get_matchup_details(db, game["game_id"])
        game["h2h_matches"] = matchup["h2h_matches"]
        game["away_last10"] = matchup["away_last10"]
        game["home_last10"] = matchup["home_last10"]
        game["h2h_summary"] = matchup["h2h_summary"]
        game["away_summary"] = matchup["away_summary"]
        game["home_summary"] = matchup["home_summary"]
    
    conn.close()
    return result




LOG = logging.getLogger("mavericks.web")
WEB_DIR = BASE_DIR / "web"
SCHEDULE_REFRESH_SECONDS = 20
LIVE_REFRESH_SECONDS = 6
REFRESH_TIMEOUT_SECONDS = 45  # Máximo tiempo de espera para fuentes públicas

if _JINJA2_AVAILABLE:
    _JINJA_ENV = Environment(
        loader=FileSystemLoader(str(WEB_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
        auto_reload=True,
    )
    _JINJA_ENV.filters["format_spread"] = _format_spread
    _JINJA_ENV.filters["format_ev"] = _format_ev
    _JINJA_ENV.filters["time_only"] = _time_only
    _JINJA_ENV.filters["format_odds"] = _format_odds
    _JINJA_ENV.filters["nd"] = _none_to_dash
    _JINJA_ENV.filters["espn_logo"] = lambda abbr: "utah" if str(abbr).upper() == "UTA" else str(abbr).lower()
else:
    _JINJA_ENV = None

# ---- Caché en memoria de análisis por partido (acotada, keyed por updated_at) ----
_ANALYSIS_CACHE: "OrderedDict[tuple, Dict[str, Any]]" = OrderedDict()
_ANALYSIS_CACHE_LOCK = threading.Lock()
_ANALYSIS_CACHE_MAX = 512

# ---- Seguridad P0: modo solo lectura, token y rate-limit ----
READ_ONLY = os.environ.get("MAVERICKS_READ_ONLY") == "1"
AUTH_TOKEN = os.environ.get("MAVERICKS_TOKEN") or ""
_RATE_LOCK = threading.Lock()
_RATE_BUCKETS: Dict[str, List[float]] = {}
_RATES_LIMITS = {"/api/refresh": (3, 60), "/api/explain": (10, 60)}

# ---- Adaptador de solo lectura (mode=ro + PRAGMA query_only=ON) ----
_RO_ADAPTER: Optional[_ROAdapter] = None
_RO_ADAPTER_LOCK = threading.Lock()


def _get_ro_adapter() -> _ROAdapter:
    """Devuelve el adaptador de solo lectura (singleton)."""
    global _RO_ADAPTER
    with _RO_ADAPTER_LOCK:
        if _RO_ADAPTER is None:
            _RO_ADAPTER = Database.readonly_adapter(DB_PATH)
        return _RO_ADAPTER


def _rate_ok(client_ip: str, path: str) -> bool:
    limit = _RATES_LIMITS.get(path)
    if not limit:
        return True
    max_n, window = limit
    now = time.monotonic()
    with _RATE_LOCK:
        bucket = [t for t in _RATE_BUCKETS.get(client_ip, []) if now - t < window]
        if len(bucket) >= max_n:
            _RATE_BUCKETS[client_ip] = bucket
            return False
        bucket.append(now)
        _RATE_BUCKETS[client_ip] = bucket
        return True


def _cached_analyze(db: "Database", game: Dict[str, Any], ro_adapter: Optional[_ROAdapter] = None) -> Dict[str, Any]:
    """Devuelve el análisis del partido cacheado por (game_id, updated_at).
    Acotado (LRU) para evitar crecimiento ilimitado; respeta congelamiento
    porque la clave incluye updated_at (live/final no cambian tras congelar)."""
    gid = str(game.get("game_id") or "")
    key = (gid, str(game.get("updated_at") or ""))
    with _ANALYSIS_CACHE_LOCK:
        cached = _ANALYSIS_CACHE.get(key)
        if cached is not None:
            _ANALYSIS_CACHE.move_to_end(key)
            return cached
    analysis = analyze_game(db, game, ro_adapter=ro_adapter)
    with _ANALYSIS_CACHE_LOCK:
        _ANALYSIS_CACHE[key] = analysis
        _ANALYSIS_CACHE.move_to_end(key)
        while len(_ANALYSIS_CACHE) > _ANALYSIS_CACHE_MAX:
            _ANALYSIS_CACHE.popitem(last=False)
    return analysis


_NHL_CONNECTOR = None


def _nhl_connector():
    global _NHL_CONNECTOR
    if _NHL_CONNECTOR is None:
        from data_connectors import NHLConnector

        _NHL_CONNECTOR = NHLConnector()
    return _NHL_CONNECTOR


def _nhl_goalie_card(row: Optional[Dict[str, Any]], fallback_save_pct: Optional[float]) -> Dict[str, Any]:
    if not row:
        return {"name": "", "confirmed": False, "confidence": "Sin confirmar",
                "status": "Sin confirmar",
                "save_pct": fallback_save_pct, "updated_at": None}
    name = str(row.get("name") or row.get("player_name") or "")
    confirmed = bool(row.get("confirmed")) and bool(name)
    if confirmed:
        confidence = "Confirmado"
    elif name:
        confidence = "Probable"
    else:
        confidence = "Sin confirmar"
    save_pct = row.get("save_pct")
    if save_pct is None:
        save_pct = fallback_save_pct
    return {"name": name, "confirmed": confirmed, "confidence": confidence,
            "status": confidence,
            "save_pct": save_pct,
            "gsax_proxy": row.get("gsax_proxy"),
            "goalie_delta": row.get("goalie_delta"),
            "updated_at": row.get("updated_at")
            or datetime.now().astimezone().isoformat(timespec="minutes")}


def _local_tz_label() -> str:
    """Sigla corta de la zona horaria local del servidor (ET/CT/MT/PT/UTC)."""
    try:
        name = datetime.now().astimezone().tzname() or ""
    except Exception:
        return ""
    upper = name.upper()
    for keys, label in (
        (("EASTERN", "ESTE", "ATLANTIC", "ATLÁNTICO", "ATLANTICO"), "ET"),
        (("CENTRAL",), "CT"),
        (("MOUNTAIN", "MONTAÑA", "MONTANA"), "MT"),
        (("PACIFIC", "PACÍFICO", "PACIFICO"), "PT"),
    ):
        if any(key in upper for key in keys):
            return label
    if upper.startswith("UTC"):
        return "UTC"
    return name if len(name) <= 6 else ""


def _nhl_start_label(start_time: Any) -> str:
    """'8:00 p.m. (UTC-4)' convirtiendo el instante a MAVERICKS_TZ."""
    from tzutil import format_start_label

    return format_start_label(start_time)


def _nhl_standings_groups(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Agrupa filas de standings por conferencia/división (orden playoff)."""
    groups: Dict[str, Dict[str, Any]] = {}
    for r in rows or []:
        conf = str(r.get("conference") or "NHL")
        div = str(r.get("division") or "NHL")
        g = groups.setdefault(conf, {"conference": conf, "divisions": {}})
        g["divisions"].setdefault(div, []).append(r)
    out = []
    for conf in ("Eastern", "Western", "NHL"):
        if conf not in groups:
            continue
        divisions = []
        for div in ("Atlantic", "Metropolitan", "Central", "Pacific", "NHL"):
            drows = groups[conf]["divisions"].get(div)
            if drows:
                divisions.append({
                    "division": div,
                    "rows": sorted(drows, key=lambda r: (r.get("conf_rank") or 99, -(r.get("pts") or 0))),
                })
        out.append({"conference": conf, "divisions": divisions})
    for conf, g in groups.items():
        if conf not in {o["conference"] for o in out}:
            out.append({"conference": conf, "divisions": [
                {"division": d, "rows": rs} for d, rs in g["divisions"].items()]})
    return out


def _nhl_h2h_from_db(conn, home_abbr: str, away_abbr: str) -> Optional[Dict[str, Any]]:
    """H2H desde nhl_games Finales persistidos (None si no hay cruces)."""
    try:
        rows = conn.execute(
            "SELECT * FROM nhl_games WHERE status='Final' AND home_score IS NOT NULL"
            " AND ((home_abbr=? AND away_abbr=?) OR (home_abbr=? AND away_abbr=?))"
            " ORDER BY game_date DESC, start_time DESC LIMIT 10",
            (home_abbr, away_abbr, away_abbr, home_abbr),
        ).fetchall()
    except Exception:
        return None
    if not rows:
        return None
    games = []
    home_wins = away_wins = over55 = over65 = 0
    total_goals = 0
    for r in rows:
        d = dict(r)
        hs, as_ = int(d["home_score"]), int(d["away_score"])
        total_goals += hs + as_
        winner = d["home_abbr"] if hs > as_ else d["away_abbr"]
        if winner == home_abbr:
            home_wins += 1
        elif winner == away_abbr:
            away_wins += 1
        over55 += 1 if hs + as_ > 5.5 else 0
        over65 += 1 if hs + as_ > 6.5 else 0
        games.append({
            "game_id": d["game_id"], "game_date_local": d.get("game_date"),
            "home_abbr": d["home_abbr"], "away_abbr": d["away_abbr"],
            "home_score": hs, "away_score": as_, "total_goals": hs + as_,
            "winner_abbr": winner,
        })
    streak = None
    if games:
        last_winner = games[0]["winner_abbr"]
        streak_n = 0
        for g in games:
            if g["winner_abbr"] != last_winner:
                break
            streak_n += 1
        streak = f"{last_winner} x{streak_n}"
    played = len(games)
    return {
        "home_abbr": home_abbr, "away_abbr": away_abbr, "games": games,
        "summary": {
            "played": played, "home_wins": home_wins, "away_wins": away_wins,
            "avg_total": (total_goals / played) if played else None,
            "over55_pct": (over55 / played) if played else None,
            "over65_pct": (over65 / played) if played else None,
            "current_streak": streak,
        },
        "source": "nhl_db",
    }


def _get_nhl_state_uncached(query: Dict[str, Any], connector: Any, date_str: str) -> Dict[str, Any]:
    """Estado NHL sin caché (ver get_nhl_state). Un GET nunca escribe."""
    import nhl_db
    from nhl_engine import analyze_nhl, settle_nhl_pick

    connector = connector if connector is not None else _nhl_connector()
    conn = nhl_db.connect(readonly=READ_ONLY)
    try:
        # Agrupación por fecha LOCAL (MAVERICKS_TZ): ventana ±1 día sobre
        # game_date almacenada y filtrado por fecha local del instante.
        from tzutil import local_date_of as _local_date_of

        games_rows = []
        try:
            _d0 = date.fromisoformat(date_str)
            _range_rows = nhl_db.get_games_range(
                conn,
                (_d0 - timedelta(days=1)).isoformat(),
                (_d0 + timedelta(days=1)).isoformat(),
            )
        except Exception:
            _range_rows = nhl_db.get_games(conn, date_str)
        for _g in _range_rows:
            _ld = _local_date_of(_g.get("start_time_utc") or _g.get("start_time"))
            if _ld is not None:
                if _ld.isoformat() == date_str:
                    games_rows.append(_g)
            elif str(_g.get("game_date") or "") == date_str:
                games_rows.append(_g)
        games_rows.sort(key=lambda g: str(g.get("start_time_utc") or g.get("start_time") or ""))
        synthesized = not games_rows
        lines_by_game: Dict[str, Dict[str, Dict[str, Any]]] = {}
        goalies_live: Dict[str, Dict[str, Any]] = {}
        injuries_all: List[Dict[str, Any]] = []
        if synthesized:
            parsed = connector.fetch_scoreboard(date_str)
            games_rows = [g for g, _lines in parsed]
            for game, lines_list in parsed:
                lines_by_game[str(game["game_id"])] = {
                    f"{ln.get('market')}:{ln.get('selection')}": {
                        "line": ln.get("line"), "odds": ln.get("odds")}
                    for ln in (lines_list or [])
                }
                try:
                    _scoreboard_goalies = game.get("goalies") or {}
                    if _scoreboard_goalies.get("home") or _scoreboard_goalies.get("away"):
                        goalies_live[str(game["game_id"])] = _scoreboard_goalies
                    else:
                        goalies_live[str(game["game_id"])] = connector.fetch_goalies_for_game(game) or {}
                except Exception:
                    goalies_live[str(game["game_id"])] = {}
            try:
                injuries_all = connector.fetch_injuries() or []
            except Exception:
                injuries_all = []
        else:
            # Overlay en vivo (memoria): la slim horneada trae el snapshot
            # pre-partido; si hay juegos de hoy sin finalizar se refrescan
            # marcador/reloj/tiros desde el scoreboard (cacheado 60s).
            try:
                from tzutil import local_today as _tz_today_overlay

                _today_ov = _tz_today_overlay()
                _in_overlay_window = False
                try:
                    _req_d = date.fromisoformat(date_str)
                    _in_overlay_window = (_today_ov - timedelta(days=2)) <= _req_d <= _today_ov
                except Exception:
                    _in_overlay_window = date_str == _today_ov.isoformat()
                if _in_overlay_window and any(
                    str(g.get("status") or "").lower() != "final" for g in games_rows
                ):
                    _live_by_id = {}
                    for _lg, _llines in connector.fetch_scoreboard(date_str):
                        _live_by_id[str(_lg["game_id"])] = _lg
                        if _lg.get("goalies"):
                            goalies_live[str(_lg["game_id"])] = _lg.get("goalies") or {}
                    for _g in games_rows:
                        _live = _live_by_id.get(str(_g["game_id"]))
                        if _live:
                            _lst = str(_live.get("status_state") or "").lower()
                            _lstat = str(_live.get("status") or "").lower()
                            _live_relevant = (
                                _lst in ("in", "post") or "live" in _lstat or "progress" in _lstat
                                or "final" in _lstat or ((_live.get("home_score") or 0) > 0 or (_live.get("away_score") or 0) > 0)
                            )
                            if _live_relevant:
                                for _k in ("status", "status_state", "status_detail", "period", "clock",
                                           "home_score", "away_score", "shots_home", "shots_away",
                                           "saves_home", "saves_away", "linescores_home", "linescores_away"):
                                    if _live.get(_k) is not None:
                                        _g[_k] = _live[_k]
            except Exception:
                pass
            for game in games_rows:
                lines_by_game[str(game["game_id"])] = nhl_db.get_market_lines(conn, game["game_id"])
            all_abbrs = sorted({str(g.get("home_abbr") or "") for g in games_rows}
                               | {str(g.get("away_abbr") or "") for g in games_rows})
            injuries_all = nhl_db.get_injuries_for_teams(conn, *all_abbrs)
            if not injuries_all:
                try:
                    injuries_all = connector.fetch_injuries() or []
                except Exception:
                    injuries_all = []

        stats_cache: Dict[str, Dict[str, Any]] = {}

        def _stats(abbr: str, espn_id: Any = None) -> Dict[str, Any]:
            if abbr in stats_cache:
                return stats_cache[abbr]
            row = nhl_db.get_team_stats(conn, abbr, date_str)
            if row is None and espn_id not in (None, ""):
                try:
                    row = connector.fetch_team_stats(espn_id, abbr)
                except Exception:
                    row = None
            stats_cache[abbr] = row or {}
            return stats_cache[abbr]

        def _rest_days(abbr: str) -> Optional[int]:
            if synthesized:
                return None
            last = nhl_db.last_game_date_before(conn, abbr, date_str)
            if not last:
                return None
            try:
                from datetime import date as _date_cls

                return (_date_cls.fromisoformat(date_str) - _date_cls.fromisoformat(last)).days
            except ValueError:
                return None

        cards: List[Dict[str, Any]] = []
        for game in games_rows:
            home_abbr = str(game.get("home_abbr") or "")
            away_abbr = str(game.get("away_abbr") or "")
            home_stats = _stats(home_abbr, game.get("home_team_id"))
            away_stats = _stats(away_abbr, game.get("away_team_id"))
            raw_lines = lines_by_game.get(str(game["game_id"])) or {}

            def _ln(key1: str, key2: Optional[str] = None) -> Any:
                item = raw_lines.get(key1) or (raw_lines.get(key2) if key2 else None) or {}
                return item.get("line")

            lines = {
                "spread_home": _ln("spread:home"),
                "total": _ln("total:over", "total:under"),
                "home_tt": _ln("tt_home:over", "tt_home:under"),
                "away_tt": _ln("tt_away:over", "tt_away:under"),
            }
            odds = {key: (val or {}).get("odds") for key, val in raw_lines.items()}

            def _goalie(side: str, abbr: str, team_stats: Dict[str, Any]) -> Dict[str, Any]:
                fallback_sv = team_stats.get("save_pct")
                if not synthesized:
                    stored = nhl_db.get_goalies(conn, game["game_id"]).get(abbr)
                    if stored and stored.get("player_name"):
                        return _nhl_goalie_card(stored, fallback_sv)
                    last = nhl_db.get_last_goalie(conn, abbr)
                    if last and last.get("player_name"):
                        return _nhl_goalie_card(last, fallback_sv)
                live = goalies_live.get(str(game["game_id"]), {}).get(side)
                if live:
                    return _nhl_goalie_card(live, fallback_sv)
                return _nhl_goalie_card(None, fallback_sv)

            home_goalie_card = _goalie("home", home_abbr, home_stats)
            away_goalie_card = _goalie("away", away_abbr, away_stats)
            # Métricas avanzadas opcionales (external) con fallback proxy silencioso.
            _adv_home = _adv_away = None
            try:
                import nhl_advanced

                _adv_home = nhl_advanced.get_advanced_metrics(home_abbr)
                _adv_away = nhl_advanced.get_advanced_metrics(away_abbr)
                for _gcard, _adv in ((home_goalie_card, _adv_home), (away_goalie_card, _adv_away)):
                    _real_gsax = nhl_advanced.goalie_gsax_from_advanced(_adv, str(_gcard.get("name") or ""))
                    if _real_gsax is not None:
                        _gcard["gsax_proxy"] = _real_gsax
            except Exception:
                _adv_home = _adv_away = None
            from datetime import timezone as _tz_utc

            from tzutil import get_tz as _get_tz, parse_instant_utc as _parse_instant

            _home_inj = [r for r in (injuries_all or []) if str(r.get("team_abbr") or "").upper() == home_abbr.upper()]
            _away_inj = [r for r in (injuries_all or []) if str(r.get("team_abbr") or "").upper() == away_abbr.upper()]
            if synthesized:
                _odds_ts = datetime.now(_get_tz()).isoformat(timespec="minutes")
                _odds_age = 0.0
            else:
                _stamps = [v.get("captured_at") for v in raw_lines.values() if isinstance(v, dict) and v.get("captured_at")]
                _odds_ts = max(_stamps) if _stamps else None
                _inst = _parse_instant(_odds_ts) if _odds_ts else None
                _odds_age = max((datetime.now(_tz_utc.utc) - _inst).total_seconds() / 60.0, 0.0) if _inst else None
            analysis = analyze_nhl(
                home_stats, away_stats, lines=lines, odds=odds,
                home_abbr=home_abbr, away_abbr=away_abbr,
                home_goalie=home_goalie_card, away_goalie=away_goalie_card,
                home_rest_days=_rest_days(home_abbr), away_rest_days=_rest_days(away_abbr),
                home_injuries=_home_inj, away_injuries=_away_inj,
                home_games_last4=(None if synthesized else nhl_db.count_games_last4(conn, home_abbr, date_str)),
                away_games_last4=(None if synthesized else nhl_db.count_games_last4(conn, away_abbr, date_str)),
                advanced_home=_adv_home, advanced_away=_adv_away,
                odds_timestamp=_odds_ts, odds_age_min=_odds_age,
            )
            home_goalie_card.update({
                "gsax_proxy": analysis.get("gsax_home"),
                "goalie_delta": analysis.get("goalie_delta_home"),
            })
            away_goalie_card.update({
                "gsax_proxy": analysis.get("gsax_away"),
                "goalie_delta": analysis.get("goalie_delta_away"),
            })
            probs = analysis.get("probabilities") or {}
            _stored_pred = None
            if not synthesized:
                try:
                    _stored_pred = nhl_db.get_prediction(conn, game["game_id"])
                except Exception:
                    _stored_pred = None
            _stored_frozen = bool(_stored_pred and _stored_pred.get("is_frozen"))
            _stored_source = (_stored_pred or {}).get("frozen_source")
            # Distinguir: pre-game congelado (bake/recovered_pre) vs live_reanalyze (no es "congelado" real)
            _is_pregame_frozen = _stored_frozen and _stored_source in ("bake", "recovered_pre", "recovered_snapshot")
            _is_live_reanalyze = _stored_frozen and _stored_source == "live_reanalyze"
            _frozen = _is_pregame_frozen
            # Recuperación retroactiva: solo para pre-game congelados reales
            _frozen_missing = False
            _frozen_reason = None
            _status_state_hl = str(game.get("status_state") or "").lower()
            _status_low_hl = str(game.get("status") or "").lower()
            _post_or_live_hl = (
                _status_state_hl in ("in", "post")
                or "progress" in _status_low_hl or "live" in _status_low_hl or "final" in _status_low_hl
            )
            if _post_or_live_hl:
                if _is_pregame_frozen:
                    # Usar picks pre-partido reales
                    try:
                        _fpicks_hl = (json.loads(_stored_pred.get("features_json") or "{}") or {}).get("two_picks") or []
                    except Exception:
                        _fpicks_hl = []
                    if not _fpicks_hl:
                        try:
                            _fpicks_hl = nhl_db.recovered_picks_for_game(conn, str(game["game_id"]))
                        except Exception:
                            _fpicks_hl = None
                    if _fpicks_hl:
                        analysis["two_picks"] = [
                            {**_p, "frozen": True} for _p in _fpicks_hl if isinstance(_p, dict)
                        ][:2]
                        _frozen = True
                    else:
                        analysis["two_picks"] = []
                        _frozen_missing = True
                        _frozen_reason = "Sin pick congelado pre-partido"
                elif _is_live_reanalyze:
                    # Live reanalyze: mostrar picks pero NO como congelados
                    _fpicks_hl = (json.loads(_stored_pred.get("features_json") or "{}") or {}).get("two_picks") or []
                    if _fpicks_hl:
                        analysis["two_picks"] = [
                            {**_p, "frozen": False, "frozen_source": "live_reanalyze", "informational": True}
                            for _p in _fpicks_hl if isinstance(_p, dict)
                        ][:2]
                        _frozen = False
                    else:
                        analysis["two_picks"] = []
                        _frozen_missing = True
                        _frozen_reason = "Sin pick congelado pre-partido"
                else:
                    analysis["two_picks"] = []
                    _frozen_missing = True
                    _frozen_reason = "Sin pick congelado pre-partido"
            analysis["two_picks"] = [
                {
                    **_p,
                    "frozen": _p.get("frozen", _frozen),
                    "frozen_source": _p.get("frozen_source") or ((_stored_pred or {}).get("frozen_source") or "bake" if _frozen else None),
                }
                for _p in (analysis.get("two_picks") or [])
                if isinstance(_p, dict)
            ]
            _market_labels = {
                "ml": "RESULTADO", "total": "TOTAL", "puck_line": "PUCK LINE",
                "tt_home": "TEAM TOTAL", "tt_away": "TEAM TOTAL",
            }
            _picks_enriched = []
            for _p in (analysis.get("two_picks") or []):
                _mkt = str(_p.get("market") or "")
                _label = str(_p.get("label") or "")
                _suffix = {"ml": " (ML 2 vías)", "total": " (Total)"}.get(_mkt, "")
                _p_frozen = bool(_p.get("frozen"))
                _p_source = _p.get("frozen_source")
                _p_informational = bool(_p.get("informational"))
                if _p_frozen and _p_source in ("bake", "recovered_pre", "recovered_snapshot"):
                    _p_status = "Congelado"
                elif _p_source == "live_reanalyze" or _p_informational:
                    _p_status = "En vivo · Modelo"
                else:
                    _p_status = "En análisis"
                _picks_enriched.append({
                    **_p,
                    "market_label": _market_labels.get(_mkt, _mkt.upper()),
                    "selection_label": f"{_label}{_suffix}" if _label else _label,
                    "prob_pct": round(float(_p.get("prob")) * 100.0, 1) if _p.get("prob") is not None else None,
                    "frozen": _p_frozen,
                    "status": _p_status,
                })
            if analysis.get("odds_stale"):
                for _p in _picks_enriched:
                    _p["frozen"] = False
                    _p["status"] = "Cuota vieja"
                for _p in analysis["two_picks"]:
                    _p["frozen"] = False
            # Liquidación NHL visible (Final: Ganado/Perdido/Push; si no, Pendiente).
            _is_final_hl2 = _status_state_hl == "post" or "final" in _status_low_hl
            for _p in (_picks_enriched + [pp for pp in (analysis.get("two_picks") or []) if isinstance(pp, dict)]):
                if _is_final_hl2 and game.get("home_score") is not None and game.get("away_score") is not None:
                    _res_hl = settle_nhl_pick(_p, int(game["home_score"]), int(game["away_score"]))
                    _p["settlement_status"] = {"hit": "won", "miss": "lost", "push": "push"}.get(_res_hl, "pending")
                    _p["result_label"] = {"hit": "Ganado", "miss": "Perdido", "push": "Push"}.get(_res_hl, "Pendiente")
                else:
                    _p.setdefault("settlement_status", "pending")
                    _p.setdefault("result_label", "Pendiente")
            status_raw = str(game.get("status") or "")
            status_low = status_raw.lower()
            game_injuries = [
                {
                    "team_abbr": str(r.get("team_abbr") or ""),
                    "player_name": str(r.get("player_name") or ""),
                    "name": str(r.get("player_name") or ""),
                    "status": str(r.get("status") or ""),
                    "position": str(r.get("position") or ""),
                    "is_goalie": bool(r.get("is_goalie")),
                }
                for r in (injuries_all or [])
                if str(r.get("team_abbr") or "").upper() in (home_abbr.upper(), away_abbr.upper())
            ]
            cards.append({
                "sport": "NHL",
                "game_id": str(game.get("game_id") or ""),
                "game_date": str(game.get("game_date") or date_str),
                "start_time": game.get("start_time"),
                "start_time_utc": game.get("start_time_utc"),
                "start_time_label": _nhl_start_label(
                    game.get("start_time_utc") or game.get("start_time")
                ),
                "settlement": {
                    **(analysis.get("settlement") or {}),
                    "total_includes_ot": True,
                    "ml_2way_includes_ot_so": True,
                    "ml_3way_regulation_only": True,
                },
                "frozen_missing": _frozen_missing,
                "frozen_reason": _frozen_reason,
                "game_date_local": (
                    _local_date_of(game.get("start_time_utc") or game.get("start_time")).isoformat()
                    if _local_date_of(game.get("start_time_utc") or game.get("start_time")) else str(game.get("game_date") or date_str)
                ),
                "metrics": analysis.get("metrics_home") or {},
                "metrics_home": analysis.get("metrics_home") or {},
                "metrics_away": analysis.get("metrics_away") or {},
                "metrics_source": analysis.get("metrics_source"),
                "lambda_before_goalie_home": analysis.get("lambda_before_goalie_home"),
                "lambda_before_goalie_away": analysis.get("lambda_before_goalie_away"),
                "goalie_delta_home": analysis.get("goalie_delta_home"),
                "goalie_delta_away": analysis.get("goalie_delta_away"),
                "odds_timestamp": _odds_ts,
                "odds_age_min": _odds_age,
                "odds_stale": bool(analysis.get("odds_stale")),
                "status": status_raw,
                "status_detail": str(game.get("status_detail") or ""),
                "is_live": ("progress" in status_low or "live" in status_low),
                "status_state": str(game.get("status_state") or ("in" if ("progress" in status_low or "live" in status_low) else "post" if status_low == "final" else "pre")),
                "status_detail": str(game.get("status_detail") or ""),
                "score_home": game.get("home_score"), "score_away": game.get("away_score"),
                "shots_home": game.get("shots_home"), "shots_away": game.get("shots_away"),
                "linescores_home": game.get("linescores_home") or [],
                "linescores_away": game.get("linescores_away") or [],
                "live_updated_at": datetime.now().astimezone().isoformat(timespec="minutes"),
                "home_abbr": home_abbr, "away_abbr": away_abbr,
                "home_name": str(game.get("home_name") or home_abbr),
                "venue": str(game.get("venue") or ""),
                "away_name": str(game.get("away_name") or away_abbr),
                "home_score": game.get("home_score"), "away_score": game.get("away_score"),
                "period": game.get("period"), "clock": game.get("clock"),
                "projection": analysis.get("projection") or {},
                "probabilities": {
                    k: probs.get(k) for k in (
                        "ml_home", "ml_away", "reg_home_win", "reg_draw", "reg_away_win",
                        "p_home_reg", "p_draw_reg", "p_away_reg", "p_home_2way", "p_away_2way",
                        "puck_home", "puck_away", "over", "under",
                        "over_60", "under_60", "over_full", "under_full",
                        "total_60", "total_full",
                        "home_tt_over", "home_tt_under", "away_tt_over", "away_tt_under",
                    )
                },
                "lines": probs.get("lines") or {},
                "odds": {
                    "ml_home": odds.get("ml:home"), "ml_away": odds.get("ml:away"),
                    "spread_home": odds.get("spread:home"), "spread_away": odds.get("spread:away"),
                    "total_over": odds.get("total:over"), "total_under": odds.get("total:under"),
                },
                "two_picks": analysis.get("two_picks") or [],
                "picks": _picks_enriched,
                "expected_goals": {
                    "lambda_home": (analysis.get("projection") or {}).get("exp_home_goals"),
                    "lambda_away": (analysis.get("projection") or {}).get("exp_away_goals"),
                },
                "prob_home": probs.get("ml_home"),
                "prob_away": probs.get("ml_away"),
                "prob_draw_reg": probs.get("reg_draw"),
                "home_logo_url": f"https://a.espncdn.com/i/teamlogos/nhl/500/{home_abbr.lower()}.png" if home_abbr else "",
                "away_logo_url": f"https://a.espncdn.com/i/teamlogos/nhl/500/{away_abbr.lower()}.png" if away_abbr else "",
                "markets": analysis.get("markets") or [],
                "has_edge": any(
                    m.get("ev_pct") is not None and float(m.get("ev_pct") or 0) > 0
                    for m in (analysis.get("markets") or [])
                ),
                "has_team_totals": any(
                    str(m.get("market") or "").startswith("tt_") and m.get("market_line")
                    for m in (analysis.get("markets") or [])
                ),
                "goalies": {"home": home_goalie_card, "away": away_goalie_card},
                "injuries": game_injuries,
            })

        legs = []
        for card in cards:
            for pick in (card.get("picks") or card.get("two_picks") or []):
                if pick.get("ev_pct") is not None and float(pick.get("ev_pct") or 0) > 0 and pick.get("odds"):
                    legs.append({
                        "game_id": card["game_id"],
                        "matchup": f"{card['away_abbr']} @ {card['home_abbr']}",
                        "market": pick.get("market"), "selection": pick.get("selection"),
                        "market_label": pick.get("market_label"),
                        "label": pick.get("selection_label") or pick.get("label"),
                        "prob": pick.get("prob"),
                        "odds": pick.get("odds"), "ev_pct": pick.get("ev_pct"),
                        "start_time_label": card.get("start_time_label"),
                        "sport": "NHL",
                    })
        legs.sort(key=lambda leg: float(leg.get("ev_pct") or 0), reverse=True)
        # Juegos distintos primero (sin correlación intra-partido); si no
        # alcanza para 3, se rellena con las siguientes y se avisa.
        parley3 = []
        _chosen_idx = set()
        _seen_games = set()
        for _idx, _leg in enumerate(legs):
            if _leg["game_id"] in _seen_games:
                continue
            _seen_games.add(_leg["game_id"])
            _chosen_idx.add(_idx)
            parley3.append(_leg)
            if len(parley3) == 3:
                break
        _correlated = False
        _parley_note = None
        if len(parley3) < 3:
            for _idx, _leg in enumerate(legs):
                if len(parley3) >= 3:
                    break
                if _idx in _chosen_idx:
                    continue
                _chosen_idx.add(_idx)
                parley3.append(_leg)
            if len({leg["game_id"] for leg in parley3}) < len(parley3):
                _correlated = True
                _parley_note = "Usa los 3 picks disponibles de la jornada"
        combined_odds = None
        combined_prob = None
        combined_ev_pct = None
        if len(parley3) == 3 and all(leg.get("odds") for leg in parley3):
            combined_odds = 1.0
            combined_prob = 1.0
            for leg in parley3:
                combined_odds *= float(leg["odds"])
                combined_prob *= float(leg.get("prob") or 0)
            combined_ev_pct = round((combined_prob * combined_odds - 1.0) * 100.0, 1)
        audit = {"n_predictions": 0, "n_settled": 0, "synthesized": synthesized}
        try:
            _row = conn.execute("SELECT COUNT(*) AS c FROM nhl_predictions").fetchone()
            audit["n_predictions"] = int(_row["c"]) if _row else 0
            _row = conn.execute(
                "SELECT COUNT(*) AS c FROM nhl_predictions p"
                " JOIN nhl_games g ON g.game_id = p.game_id WHERE g.status = 'Final'"
            ).fetchone()
            audit["n_settled"] = int(_row["c"]) if _row else 0
        except Exception:
            pass
        _top_candidates = []
        for _card in cards:
            for _pick in (_card.get("picks") or []):
                _top_candidates.append({
                    "game_id": _card["game_id"],
                    "matchup": f"{_card['away_abbr']} @ {_card['home_abbr']}",
                    "market": _pick.get("market"), "selection": _pick.get("selection"),
                    "market_label": _pick.get("market_label"),
                    "label": _pick.get("selection_label") or _pick.get("label"),
                    "prob": _pick.get("prob"), "prob_pct": _pick.get("prob_pct"),
                    "odds": _pick.get("odds"), "ev_pct": _pick.get("ev_pct"),
                    "odds_stale": bool(_pick.get("odds_stale") or _card.get("odds_stale")),
                    "start_time_label": _card.get("start_time_label"),
                    "sport": "NHL",
                })
        _with_ev = sorted(
            [c for c in _top_candidates if c.get("ev_pct") is not None and float(c["ev_pct"]) > 0],
            key=lambda c: float(c["ev_pct"]), reverse=True,
        )
        top_picks = (_with_ev or sorted(
            _top_candidates, key=lambda c: float(c.get("prob") or 0), reverse=True))[:3]
        from tzutil import local_today as _tz_today

        return {
            "sport": "NHL",
            "date": date_str,
            "today_local": _tz_today().isoformat(),
            "games": cards,
            "top_picks": top_picks,
            "audit": audit,
            "parley_3": {
                "legs": parley3, "combined_odds": combined_odds,
                "combined_prob": combined_prob, "combined_ev_pct": combined_ev_pct,
                "correlated": _correlated, "note": _parley_note,
                "count": len(parley3),
            },
            "synthesized": synthesized,
            "read_only": READ_ONLY,
        }
    finally:
        try:
            conn.close()
        except Exception:
            pass


_NHL_STATE_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def _nhl_cache_ttl() -> int:
    try:
        return max(int(os.environ.get("MAVERICKS_NHL_CACHE_TTL") or 180), 0)
    except (TypeError, ValueError):
        return 180


def get_nhl_state(query: Dict[str, Any], connector: Any = None) -> Dict[str, Any]:
    """Estado NHL para /api/state?sport=NHL (nunca vacío si ESPN responde).

    Lee nhl_db (slim en READ_ONLY) si tiene juegos de la fecha; si no
    hay filas (primer deploy sin nhl_slim horneada), sintetiza en
    memoria desde ESPN con el conector secuencial. Caché TTL en memoria
    (180s, clave fecha+BD+mtime; `fresh=1` la salta) para no repetir
    ~35 peticiones secuenciales en cada visita. Un GET nunca escribe."""
    import copy as _copy

    from tzutil import local_today as _tz_local_today

    raw_date = (query.get("date") or [None])[0]
    date_str = _valid_date(raw_date, _tz_local_today()).isoformat()
    use_cache = connector is None
    cache_key = ""
    if use_cache:
        import nhl_db

        _path = nhl_db.resolve_db_path()
        try:
            _mtime = _path.stat().st_mtime if _path.exists() else 0.0
        except OSError:
            _mtime = 0.0
        cache_key = f"{date_str}|{_path}|{_mtime}"
        fresh = str((query.get("fresh") or [""])[0]).lower() in ("1", "true", "yes")
        if not fresh:
            hit = _NHL_STATE_CACHE.get(cache_key)
            if hit is not None and time.monotonic() < hit[0]:
                return _copy.deepcopy(hit[1])
    payload = _get_nhl_state_uncached(query, connector, date_str)
    if use_cache:
        if len(_NHL_STATE_CACHE) > 32:
            _NHL_STATE_CACHE.clear()
        # Con juegos en vivo el TTL baja a 25s para refrescar marcadores.
        _ttl = 25 if any(g.get("is_live") for g in (payload.get("games") or [])) else _nhl_cache_ttl()
        _NHL_STATE_CACHE[cache_key] = (
            time.monotonic() + _ttl,
            _copy.deepcopy(payload),
        )
    return payload


def _admin_reanalyze_authorized(headers: Any) -> Tuple[bool, int, str]:
    """Token admin para re-análisis privado (nunca expuesto en la UI pública)."""
    import hmac

    expected = os.environ.get("MAVERICKS_ADMIN_TOKEN") or os.environ.get("MAVERICKS_SYNC_TOKEN") or ""
    if not expected:
        return False, 403, "Re-análisis admin deshabilitado: configura MAVERICKS_ADMIN_TOKEN."
    provided = ""
    try:
        provided = headers.get("X-Admin-Token") or headers.get("X-Sync-Token") or ""
    except Exception:
        provided = ""
    if not hmac.compare_digest(str(provided), expected):
        return False, 401, "Token admin inválido."
    return True, 200, ""


def _admin_reanalyze_payload(body: Dict[str, Any], headers: Any) -> Tuple[int, Dict[str, Any]]:
    """Re-análisis privado (dueño): recalcula picks `pre` (o `in` con
    include_live), registra diff/auditoría y persiste solo si no es
    READ_ONLY; en READ_ONLY devuelve el resultado sin escribir."""
    ok, code, reason_err = _admin_reanalyze_authorized(headers)
    if not ok:
        return code, {"error": reason_err}
    from run_engine import _append_reanalyze_audit, _reanalyze_diff

    sport = str(body.get("sport") or "nba").strip().lower()
    date_str = str(body.get("date") or "")[:10]
    try:
        _d0 = date.fromisoformat(date_str)
    except ValueError:
        from tzutil import local_today as _tz_today_admin

        _d0 = _tz_today_admin()
        date_str = _d0.isoformat()
    include_live = bool(body.get("include_live"))
    reason_text = str(body.get("reason") or "")
    games_out: list = []
    all_changes: list = []

    def _eligible(status: Any) -> bool:
        st = str(status or "").lower()
        if st in ("scheduled", "pre", "pregame"):
            return True
        return include_live and ("progress" in st or st == "live")

    if sport == "nba":
        db = Database(DB_PATH)
        if not READ_ONLY:
            from data_connectors import DataConnector

            DataConnector(db).refresh_scores(
                start_date=(_d0 - timedelta(days=2)).isoformat(), days=5)
        prev_by_id = {
            g["game_id"]: (g.get("two_picks") or [])
            for g in get_games_for_date(db, date_str)
        }
        ro_adapter = Database.readonly_adapter(DB_PATH) if READ_ONLY else None
        for game in db.get_games(date_str, days=1):
            if not _eligible(game.get("status")):
                continue
            gid = str(game["game_id"])
            prev = prev_by_id.get(gid, [])
            analysis = analyze_game(db, game, ro_adapter=ro_adapter)
            new_picks = analysis.get("two_picks") or []
            diff = _reanalyze_diff(prev, new_picks)
            if diff and not READ_ONLY:
                _append_reanalyze_audit({
                    "sport": "nba", "game_id": gid, "date": date_str,
                    "reason": reason_text, "previous": prev, "new": new_picks, "changes": diff,
                })
            games_out.append({"game_id": gid, "previous": prev, "new": new_picks, "changes": diff})
            all_changes += [{**c, "game_id": gid} for c in diff]
    elif sport == "nhl":
        prev_by_id = {
            g["game_id"]: (g.get("two_picks") or [])
            for g in (get_nhl_state({"date": [date_str]}).get("games") or [])
        }
        if not READ_ONLY:
            import run_engine as _re_mod

            _re_mod.run_nhl_engine(date_str, export_slim=False, reanalyze=True,
                                   include_live=include_live, reason=reason_text)
        new_state = get_nhl_state({"date": [date_str], "fresh": ["1"]})
        for g in new_state.get("games") or []:
            if not _eligible(g.get("status")):
                continue
            gid = str(g["game_id"])
            prev = prev_by_id.get(gid, [])
            new_picks = g.get("two_picks") or []
            diff = _reanalyze_diff(prev, new_picks)
            games_out.append({"game_id": gid, "previous": prev, "new": new_picks, "changes": diff})
            all_changes += [{**c, "game_id": gid} for c in diff]
    else:
        return 400, {"error": "sport debe ser 'nba' o 'nhl'."}
    persisted = not READ_ONLY
    return 200, {
        "sport": sport, "date": date_str, "include_live": include_live,
        "reason": reason_text, "persisted": persisted,
        "note": None if persisted else "READ_ONLY: hornear (run_engine --slim) para persistir el re-análisis.",
        "games": games_out, "changes": all_changes,
    }


def _nhl_sync_authorized(query: Dict[str, Any], headers: Any) -> Tuple[bool, str]:
    """Autorización de /api/nhl/sync: exige MAVERICKS_SYNC_TOKEN.

    Sin token configurado la sincronización queda deshabilitada (no se
    expone públicamente). Acepta header X-Sync-Token o ?token=."""
    import hmac

    expected = os.environ.get("MAVERICKS_SYNC_TOKEN") or ""
    if not expected:
        return False, "Sincronización NHL deshabilitada: configura MAVERICKS_SYNC_TOKEN."
    provided = ""
    try:
        provided = headers.get("X-Sync-Token") or ""
    except Exception:
        provided = ""
    if not provided:
        provided = str((query.get("token") or [None])[0] or "")
    if hmac.compare_digest(str(provided), expected):
        return True, ""
    return False, "Token de sincronización inválido."


class Dashboard:
    def __init__(self) -> None:
        self.db = Database(DB_PATH)
        self.connector = DataConnector(self.db)
        self._refresh_lock = threading.Lock()
        self._refreshing = False
        self._last_attempt = 0.0
        self._refresh_result: Dict[str, Any] = {}
        self._refresh_error: Optional[str] = None
        self._live_cache: Dict[str, Dict[str, Any]] = {}
        self._live_cache_at = 0.0

    def _live_overlay(self, days: List[str]) -> Dict[str, Dict[str, Any]]:
        """Overlay de resultados EN VIVO/lectura (ESPN/NBA scoreboard) sin escribir
        la BD: respeta el modo solo lectura y la inmutabilidad de snapshots.
        Cacheado ~15 s. Prueba varias fuentes públicas ante bloqueos (403)."""
        now = time.time()
        if self._live_cache and (now - self._live_cache_at) < 15:
            return self._live_cache
        overlay: Dict[str, Dict[str, Any]] = {}
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
            "Referer": "https://www.espn.com/",
            "Accept": "application/json, text/plain, */*",
        }
        # 1) ESPN (dos hosts) por día solicitado.
        for day in days:
            compact = day.replace("-", "")
            for host, src in (
                (ESPN, "espn_live"),
                ("https://site.web.api.espn.com/apis/site/v2/sports/basketball/nba", "espnweb_live"),
            ):
                url = f"{host}/scoreboard?{urlencode({'dates': compact})}"
                try:
                    payload = fetch_json_backoff(
                        url, headers=headers, timeout=8.0, max_attempts=2, source=src
                    )
                except Exception as exc:
                    LOG.debug("Live overlay %s no disponible (%s): %s", src, day, exc)
                    payload = None
                if not payload:
                    continue
                for event in (payload.get("events") or []):
                    try:
                        game, _ = _parse_espn_event(event, day)
                    except Exception:
                        continue
                    gid = str(game.get("game_id") or "")
                    if gid:
                        overlay[gid] = game
                if overlay:
                    break
            if overlay:
                break
        # 2) NBA CDN (scoreboard de hoy) como respaldo.
        if not overlay:
            try:
                payload = fetch_json_backoff(
                    NBA_SCOREBOARD, headers=headers, timeout=8.0, max_attempts=2, source="nba_live"
                )
            except Exception as exc:
                LOG.debug("Live overlay nba_live no disponible: %s", exc)
                payload = None
            if payload:
                today = local_today().isoformat()
                for game in _parse_nba_scoreboard(payload, today):
                    gid = str(game.get("game_id") or "")
                    if gid:
                        overlay[gid] = game
        self._live_cache = overlay
        self._live_cache_at = now
        if overlay:
            LOG.info("Live overlay activo: %d partidos", len(overlay))
        return overlay

    def request_refresh(self, force: bool = False) -> bool:
        with self._refresh_lock:
            if self._refreshing:
                return False
            # Incluye ayer (juegos nocturnos aún en curso) además de hoy.
            today_local = local_today()
            live_games = self.db.get_games(
                (today_local - timedelta(days=1)).isoformat(), days=2
            )
            live = any(str(game.get("status") or "").lower() == "in progress"
                       for game in live_games)
            minimum = 0 if force else LIVE_REFRESH_SECONDS if live else SCHEDULE_REFRESH_SECONDS
            if time.monotonic() - self._last_attempt < minimum:
                return False
            self._refreshing = True
            self._last_attempt = time.monotonic()
        thread = threading.Thread(target=self._refresh_worker, daemon=True)
        thread.start()
        return True

    def _refresh_worker(self) -> None:
        # Cubre ayer + hoy + próximos días para liquidar finales recientes.
        today_local = local_today()
        start = (today_local - timedelta(days=1)).isoformat()
        before = {
            game["game_id"]: str(game.get("status") or "").lower()
            for game in self.db.get_games(start, days=8)
        }
        try:
            self._refresh_result = self.connector.refresh_scores(start, days=8)
            # Cierre automático de programados (CLV) sin tocar live/final.
            try:
                self.db.capture_closing_for_scheduled()
            except Exception as exc:
                LOG.debug("capture_closing falló: %s", exc)

            # Capturar Top 3 diario si aún no existe para hoy (se dispara en la primera actualización del día)
            today_iso = today_local.isoformat()
            # Persistir la predicción de los programados de hoy si falta: la
            # portada (get_games_for_date) solo muestra picks con fila en
            # predictions, y el análisis RO de /api/state no la guarda
            # (upsert_prediction es no-op en el adaptador read-only).
            if not READ_ONLY:
                for _g in self.db.get_games(today_iso, days=1):
                    if str(_g.get("status") or "").lower() not in ("scheduled", "pre", "pregame"):
                        continue
                    if self.db.get_prediction(str(_g["game_id"])):
                        continue
                    try:
                        analyze_game(self.db, _g)
                    except Exception as exc:
                        LOG.debug("No se pudo persistir predicción de %s: %s", _g.get("game_id"), exc)
            if not self.db.get_daily_top3(today_iso):
                # Calcular Top 3 de juegos programados de hoy
                today_games = [g for g in self.db.get_games(today_iso, days=1)
                               if str(g.get("status") or "").lower() in ("scheduled", "pre", "pregame")]
                if today_games:
                    ro = _get_ro_adapter()
                    top3_picks = []
                    for game in today_games:
                        analysis = _cached_analyze(self.db, game, ro_adapter=ro)
                        for mkt in analysis.get("markets", []):
                            if mkt.get("ev_pct") is not None and mkt.get("ev_pct", 0) > 0:
                                top3_picks.append({
                                    "game_id": game["game_id"],
                                    "matchup": f"{game['away_abbr']} @ {game['home_abbr']}",
                                    "market": mkt.get("market"),
                                    "selection": mkt.get("selection"),
                                    "label": mkt.get("label"),
                                    "prob": mkt.get("prob"),
                                    "odds": mkt.get("odds"),
                                    "ev_pct": mkt.get("ev_pct"),
                                    "line": mkt.get("line"),
                                })
                    # Ordenar por EV y tomar top 3 (uno por partido)
                    top3_picks.sort(key=lambda x: x.get("ev_pct", 0), reverse=True)
                    seen_games = set()
                    final_top3 = []
                    for pick in top3_picks:
                        if pick["game_id"] not in seen_games:
                            seen_games.add(pick["game_id"])
                            final_top3.append(pick)
                        if len(final_top3) >= 3:
                            break
                    if final_top3:
                        self.db.save_daily_top3(today_iso, final_top3)
                        LOG.info("Top 3 diario guardado para %s: %d picks", today_iso, len(final_top3))

                    # Capturar Parley diario (3 y 6 picks) si aún no existe para hoy
                    if not self.db.get_daily_parlay(today_iso):
                        # Generar Parley de 3 (top 3 picks con más valor del día)
                        parley_3 = final_top3[:3] if len(final_top3) >= 3 else final_top3
                        
                        # Generar Parley soñador de 6 (top 6 picks con más valor, máx 2 por partido: Total + mejor Lado)
                        parley_6 = []
                        if final_top3:
                            # Reusar la lógica de renderDreamParley pero tomar hasta 6
                            cands = []
                            for game in today_games:
                                analysis = _cached_analyze(self.db, game, ro_adapter=ro)
                                for mkt in analysis.get("markets", []):
                                    if mkt.get("ev_pct") is not None and mkt.get("ev_pct", 0) > 0:
                                        cands.append({ "ev": mkt.get("ev_pct", 0), "g": game, "r": mkt })
                            cands.sort(key=lambda x: x["ev"], reverse=True)
                            seen_slots = set()
                            for c in cands:
                                g = c["g"]
                                mkt = c["r"]
                                market = mkt.get("market")
                                if market == "total":
                                    slot = "total"
                                elif market in ("spread", "ml"):
                                    slot = "side"
                                elif market in ("tt_home", "tt_away"):
                                    slot = f"tt:{mkt.get('selection')}"
                                else:
                                    continue
                                slot_key = (g["game_id"], slot)
                                if slot_key in seen_slots:
                                    continue
                                seen_slots.add(slot_key)
                                parley_6.append({
                                    "game_id": g["game_id"],
                                    "matchup": f"{g['away_abbr']} @ {g['home_abbr']}",
                                    "market": mkt.get("market"),
                                    "selection": mkt.get("selection"),
                                    "label": mkt.get("label"),
                                    "prob": mkt.get("prob"),
                                    "odds": mkt.get("odds"),
                                    "ev_pct": mkt.get("ev_pct"),
                                    "line": mkt.get("line"),
                                })
                                if len(parley_6) >= 6:
                                    break
                            if len(parley_6) > 6:
                                parley_6 = parley_6[:6]
                            self.db.save_daily_parlay(today_iso, parley_3, parley_6)
                            LOG.info("Parley diario guardado para %s: 3=%d, 6=%d", today_iso, len(parley_3), len(parley_6))

            finalized = [
                game for game in self.db.get_games(start, days=8)
                if str(game.get("status") or "").lower() == "final"
                and before.get(game["game_id"]) != "final"
            ]
            final_predictions_pending = [
                prediction for prediction in self.db.get_unsettled_predictions()
                if str(prediction.get("status") or "").lower() == "final"
                and prediction.get("home_score") is not None
                and prediction.get("away_score") is not None
            ]
            if finalized or final_predictions_pending:
                self._refresh_result["postgame"] = close_and_learn(
                    self.db, connector=self.connector, auto_calibrate=True
                )
            # Save sync metadata
            self.db.set_meta("last_live_sync", self._refresh_result.get("last_sync"))
            self.db.set_meta("last_live_sources", self._refresh_result.get("sources", []))
            self._refresh_error = self._refresh_result.get("error")
        except Exception as exc:
            self._refresh_error = f"{type(exc).__name__}: {exc}"
            LOG.exception("Falló la actualización de datos públicos")
        finally:
            with self._refresh_lock:
                self._refreshing = False

    def state(self, query: Dict[str, List[str]]) -> Dict[str, Any]:
        today = local_today()
        start = _valid_date(_first(query, "date"), today)
        days = max(1, min(14, _to_int(_first(query, "days"), 1)))
        cache_key = f"{start.isoformat()}:{days}:{_first(query, 'game_id') or ''}"
        cached = _get_state_cache(cache_key)
        if cached is not None:
            return cached

        self.request_refresh()
        games = self.db.get_games(start.isoformat(), days=days)
        # Overlay en vivo (solo lectura): actualiza marcador/estado sin tocar la
        # BD para ver resultados en directo y liquidar picks de juegos que
        # terminaron después del snapshot horneado.
        overlay = self._live_overlay(
            [(start + timedelta(days=i)).isoformat() for i in range(days)]
        )
        if overlay:
            merged: List[Dict[str, Any]] = []
            for game in games:
                live = overlay.get(str(game.get("game_id")))
                if live:
                    game = {
                        **game,
                        "status": live.get("status") or game.get("status"),
                        "status_detail": live.get("status_detail") or game.get("status_detail"),
                        "home_score": live.get("home_score") if live.get("home_score") is not None else game.get("home_score"),
                        "away_score": live.get("away_score") if live.get("away_score") is not None else game.get("away_score"),
                        "period": live.get("period") if live.get("period") is not None else game.get("period"),
                        "clock": live.get("clock") or game.get("clock"),
                        "live_summary": live.get("live_summary") or game.get("live_summary"),
                    }
                merged.append(game)
            games = merged
        games = _dedupe_games(games)
        selected_id = _first(query, "game_id")
        selected = next((game for game in games if game["game_id"] == selected_id), None)
        if selected is None and games:
            selected = games[0]
        analyses: Dict[str, Dict[str, Any]] = {}
        cards = []
        ro = _get_ro_adapter()
        for game in games:
            analysis = _cached_analyze(self.db, game, ro_adapter=ro)
            analyses[str(game["game_id"])] = analysis
            prediction = self.db.get_prediction(str(game["game_id"]))
            cards.append(_game_card(game, analysis, prediction))
        detail = None
        if selected:
            analysis = analyses[str(selected["game_id"])]
            detail = _game_detail(
                selected, analysis, self.db.get_prediction(str(selected["game_id"]))
            )
        report: Dict[str, Any]
        try:
            report = performance_report(self.db)
        except Exception as exc:
            LOG.exception("No se pudo generar el reporte de rendimiento")
            report = {"error": f"{type(exc).__name__}: {exc}"}
        # Resumen del día (programados/en vivo/final, cierres, +EV, alta confianza)
        day_summary = {
            "scheduled": sum(1 for c in cards if str(c.get("status") or "").lower() in ("scheduled", "pre", "pregame", "")),
            "live": sum(1 for c in cards if "progress" in str(c.get("status") or "").lower() or str(c.get("status") or "").lower() == "live"),
            "final": sum(1 for c in cards if "final" in str(c.get("status") or "").lower()),
            "closing": sum(1 for c in cards if c.get("has_closing")),
            "ev": sum(1 for c in cards if c.get("best_ev") is not None and float(c.get("best_ev") or 0) > 5),
            "high_conf": sum(1 for c in cards if (c.get("home_win_prob") or 0) >= 0.65 or (c.get("home_win_prob") or 1) <= 0.35),
            "total": len(cards),
        }
        live_games = [
            {
                "game_id": c.get("game_id"),
                "away_abbr": c.get("away") or c.get("away_abbr"),
                "home_abbr": c.get("home") or c.get("home_abbr"),
                "away_score": c.get("away_score"),
                "home_score": c.get("home_score"),
                "period": c.get("period"),
                "clock": c.get("clock"),
                "status": c.get("status"),
            }
            for c in cards
            if str(c.get("status") or "").lower() in ("live", "in_progress", "in progress", "progress")
        ]
        return {
            "app_name": APP_NAME,
            "date": start.isoformat(),
            "days": days,
            "games": cards,
            "live_games": live_games,
            "selected": detail,
            "day_summary": day_summary,
            "read_only": READ_ONLY,
            "data": {
                "refreshing": self._refreshing,
                "last_sync": self.db.get_meta("last_live_sync"),
                "sources": self.db.get_meta("last_live_sources", []),
                "error": self._refresh_error or self.db.get_meta("last_live_error"),
            },
            "performance": _json_safe(report),
            "daily_learning": _json_safe(
                self.get_daily_learning(start.isoformat(), overlay=overlay)
            ),
            "learning_insights": _json_safe(self.get_learning_insights(12)),
            "parlays": _json_safe(self.db.get_parlays(20)),
            "weights": _json_safe(self.db.get_active_weights()),
            "training_samples": self.db.count_training_samples(),
            "daily_top3": _json_safe(self.db.get_daily_top3(start.isoformat())),
            "daily_parlay": _json_safe(self.db.get_daily_parlay(start.isoformat())),
        }

    def save_injury(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Guarda un ajuste manual del impacto de una baja y lo deja como último dato."""
        game_id = str(body.get("game_id") or "")
        game = self.db.get_game(game_id)
        if not game:
            raise ValueError("Partido inexistente o ya no disponible.")
        team = normalize_abbr(body.get("team_abbr"))
        allowed_teams = {
            normalize_abbr(game["home_abbr"]),
            normalize_abbr(game["away_abbr"]),
        }
        if team not in allowed_teams:
            raise ValueError("El equipo no pertenece a este partido.")
        name = str(body.get("player_name") or "").strip()
        if not name:
            raise ValueError("Indica el nombre del jugador.")
        player_context: Dict[str, Any] = {}
        for item in self.db.get_latest_injuries(game_id):
            same_team = normalize_abbr(item.get("team_abbr")) == team
            same_name = str(item.get("player_name") or "").strip().lower() == name.lower()
            if same_team and same_name:
                name = str(item.get("player_name") or name).strip()
                player_context = item.get("player_context") or {}
                break
        impact = _optional_float(body.get("impact_pts"))
        if impact is None:
            raise ValueError("Indica el impacto estimado en puntos.")
        if impact < 0 or impact > 40:
            raise ValueError("El impacto debe estar entre 0 y 40 puntos.")
        status = str(body.get("status") or "out").strip().lower()
        if status not in {
            "out", "doubtful", "questionable", "day-to-day", "probable", "available"
        }:
            raise ValueError("Estado de disponibilidad no permitido.")
        reason = str(body.get("reason") or "").strip() or "Ajuste manual de impacto"
        record = {
            "game_id": game_id,
            "team_abbr": team,
            "player_name": name,
            "status": status,
            "impact_pts": impact,
            "off_impact_pts": round(impact * 0.72, 2),
            "def_impact_pts": round(impact * 0.28, 2),
            "reason": reason,
            "source": "manual",
            "manual": True,
            "is_key_player": bool(impact > 0),
            "player_context": player_context,
        }
        saved = self.db.save_injury_snapshot(
            [record], game_id=game_id, source="manual"
        )
        return {
            "saved": len(saved),
            "team_abbr": team,
            "player_name": name,
            "impact_pts": impact,
        }

    def calculate_parlay(self, body: Dict[str, Any]) -> Dict[str, Any]:
        legs = body.get("legs") or []
        if not isinstance(legs, list):
            raise ValueError("Las selecciones del parley deben ser una lista.")
        for leg in legs:
            if not isinstance(leg, dict) or leg.get("market") not in {
                "ml", "spread", "total", "tt_home", "tt_away"
            }:
                raise ValueError("El parley solo admite mercados de equipo.")
        stake = max(0.0, _to_float(body.get("stake"), 10.0))
        result = parlay_metrics(legs, stake=stake)
        if body.get("save") and result.get("ok"):
            self.db.save_parlay(
                result["legs"], float(result["combined_odds"]), float(result["prob"]),
                float(result["ev"]), stake, notes="Guardado desde MAVERICKS",
            )
        return _json_safe(result)

    def explain_pick(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Explica con IA local (Ollama) por qué el pick calculado tiene valor."""
        game_id = str(body.get("game_id") or "")
        game = self.db.get_game(game_id)
        if not game:
            raise ValueError("Partido inexistente o ya no disponible.")
        pick_key = body.get("pick_key")
        pick_key = str(pick_key) if pick_key not in (None, "") else None
        force_refresh = bool(body.get("force_refresh"))
        analysis = analyze_game(self.db, game)
        return _json_safe(explain_pick_value(game, analysis, pick_key, db=self.db, force_refresh=force_refresh))

    def capture_closing(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Registra/actualiza el cierre de partidos programados (no toca live/final)."""
        return _json_safe(self.db.capture_closing_for_scheduled())

    def live_details(self, game_id: str) -> Dict[str, Any]:
        """Detalles en vivo (ESPN): cuarto/reloj, líderes, última jugada, box.
        Solo contexto; no modifica cuotas ni picks (respeta congelamiento)."""
        if not game_id:
            return {}
        try:
            return _json_safe(LiveConnector().summary(str(game_id)))
        except Exception as exc:
            return {"error": f"{type(exc).__name__}: {exc}"}

    def _with_live_finals(
        self,
        game_date: str,
        settled: List[Dict[str, Any]],
        overlay: Optional[Dict[str, Dict[str, Any]]],
    ) -> List[Dict[str, Any]]:
        """Añade a `settled` los partidos FINALIZADOS (vía overlay en vivo o BD)
        que aún no estaban liquidados, con su marcador real, para que Aprendizaje
        muestre los picks de ayer sin esperar a rehornear el snapshot."""
        seen = {str(p.get("game_id")) for p in settled}
        for game in self.db.get_games(game_date, days=1):
            gid = str(game.get("game_id"))
            if gid in seen:
                continue
            live = (overlay or {}).get(gid)
            status = (live or {}).get("status") or game.get("status")
            if str(status or "").lower() != "final":
                continue
            home_score = live.get("home_score") if live and live.get("home_score") is not None else game.get("home_score")
            away_score = live.get("away_score") if live and live.get("away_score") is not None else game.get("away_score")
            if home_score is None or away_score is None:
                continue
            pred = self.db.get_prediction(gid)
            if not pred:
                continue
            merged = dict(pred)
            merged["actual_home_score"] = home_score
            merged["actual_away_score"] = away_score
            merged["home_abbr"] = (live or {}).get("home_abbr") or game.get("home_abbr") or merged.get("home_abbr")
            merged["away_abbr"] = (live or {}).get("away_abbr") or game.get("away_abbr") or merged.get("away_abbr")
            settled.append(merged)
            seen.add(gid)
        return settled

    def get_daily_learning(
        self,
        game_date: Optional[str] = None,
        overlay: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Get learning summary for a specific date (defaults to yesterday)."""
        if game_date is None:
            game_date = (local_today() - timedelta(days=1)).isoformat()
        if overlay is None:
            overlay = self._live_overlay([game_date])

        settled = list(self.db.get_settled_predictions_for_date(game_date) or [])
        settled = self._with_live_finals(game_date, settled, overlay)
        if not settled:
            # Sin liquidados en la fecha pedida (p. ej. hoy aún sin finalizar):
            # usar el último día con partidos liquidados como respaldo.
            row = self.db.query_one(
                "SELECT MAX(g.game_date) d FROM predictions p "
                "JOIN games g ON g.game_id=p.game_id WHERE p.settled=1"
            )
            last_date = row.get("d") if row else None
            if last_date and last_date != game_date:
                game_date = last_date
                overlay = self._live_overlay([game_date])
                settled = list(self.db.get_settled_predictions_for_date(game_date) or [])
                settled = self._with_live_finals(game_date, settled, overlay)
        if not settled:
            return {
                "date": game_date,
                "has_data": False,
                "message": f"No hay partidos liquidados para {game_date}.",
            }
        
        # Calculate summary stats
        total = len(settled)
        ml_hits = sum(1 for p in settled if p.get("res_ml") == 1)
        ml_misses = sum(1 for p in settled if p.get("res_ml") == 0)
        spread_hits = sum(1 for p in settled if p.get("res_spread") == 1)
        spread_misses = sum(1 for p in settled if p.get("res_spread") == 0)
        total_hits = sum(1 for p in settled if p.get("res_total") == 1)
        total_misses = sum(1 for p in settled if p.get("res_total") == 0)
        tt_hits = sum(1 for p in settled if p.get("res_home_tt") == 1 or p.get("res_away_tt") == 1)
        tt_misses = sum(1 for p in settled if p.get("res_home_tt") == 0 or p.get("res_away_tt") == 0)
        
        # Calculate Brier score average
        brier_scores = [p.get("brier_ml") for p in settled if p.get("brier_ml") is not None]
        avg_brier = round(sum(brier_scores) / len(brier_scores), 4) if brier_scores else None
        
        # Calculate average margin/total errors
        margin_errors = [p.get("err_margin") for p in settled if p.get("err_margin") is not None]
        total_errors = [p.get("err_total") for p in settled if p.get("err_total") is not None]
        avg_margin_err = round(sum(abs(e) for e in margin_errors) / len(margin_errors), 2) if margin_errors else None
        avg_total_err = round(sum(abs(e) for e in total_errors) / len(total_errors), 2) if total_errors else None
        
        # Get model version used
        model_version = settled[0].get("model_version") if settled else None
        
        # Game details
        games_detail = []
        picks_hits = 0
        picks_evaluated = 0
        for p in settled:
            home_abbr = p.get("home_abbr", "").upper() if p.get("home_abbr") else "LOCAL"
            away_abbr = p.get("away_abbr", "").upper() if p.get("away_abbr") else "VISITANTE"
            has_spread = p.get("spread_line") is not None
            has_total = p.get("total_line") is not None
            p_eff = effective_prediction_lines(self.db, p)
            has_spread = p_eff.get("spread_line") is not None
            has_total = p_eff.get("total_line") is not None
            _active_w = None
            try:
                _active_w = self.db.get_active_weights() or None
            except Exception:
                _active_w = None
            two_picks = two_picks_from_prediction(p_eff, home_abbr, away_abbr, weights=_active_w)
            evaluated_picks = [x for x in two_picks if x.get("result") in ("hit", "miss", "push")]
            game_hits = sum(1 for x in evaluated_picks if x.get("result") == "hit")
            picks_hits += game_hits
            picks_evaluated += len(evaluated_picks)
            games_detail.append({
                "game_id": p.get("game_id"),
                "matchup": f"{away_abbr} @ {home_abbr}",
                "score": f"{p.get('actual_away_score')}–{p.get('actual_home_score')}",
                "margin": p.get("actual_margin"),
                "total": p.get("actual_total"),
                "predicted_margin": p.get("exp_margin"),
                "predicted_total": p.get("exp_total"),
                "margin_error": p.get("err_margin"),
                "total_error": p.get("err_total"),
                "ml_result": "hit" if p.get("res_ml") == 1 else ("miss" if p.get("res_ml") == 0 else "push"),
                "spread_result": ("hit" if p.get("res_spread") == 1 else 
                                  ("miss" if p.get("res_spread") == 0 else 
                                   ("push" if has_spread else "not_evaluated"))),
                "total_result": ("hit" if p.get("res_total") == 1 else 
                                 ("miss" if p.get("res_total") == 0 else 
                                  ("push" if has_total else "not_evaluated"))),
                "brier_ml": p.get("brier_ml"),
                "picks": two_picks,
                "hits": game_hits,
                "evaluated": len(evaluated_picks),
            })
        
        return {
            "date": game_date,
            "has_data": True,
            "model_version": model_version,
            "summary": {
                "total_games": total,
                "ml": {"hits": ml_hits, "misses": ml_misses, "accuracy": round(ml_hits / (ml_hits + ml_misses), 3) if (ml_hits + ml_misses) > 0 else 0},
                "spread": {"hits": spread_hits, "misses": spread_misses, "accuracy": round(spread_hits / (spread_hits + spread_misses), 3) if (spread_hits + spread_misses) > 0 else 0},
                "total": {"hits": total_hits, "misses": total_misses, "accuracy": round(total_hits / (total_hits + total_misses), 3) if (total_hits + total_misses) > 0 else 0},
                "team_totals": {"hits": tt_hits, "misses": tt_misses, "accuracy": round(tt_hits / (tt_hits + tt_misses), 3) if (tt_hits + tt_misses) > 0 else 0},
                "picks": {
                    "hits": picks_hits,
                    "evaluated": picks_evaluated,
                    "accuracy": round(picks_hits / picks_evaluated, 3) if picks_evaluated > 0 else 0,
                },
                "avg_brier": avg_brier,
                "avg_margin_error": avg_margin_err,
                "avg_total_error": avg_total_err,
            },
            "games": games_detail,
        }

    def get_parlays_history(self, game_date: Optional[str] = None) -> Dict[str, Any]:
        """Get parlays for a specific date with leg evaluation."""
        if game_date is None:
            game_date = (local_today() - timedelta(days=1)).isoformat()
        
        parlays = self.db.get_parlays_by_date(game_date)
        
        evaluated_parlays = []
        for parlay in parlays:
            evaluation = self.db.evaluate_parlay_legs(parlay.get("id"))
            if "error" not in evaluation:
                evaluated_parlays.append(evaluation)
        
        return {
            "date": game_date,
            "has_data": len(evaluated_parlays) > 0,
            "parlays": evaluated_parlays,
        }

    def get_learning_insights(self, limit: int = 12) -> Dict[str, Any]:
        """Get model learning insights from recent failures."""
        from training_engine import learning_insights
        try:
            insights = learning_insights(self.db, limit=limit)
            return _json_safe(insights)
        except Exception as exc:
            LOG.exception("No se pudo generar insights de aprendizaje")
            return {"error": f"{type(exc).__name__}: {exc}", "lessons": [], "patterns": []}

    def get_pick_performance(self, days: int = 30, market: Optional[str] = None) -> Dict[str, Any]:
        """Get pick performance history across all markets from 2026-11-25 onwards."""
        # Fixed start date: 2026-11-25 (yesterday)
        cutoff = "2026-11-25"
        
        # Get settled predictions from the last N days (join with games for date)
        rows = self.db.query("""
            SELECT p.*, g.game_date 
            FROM predictions p 
            JOIN games g ON g.game_id = p.game_id
            WHERE p.settled = 1 AND g.game_date >= ?
            ORDER BY g.game_date DESC, p.game_id
        """, (cutoff,))
        
        if not rows:
            return {
                "days": days,
                "has_data": False,
                "message": f"No hay picks liquidados en los últimos {days} días."
            }
        
        # Filter by market if specified
        if market:
            # We need to check the outcomes for the specific market
            pass
        
        # Process each prediction
        performance = {
            "ml": {"hits": 0, "misses": 0, "pushes": 0, "total": 0, "ev_sum": 0.0, "ev_count": 0},
            "spread": {"hits": 0, "misses": 0, "pushes": 0, "total": 0, "ev_sum": 0.0, "ev_count": 0},
            "total": {"hits": 0, "misses": 0, "pushes": 0, "total": 0, "ev_sum": 0.0, "ev_count": 0},
            "tt_home": {"hits": 0, "misses": 0, "pushes": 0, "total": 0, "ev_sum": 0.0, "ev_count": 0},
            "tt_away": {"hits": 0, "misses": 0, "pushes": 0, "total": 0, "ev_sum": 0.0, "ev_count": 0},
        }
        
        games_detail = []
        
        for p in rows:
            gid = p.get("game_id")
            game = self.db.get_game(gid) or {}
            home_abbr = game.get("home_abbr", "").upper() if game.get("home_abbr") else "LOCAL"
            away_abbr = game.get("away_abbr", "").upper() if game.get("away_abbr") else "VISITANTE"
            
            # Get EV data
            ev_data = {}
            if p.get("ev_json"):
                try:
                    import json
                    ev_data = json.loads(p["ev_json"])
                except:
                    pass
            
            # Process each market
            markets_to_check = [
                ("ml", "res_ml", "prob_home_ml", "prob_away_ml", "ml:home", "ml:away"),
                ("spread", "res_spread", "prob_home_spread", "prob_away_spread", "spread:home", "spread:away"),
                ("total", "res_total", "prob_over", "prob_under", "total:over", "total:under"),
                ("tt_home", "res_home_tt", "prob_home_tt_over", "prob_home_tt_under", "tt_home:over", "tt_home:under"),
                ("tt_away", "res_away_tt", "prob_away_tt_over", "prob_away_tt_under", "tt_away:over", "tt_away:under"),
            ]
            
            game_markets = []
            
            for mkt_key, res_key, prob_home_key, prob_away_key, ev_key_home, ev_key_away in markets_to_check:
                result = p.get(res_key)
                if result is None:
                    continue
                
                prob_home = p.get(prob_home_key) or 0
                prob_away = p.get(prob_away_key) or 0
                
                # Determine which side was picked
                picked_home = prob_home >= prob_away
                picked_prob = prob_home if picked_home else prob_away
                
                # Get EV for the picked side
                ev_key = ev_key_home if picked_home else ev_key_away
                ev = ev_data.get(ev_key)
                if ev is None:
                    ev = 0.0
                else:
                    try:
                        ev = float(ev)
                    except (TypeError, ValueError):
                        ev = 0.0
                
                perf = performance[mkt_key]
                perf["total"] += 1
                perf["ev_sum"] += ev
                perf["ev_count"] += 1
                
                if result == 1:
                    perf["hits"] += 1
                    outcome = "hit"
                elif result == 0:
                    perf["misses"] += 1
                    outcome = "miss"
                else:
                    perf["pushes"] += 1
                    outcome = "push"
                
                game_markets.append({
                    "market": mkt_key,
                    "selection": home_abbr if (mkt_key != "total" and picked_home) else (away_abbr if mkt_key != "total" else ("OVER" if picked_home else "UNDER")),
                    "probability": round(picked_prob, 4),
                    "result": outcome,
                    "ev": round(ev, 4) if ev is not None else 0.0,
                    "line": p.get(f"{mkt_key}_line") if mkt_key != "ml" else None,
                    # Lado canonico temporal para marcar is_primary (se retira abajo)
                    "_side": ("over" if picked_home else "under") if mkt_key in ("total", "tt_home", "tt_away")
                             else ("home" if picked_home else "away"),
                })
            
            # Misma seleccion que la tarjeta (fuente unica
            # _primary_market_picks via two_picks_from_prediction): marca
            # is_primary para que Rendimiento muestre los mismos picks.
            try:
                _active_w2 = self.db.get_active_weights() or None
            except Exception:
                _active_w2 = None
            try:
                _tp = two_picks_from_prediction(
                    effective_prediction_lines(self.db, p), home_abbr, away_abbr, weights=_active_w2)
            except Exception:
                _tp = []
            _primary_keys = {(x.get("market"), x.get("selection")) for x in (_tp or [])}
            for _row in game_markets:
                _row["is_primary"] = (_row.get("market"), _row.pop("_side", None)) in _primary_keys

            if game_markets:
                games_detail.append({
                    "game_id": gid,
                    "date": p.get("game_date"),
                    "matchup": f"{away_abbr} @ {home_abbr}",
                    "score": f"{game.get('away_score', 0)}–{game.get('home_score', 0)}" if game.get("home_score") is not None else None,
                    "markets": game_markets,
                })
        
        # Calculate summary
        summary = {}
        for mkt, data in performance.items():
            total = data["total"]
            if total > 0:
                decided = data["hits"] + data["misses"]
                summary[mkt] = {
                    "total": total,
                    "hits": data["hits"],
                    "misses": data["misses"],
                    "pushes": data["pushes"],
                    "hit_rate": round(data["hits"] / decided, 4) if decided > 0 else 0,
                    "avg_ev": round(data["ev_sum"] / data["ev_count"], 4) if data["ev_count"] > 0 else 0,
                }
            else:
                summary[mkt] = {"total": 0, "hits": 0, "misses": 0, "pushes": 0, "hit_rate": 0, "avg_ev": 0}
        
        # Overall
        all_hits = sum(d["hits"] for d in performance.values())
        all_misses = sum(d["misses"] for d in performance.values())
        all_pushes = sum(d["pushes"] for d in performance.values())
        all_total = sum(d["total"] for d in performance.values())
        all_decided = all_hits + all_misses
        
        return {
            "start_date": "2026-11-25",
            "has_data": True,
            "summary": summary,
            "overall": {
                "total": all_total,
                "hits": all_hits,
                "misses": all_misses,
                "pushes": all_pushes,
                "hit_rate": round(all_hits / all_decided, 4) if all_decided > 0 else 0,
            },
            "games": games_detail,
        }


def explain_parlay(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _json_safe(explain_parlay(body or {}))


def _clamp_pct(value: Any) -> Optional[float]:
    probability = calibrate_probability(value)
    return round(probability, 4) if probability is not None else None


def _two_pick_total_label(analysis: Dict[str, Any]) -> Optional[str]:
    for p in (analysis.get("two_picks") or []):
        if p.get("market") == "total":
            prob = p.get("prob")
            return f"{p.get('label')} · {round(float(prob) * 100, 1)}%" if prob is not None else p.get("label")
    return None


def _two_pick_side(analysis: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    for p in (analysis.get("two_picks") or []):
        if p.get("market") in ("ml", "spread"):
            return p
    return None


def _sanitize_probs(probs: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(probs, dict):
        return {}
    probability_keys = {
        "ml_home", "ml_away", "spread_home", "spread_away",
        "over", "under", "home_tt_over", "home_tt_under",
        "away_tt_over", "away_tt_under",
    }
    return {
        key: _clamp_pct(value) if key in probability_keys else value
        for key, value in probs.items()
    }


def _dedupe_games(games: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep ESPN numeric event IDs; discard synthetic legacy team/date aliases."""
    winners: Dict[tuple, Dict[str, Any]] = {}
    for game in games:
        key = (
            str(game.get("game_date") or ""),
            tuple(sorted((str(game.get("home_abbr") or ""), str(game.get("away_abbr") or "")))),
        )
        if not all(key):
            continue
        candidate = winners.get(key)
        game_id = str(game.get("game_id") or "")
        if candidate is None:
            winners[key] = game
            continue
        candidate_id = str(candidate.get("game_id") or "")
        candidate_numeric = candidate_id.isdigit()
        candidate_numeric = candidate_numeric
        if game_id.isdigit() and not candidate_numeric:
            winners[key] = game
    ordered = list(winners.values())
    ordered.sort(key=lambda g: (
        str(g.get("game_date") or ""),
        str(g.get("start_time") or "99:99"),
        str(g.get("game_id") or ""),
    ))
    return ordered


def _two_picks_with_results(
    game: Dict[str, Any],
    analysis: Dict[str, Any],
    prediction: Optional[Dict[str, Any]],
    total_line: Optional[float] = None,
    spread_line: Optional[float] = None,
    settle: Optional[bool] = None,
) -> List[Dict[str, Any]]:
    """Anota `result` (hit/miss/push) en los picks del partido para liquidar
    X/2 en finalizados. Fuente única para tarjeta, Rendimiento y Aprendizaje.
    `settle` fuerza la liquidación (p. ej. overlay en vivo) aunque no haya fila
    de predicción guardada."""
    home_score = game.get("home_score")
    away_score = game.get("away_score")
    if settle is None:
        settle = bool(prediction and int(prediction.get("settled") or 0))
    do_settle = bool(settle and home_score is not None and away_score is not None)
    picks: List[Dict[str, Any]] = []
    for raw in (analysis.get("two_picks") or []):
        pick = dict(raw)
        market = pick.get("market")
        selection = pick.get("selection")
        line = pick.get("line")
        if line is None:
            if market == "total":
                line = total_line
            elif market == "spread":
                line = spread_line
        result = None
        if do_settle:
            result = _pick_result_from_scores(market, selection, line, home_score, away_score)
            if result is None and prediction is not None:
                res_key = {"total": "res_total", "spread": "res_spread", "ml": "res_ml"}.get(market)
                if res_key and prediction.get(res_key) is not None:
                    value = int(prediction.get(res_key))
                    result = "hit" if value == 1 else "push" if value == -1 else "miss"
        pick["result"] = result
        pick["line"] = line
        picks.append(pick)
    return picks


def _pick_reason(
    pick: Dict[str, Any],
    game: Dict[str, Any],
    analysis: Dict[str, Any],
    prediction: Optional[Dict[str, Any]],
    exp_total: Optional[float],
    exp_margin: Optional[float],
) -> str:
    """Razón determinista (1-2 frases) y 100% fiel a los datos reales para un
    pick. Omite limpiamente cualquier factor ausente (sin None ni rellenos)."""
    market = pick.get("market")
    selection = pick.get("selection")
    line = pick.get("line")
    prob = pick.get("prob")
    home = game.get("home_abbr") or "LOCAL"
    away = game.get("away_abbr") or "VISITANTE"
    team = home if selection == "home" else away if selection == "away" else None
    parts: List[str] = []

    if market == "total" and line is not None:
        if exp_total is not None:
            rel = "por encima" if float(exp_total) > float(line) else "por debajo"
            parts.append(f"Proyecta {float(exp_total):.1f} pts, {rel} de la línea {float(line):.1f}")
        if prob is not None:
            side = "OVER" if selection == "over" else "UNDER"
            parts.append(f"{side} al {float(prob) * 100:.0f}%")
    elif market == "spread" and line is not None:
        if exp_margin is not None:
            parts.append(
                f"Proyecta un margen {float(exp_margin):+.1f} y {team or home} va {float(line):+.1f}"
            )
        if prob is not None:
            parts.append(f"Al {float(prob) * 100:.0f}%")
    elif market == "ml":
        if prob is not None:
            parts.append(f"Da {float(prob) * 100:.0f}% a {team or (home if selection == 'home' else away)}")

    feats = (analysis or {}).get("features") or {}
    injuries = (analysis or {}).get("injuries") or []
    factors: List[str] = []
    for abbr, key in ((home, "home"), (away, "away")):
        impact = float((feats.get(key) or {}).get("inj_total") or 0)
        if impact < 6:
            impact = sum(
                float(i.get("impact_pts") or 0)
                for i in injuries
                if i.get("team_abbr") == abbr
            )
        if impact >= 6:
            factors.append(f"{abbr} con {impact:.0f} pts por bajas")
        if int((feats.get(key) or {}).get("b2b") or 0):
            factors.append(f"{abbr} en back-to-back")
        season = (feats.get(key) or {}).get("season_ortg")
        recent = (feats.get(key) or {}).get("recent_ortg")
        if season is not None and recent is not None and abs(float(recent) - float(season)) >= 4:
            factors.append(
                f"{abbr} {'mejor' if float(recent) > float(season) else 'peor'} ofensiva reciente"
            )
    if factors:
        parts.append("; ".join(factors[:2]))

    text = ". ".join(p for p in parts if p)
    return (text + ".") if text else ""


_NBA_PREGAME_SNAPSHOTS: Dict[str, Dict[str, Any]] = {}


def _nba_snapshot_store(game: Dict[str, Any], picks: List[Dict[str, Any]]) -> None:
    """Guarda en memoria los picks pre-partido por game_id (READ_ONLY-safe).

    En producción la slim puede no traer la predicción del día; este
    snapshot permite servir el pick congelado cuando el juego pasa a
    vivo y las cuotas en vivo llegan incompletas."""
    if not picks:
        return
    gid = str(game.get("game_id") or "")
    if not gid:
        return
    import copy as _copy

    _NBA_PREGAME_SNAPSHOTS[gid] = {
        "date": str(game.get("game_date") or ""),
        "picks": _copy.deepcopy(picks),
        "ts": datetime.now().astimezone().isoformat(timespec="minutes"),
    }
    # TTL 24h: purga por timestamp (respaldo en memoria entre horneados).
    _cutoff_dt = datetime.now().astimezone() - timedelta(hours=24)
    for _k, _v in list(_NBA_PREGAME_SNAPSHOTS.items()):
        if _k == gid:
            continue
        try:
            _ts = datetime.fromisoformat(str(_v.get("ts") or ""))
        except ValueError:
            continue
        if _ts.tzinfo is None:
            _ts = _ts.replace(tzinfo=_cutoff_dt.tzinfo)
        if _ts < _cutoff_dt:
            _NBA_PREGAME_SNAPSHOTS.pop(_k, None)


def _nba_snapshot_get(game_id: Any, game_date: Any = None) -> Optional[List[Dict[str, Any]]]:
    import copy as _copy

    snap = _NBA_PREGAME_SNAPSHOTS.get(str(game_id or ""))
    if not snap:
        return None
    if game_date and snap.get("date") and str(snap["date"]) != str(game_date):
        return None
    return _copy.deepcopy(snap.get("picks") or [])


def _game_card(
    game: Dict[str, Any],
    analysis: Dict[str, Any],
    prediction: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    projection = analysis["projection"]
    probabilities = analysis["probabilities"]
    markets = analysis.get("markets") or []
    market_lines = analysis.get("market_lines") or {}
    # Ranking por valor y coherencia: EV/edge contra el mercado, un lado por
    # mercado. Evita que el pick principal sea siempre el hándicap positivo o
    # siempre el favorito por pura probabilidad bruta.
    ranked = _primary_market_picks(markets, projection, limit=10)
    value_pool = [
        row for row in ranked
        if row.get("odds") and row.get("ev_pct") is not None
    ]
    top_pick_row = ranked[0] if ranked else None
    # La pill de la tarjeta es el PRIMER pick primario (misma fuente que el
    # ticket 2-picks y Rendimiento); solo sin primarios manda el mayor EV.
    best_ev = top_pick_row or max(
        value_pool,
        key=lambda row: float(row.get("ev_pct") or -1e9),
        default=None,
    )
    picks_list = analysis.get("picks") or []
    primary_pick = None
    if top_pick_row:
        primary_pick = next(
            (
                pick for pick in picks_list
                if pick.get("key") and pick.get("key") == top_pick_row.get("key")
            ),
            None,
        )
        if primary_pick is None and top_pick_row.get("market") in {"tt_home", "tt_away"}:
            primary_pick = next(
                (pick for pick in picks_list if pick.get("market") == "team_totals"),
                None,
            )
        if primary_pick is None:
            primary_pick = _market_pick_view(game, top_pick_row)
    pick_locked = not _is_pre_game(game)
    # Extract actual market lines for display
    def get_line(market: str, selection: str) -> Optional[float]:
        item = market_lines.get(f"{market}:{selection}")
        return item.get("line") if item else None
    def get_odds(market: str, selection: str) -> Optional[float]:
        item = market_lines.get(f"{market}:{selection}")
        return item.get("odds") if item else None
    spread_line = get_line("spread", "home")
    if spread_line is None:
        away_spread = get_line("spread", "away")
        if away_spread is not None:
            spread_line = -away_spread
    total_line = get_line("total", "over")
    if total_line is None:
        total_line = get_line("total", "under")
    home_tt_line = get_line("tt_home", "over")
    if home_tt_line is None:
        home_tt_line = get_line("tt_home", "under")
    away_tt_line = get_line("tt_away", "over")
    if away_tt_line is None:
        away_tt_line = get_line("tt_away", "under")
    ml_home_odds = get_odds("ml", "home")
    ml_away_odds = get_odds("ml", "away")
    spread_home_odds = get_odds("spread", "home")
    spread_away_odds = get_odds("spread", "away")
    spread_odds = spread_home_odds or spread_away_odds
    total_over_odds = get_odds("total", "over")
    total_under_odds = get_odds("total", "under")
    total_odds = total_over_odds or total_under_odds
    home_tt_odds = get_odds("tt_home", "over") or get_odds("tt_home", "under")
    away_tt_odds = get_odds("tt_away", "over") or get_odds("tt_away", "under")

    # Discrepancia entre campos: si `market_lines` no trae una línea pero la
    # predicción guardada sí (o viceversa), se toma la que exista para no
    # mostrar "Sin línea" cuando el dato real está disponible.
    if prediction:
        if spread_line is None and prediction.get("spread_line") is not None:
            spread_line = float(prediction.get("spread_line"))
        if total_line is None and prediction.get("total_line") is not None:
            total_line = float(prediction.get("total_line"))
        if home_tt_line is None and prediction.get("home_tt_line") is not None:
            home_tt_line = float(prediction.get("home_tt_line"))
        if away_tt_line is None and prediction.get("away_tt_line") is not None:
            away_tt_line = float(prediction.get("away_tt_line"))
        pred_odds = prediction.get("odds") or {}
        if ml_home_odds is None:
            ml_home_odds = (pred_odds.get("ml:home") or {}).get("odds")
        if ml_away_odds is None:
            ml_away_odds = (pred_odds.get("ml:away") or {}).get("odds")
        if spread_home_odds is None:
            spread_home_odds = (pred_odds.get("spread:home") or {}).get("odds")
        if spread_away_odds is None:
            spread_away_odds = (pred_odds.get("spread:away") or {}).get("odds")
        spread_odds = spread_home_odds or spread_away_odds
        if total_over_odds is None:
            total_over_odds = (pred_odds.get("total:over") or {}).get("odds")
        if total_under_odds is None:
            total_under_odds = (pred_odds.get("total:under") or {}).get("odds")
        total_odds = total_over_odds or total_under_odds

    # Hasta 2 picks (+EV): Total primero y el mejor secundario.
    is_final = str(game.get("status") or "").lower() == "final"
    has_score = game.get("home_score") is not None and game.get("away_score") is not None
    two_picks = _two_picks_with_results(
        game, analysis, prediction, total_line, spread_line, settle=is_final
    )
    two_side = next((p for p in two_picks if p.get("market") in ("ml", "spread")), None)
    total_pick = next((p for p in two_picks if p.get("market") == "total"), None)
    settled_final = bool(is_final and has_score)
    evaluated_picks = [p for p in two_picks if p.get("result") in ("hit", "miss", "push")]
    settlement = {
        "settled": settled_final,
        "pending": not settled_final,
        "score": (
            f"{game.get('away_score')}–{game.get('home_score')}"
            if has_score
            else None
        ),
        "hits": sum(1 for p in evaluated_picks if p.get("result") == "hit"),
        "evaluated": len(evaluated_picks),
        "outcomes": two_picks,
    }

    # Calculate deltas (model projection - market line)
    exp_margin = float(projection.get("exp_margin") or 0)
    exp_total = float(projection.get("exp_total") or 0)
    home_pts = float(projection.get("home_pts") or 0)
    away_pts = float(projection.get("away_pts") or 0)

    # Razón determinista por pick (1-2 frases, solo datos reales).
    for _pick in two_picks:
        _pick["reason"] = _pick_reason(
            _pick, game, analysis, prediction, exp_total, exp_margin
        )
    
    spread_delta = (exp_margin + spread_line) if spread_line is not None else None
    total_delta = (exp_total - total_line) if total_line is not None else None
    home_tt_delta = (home_pts - home_tt_line) if home_tt_line is not None else None
    away_tt_delta = (away_pts - away_tt_line) if away_tt_line is not None else None
    
    # Team records from features
    features = analysis.get("features") or {}
    home_stats = features.get("home", {})
    away_stats = features.get("away", {})
    home_wins = int(home_stats.get("wins") or 0)
    home_losses = int(home_stats.get("losses") or 0)
    away_wins = int(away_stats.get("wins") or 0)
    away_losses = int(away_stats.get("losses") or 0)
    home_record = f"{home_wins}-{home_losses}" if (home_wins + home_losses) > 0 else "—"
    away_record = f"{away_wins}-{away_losses}" if (away_wins + away_losses) > 0 else "—"
    
    # Line movements and opening lines from market_analysis
    market_analysis = analysis.get("market_analysis") or {}
    movements = market_analysis.get("movements") or []
    
    # Build opening lines and movements for each market
    def get_opening_line(market_key: str) -> Optional[float]:
        for m in movements:
            if m.get("market") == market_key:
                return m.get("first_line")
        return None
    
    def get_movement_summary(market_key: str) -> Optional[Dict[str, Any]]:
        for m in movements:
            if m.get("market") == market_key:
                return {
                    "line_change": m.get("line_change"),
                    "time_span_hours": m.get("time_span_hours"),
                    "updates_count": m.get("updates_count"),
                    "direction": m.get("direction"),
                    "significant": m.get("significant", False),
                }
        return None
    
    # Market keys: spread:home, spread:away, total:over, total:under, ml:home, ml:away
    opening_spread = get_opening_line("spread:home")
    opening_total = get_opening_line("total:over")
    opening_ml_home = get_opening_line("ml:home")
    opening_ml_away = get_opening_line("ml:away")
    
    movement_spread = get_movement_summary("spread:home")
    movement_total = get_movement_summary("total:over")
    movement_ml = get_movement_summary("ml:home") or get_movement_summary("ml:away")
    
    # Consensus data
    consensus = analysis.get("consensus") or {}

    # Snapshot pre-partido en memoria: guardar si es pre, recuperar si es
    # en vivo/final y los picks actuales quedaron vacíos/incompletos.
    _has_frozen_lines = bool(
        analysis.get("frozen")
        or any(
            isinstance(item, dict) and item.get("frozen")
            for item in market_lines.values()
        )
    )
    if _has_frozen_lines:
        for _pick in two_picks:
            _pick["frozen"] = True
            _pick.setdefault("frozen_source", "market_snapshot")
    if _is_pre_game(game) and two_picks:
        _nba_snapshot_store(game, [
            {k: p.get(k) for k in ("market", "selection", "label", "line", "prob", "odds", "ev_pct", "reason")}
            for p in two_picks if isinstance(p, dict)
        ])
    elif not _is_pre_game(game):
        _snap_picks = _nba_snapshot_get(game.get("game_id"), game.get("game_date"))
        if _snap_picks and (prediction is None or not two_picks) and not any((p.get("frozen") for p in two_picks)):
            # Sin predicción persistida, el snapshot pre-partido en memoria
            # reemplaza al recálculo en vivo con cuotas incompletas.
            two_picks = [
                {**_sp, "frozen": True, "frozen_reason": "Pick pre-partido congelado (snapshot al inicio)"}
                for _sp in _snap_picks
            ][:2]
    # Si el partido ya comenzó o terminó, pero YA TIENE picks calculados,
    # los mantenemos (no borrar). Solo borrar si realmente no hay picks.
    if not _is_pre_game(game) and not two_picks:
        two_picks = []

    two_side = next((p for p in two_picks if p.get("market") in ("ml", "spread")), None)
    total_pick = next((p for p in two_picks if p.get("market") == "total"), None)
    if total_pick:
        _tp_sel = total_pick.get("selection")
        if _tp_sel == "under" and total_under_odds is not None:
            total_odds = total_under_odds
        elif _tp_sel == "over" and total_over_odds is not None:
            total_odds = total_over_odds
    evaluated_picks = [p for p in two_picks if p.get("result") in ("hit", "miss", "push")]
    settlement = {
        "settled": settled_final,
        "pending": not settled_final,
        "score": (
            f"{game.get('away_score')}–{game.get('home_score')}"
            if has_score
            else None
        ),
        "hits": sum(1 for p in evaluated_picks if p.get("result") == "hit"),
        "evaluated": len(evaluated_picks),
        "outcomes": two_picks,
    }

    # Liquidación visible del pick (final: Ganado/Perdido/Push; si no, Pendiente).
    _is_final_card = _is_final_status(game.get("status"))
    for _p in two_picks:
        if isinstance(_p, dict):
            _p.update(_settle_pick_fields(_p, game.get("home_score"), game.get("away_score"), _is_final_card))

    # Redondeo consistente de cuotas numéricas en el payload (2 decimales);
    # el EV ya fue calculado con el valor crudo, esto solo afecta la salida.
    for _r in markets:
        if isinstance(_r, dict):
            _r["odds"] = _round_odds(_r.get("odds"))
    spread_odds = _round_odds(spread_odds)
    spread_home_odds = _round_odds(spread_home_odds)
    spread_away_odds = _round_odds(spread_away_odds)
    total_odds = _round_odds(total_odds)
    ml_home_odds = _round_odds(ml_home_odds)
    ml_away_odds = _round_odds(ml_away_odds)
    home_tt_odds = _round_odds(home_tt_odds)
    away_tt_odds = _round_odds(away_tt_odds)
    for _p in two_picks:
        if isinstance(_p, dict):
            _p["odds"] = _round_odds(_p.get("odds"))

    from tzutil import format_start_label as _fmt_start_label

    return {
        "game_id": game["game_id"],
        "date": game.get("game_date"),
        "start_time": game.get("start_time"),
        "start_time_utc": game.get("start_time_utc"),
        "time": _time_only(str(game.get("start_time") or "")),
        "start_time_label": _fmt_start_label(
            game.get("start_time_utc") or game.get("start_time")
        ),
        "home": game["home_abbr"],
        "away": game["away_abbr"],
        "home_name": team_name(game["home_abbr"]),
        "away_name": team_name(game["away_abbr"]),
        "home_record": home_record,
        "away_record": away_record,
        "home_wins": home_wins,
        "home_losses": home_losses,
        "away_wins": away_wins,
        "away_losses": away_losses,
        "status": game.get("status") or "Scheduled",
        "status_detail": game.get("status_detail"),
        "home_score": game.get("home_score"),
        "away_score": game.get("away_score"),
        "period": game.get("period"),
        "clock": game.get("clock"),
        "margin": round(exp_margin, 1),
        "total": round(exp_total, 1),
        "projected_home_pts": round(home_pts, 1),
        "projected_away_pts": round(away_pts, 1),
        "home_win_prob": _clamp_pct(
            next((r.get("prob") for r in markets if r.get("key") == "ml:home" and r.get("prob") is not None),
                 probabilities.get("ml_home"))
        ),
        "best_ev": round(float(best_ev.get("ev_pct")), 1) if best_ev and best_ev.get("ev_pct") is not None else None,
        "best_ev_label": best_ev.get("label") if best_ev else None,
        "best_ev_key": best_ev.get("key") if best_ev else None,
        "pick_label": (two_side.get("label") if two_side else (primary_pick.get("conclusion") if primary_pick else None)),
        "pick_market": (two_side.get("market") if two_side else (primary_pick.get("market") if primary_pick else None)),
        "pick2_label": (
            f"{total_pick.get('label')} · {round(float(total_pick.get('prob')) * 100, 1)}%"
            if total_pick and total_pick.get("prob") is not None
            else (total_pick.get("label") if total_pick else None)
        ),
        "pick2_market": "total",
        "pick_probability": (
            round(float(primary_pick.get("probability")), 4)
            if primary_pick and primary_pick.get("probability") is not None else None
        ),
        "pick_confidence": primary_pick.get("confidence") if primary_pick else None,
        "pick_market_line": bool(primary_pick.get("market_line")) if primary_pick else False,
        "pick_locked": pick_locked,
        "pick_snapshot_at": prediction.get("created_at") if prediction else None,
        "pick_snapshot_late": bool(
            prediction and prediction.get("notes") == "late_snapshot"
        ),
        "lines_frozen": bool(
            analysis.get("frozen") or any(
                item.get("frozen") for item in market_lines.values()
            )
        ),
        "lines_available": bool(market_lines) or any(
            value is not None
            for value in (spread_line, total_line, home_tt_line, away_tt_line, ml_home_odds, ml_away_odds)
        ),
        "has_closing": bool(
            prediction and (
                prediction.get("closing_spread") is not None
                or prediction.get("closing_total") is not None
            )
        ),
        "closing_spread": (prediction or {}).get("closing_spread"),
        "closing_total": (prediction or {}).get("closing_total"),
        "spread_line": spread_line,
        "total_line": total_line,
        "home_tt_line": home_tt_line,
        "away_tt_line": away_tt_line,
        "ml_home_odds": ml_home_odds,
        "ml_away_odds": ml_away_odds,
        "spread_odds": spread_odds,
        "spread_home_odds": spread_home_odds,
        "spread_away_odds": spread_away_odds,
        "total_pick": (
            {
                "side": "Over" if total_pick.get("selection") == "over" else "Under",
                "selection": total_pick.get("selection"),
                "line": total_pick.get("line"),
                "odds": _round_odds(total_pick.get("odds")),
            }
            if total_pick
            else None
        ),
        "total_odds": total_odds,
        "home_tt_odds": home_tt_odds,
        "away_tt_odds": away_tt_odds,
        "spread_delta": round(spread_delta, 1) if spread_delta is not None else None,
        "total_delta": round(total_delta, 1) if total_delta is not None else None,
        "home_tt_delta": round(home_tt_delta, 1) if home_tt_delta is not None else None,
        "away_tt_delta": round(away_tt_delta, 1) if away_tt_delta is not None else None,
        "home_b2b": int((analysis.get("features") or {}).get("home", {}).get("b2b") or 0),
        "away_b2b": int((analysis.get("features") or {}).get("away", {}).get("b2b") or 0),
        "home_injuries": len([i for i in (analysis.get("injuries") or []) if i.get("team_abbr") == game["home_abbr"] and i.get("impact_pts", 0) > 0]),
        "away_injuries": len([i for i in (analysis.get("injuries") or []) if i.get("team_abbr") == game["away_abbr"] and i.get("impact_pts", 0) > 0]),
        "home_out_count": int(projection.get("home_out_count") or 0),
        "away_out_count": int(projection.get("away_out_count") or 0),
        "high_injury_uncertainty": bool(projection.get("high_injury_uncertainty")),
        "odds_ml_home": next((r.get("odds") for r in markets if r.get("key") == "ml:home"), None),
        "odds_ml_away": next((r.get("odds") for r in markets if r.get("key") == "ml:away"), None),
        "odds_spread_home": next((r.get("odds") for r in markets if r.get("key") == "spread:home"), None),
        "odds_over": next((r.get("odds") for r in markets if r.get("key") == "total:over"), None),
        "odds_under": next((r.get("odds") for r in markets if r.get("key") == "total:under"), None),
        "total_odds": next((r.get("odds") for r in markets if r.get("key") in ("total:over", "total:under") and r.get("selection") == next((m.get("selection") for m in markets if m.get("market") == "total" and m.get("selection") in ("over", "under")), None)), None),
        "source": game.get("source"),
        "lineups": game.get("lineups") or {},
        "settlement": settlement,
        # New fields for enhanced display
        "opening_spread": opening_spread,
        "opening_total": opening_total,
        "opening_ml_home": opening_ml_home,
        "opening_ml_away": opening_ml_away,
        "movement_spread": movement_spread,
        "movement_total": movement_total,
        "movement_ml": movement_ml,
        "consensus": consensus,
        "market_analysis": market_analysis,
        "markets": markets,
        "covers": analysis.get("covers") or {},
        "primary_picks": analysis.get("primary_picks") or [],
        "picks": analysis.get("picks") or [],
        "two_picks": two_picks,
        "frozen_missing": bool((not _is_pre_game(game)) and not two_picks),
        "frozen_reason": ("Sin pick congelado registrado"
                          if (not _is_pre_game(game)) and not two_picks else None),
        "projection": projection,
        "total_line": total_line,
        "total_odds": total_odds,
    }


def _game_detail(
    game: Dict[str, Any],
    analysis: Dict[str, Any],
    prediction: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    card = _game_card(game, analysis, prediction)
    settlement = card["settlement"]
    started = not _is_pre_game(game)
    # Unificar en EXACTAMENTE 2 picks (Total + mejor Lado) también en el detalle.
    picks = card.get("two_picks") or []
    primary_picks = _primary_market_picks(
        picks,
        {
            "exp_margin": (
                prediction.get("exp_margin")
                if started and prediction
                else (analysis.get("projection") or {}).get("exp_margin")
            ),
            "exp_total": (
                prediction.get("exp_total")
                if started and prediction
                else (analysis.get("projection") or {}).get("exp_total")
            ),
        },
    )
    return {
        **card,
        "venue": game.get("venue"),
        "summary": game.get("live_summary"),
        "last_score_update": game.get("updated_at"),
        "period_scores": game.get("period_scores") or {},
        "live_plays": game.get("live_plays") or [],
        "projection": analysis["projection"],
        "probabilities": _sanitize_probs(analysis["probabilities"]),
        "picks": picks,
        "primary_picks": primary_picks,
        "market_summary": analysis["market_summary"],
        "market_analysis": analysis.get("market_analysis", {}),
        "consensus": analysis.get("consensus", {}),
        "line_history": analysis.get("line_history", []),
        "markets": analysis["markets"],
        "market_lines": analysis["market_lines"],
        "reasons": analysis["reasons"],
        "features": analysis["features"],
        "injuries": analysis["injuries"],
        "lineups": game.get("lineups") or {},
        "stats_available": analysis["stats_available"],
        # CLV & Kelly metrics (for settled games)
        "clv_spread": prediction.get("clv_spread") if prediction else None,
        "clv_total": prediction.get("clv_total") if prediction else None,
        "clv_ml": prediction.get("clv_ml") if prediction else None,
        "clv_spread_pct": prediction.get("clv_spread_pct") if prediction else None,
        "clv_total_pct": prediction.get("clv_total_pct") if prediction else None,
        "clv_ml_pct": prediction.get("clv_ml_pct") if prediction else None,
        "clv_spread_fair_prob": prediction.get("clv_spread_fair_prob") if prediction else None,
        "clv_total_fair_prob": prediction.get("clv_total_fair_prob") if prediction else None,
        "clv_ml_fair_prob": prediction.get("clv_ml_fair_prob") if prediction else None,
        "clv_spread_beat": prediction.get("clv_spread_beat") if prediction else None,
        "clv_total_beat": prediction.get("clv_total_beat") if prediction else None,
        "clv_ml_beat": prediction.get("clv_ml_beat") if prediction else None,
        "kelly_spread_stake": prediction.get("kelly_spread_stake") if prediction else None,
        "kelly_spread_ev": prediction.get("kelly_spread_ev") if prediction else None,
        "kelly_total_stake": prediction.get("kelly_total_stake") if prediction else None,
        "kelly_total_ev": prediction.get("kelly_total_ev") if prediction else None,
        "kelly_ml_stake": prediction.get("kelly_ml_stake") if prediction else None,
        "kelly_ml_ev": prediction.get("kelly_ml_ev") if prediction else None,
    }


def _final_prediction_picks(
    game: Dict[str, Any],
    prediction: Dict[str, Any],
    settlement: Dict[str, Any],
) -> List[Dict[str, Any]]:
    home, away = game["home_abbr"], game["away_abbr"]
    outcomes = {
        row["market"]: row
        for row in settlement.get("outcomes", [])
    }

    def probability_confidence(probability: Optional[float]) -> str:
        if probability is None:
            return "Sin línea"
        if probability >= 0.68:
            return "Alta"
        if probability >= 0.58:
            return "Media"
        return "Baja"

    def outcome_detail(market: str, fallback: str) -> str:
        row = outcomes.get(market)
        if not settlement.get("settled"):
            return f"{fallback} · Resultado final pendiente de liquidación."
        if not row or row.get("result") == "not_evaluated":
            return f"{fallback} · No evaluable: no había línea real guardada."
        return fallback

    def ev_detail(key: str, probability: Optional[float]) -> Optional[Dict[str, str]]:
        odds = (prediction.get("odds") or {}).get(key) or {}
        decimal_odds = odds.get("odds")
        ev = (
            ev_per_unit(probability, decimal_odds)
            if probability is not None else None
        )
        if ev is None:
            return None
        return {
            "value_label": "EV positivo" if float(ev) > 0 else "EV negativo",
            "value_detail": (
                f"Cuota {odds.get('odds_input') or 'N/D'} · EV {float(ev) * 100:+.1f}%"
            ),
        }

    ml_selection = "home" if float(prediction.get("prob_home_ml") or 0) >= \
        float(prediction.get("prob_away_ml") or 0) else "away"
    ml_key = f"ml:{ml_selection}"
    ml_label = f"{home if ml_selection == 'home' else away} Moneyline"
    ml_probability = calibrate_probability(
        prediction.get("prob_home_ml" if ml_selection == "home" else "prob_away_ml")
    ) or 0.0
    ml_pick = {
        "title": "Ganador · Moneyline",
        "conclusion": f"{ml_label} · {ml_probability:.1%}",
        "detail": outcome_detail("ml", "Pronóstico guardado antes del partido."),
        "confidence": probability_confidence(ml_probability),
        "probability": ml_probability,
        "market": "ml",
        "selection": ml_selection,
        "market_line": True,
        "model_delta": None,
    }
    ml_pick.update(ev_detail(ml_key, ml_probability) or {})

    margin = float(prediction.get("exp_margin") or 0)
    spread_home_prob = calibrate_probability(prediction.get("prob_home_spread")) or 0.0
    spread_away_prob = calibrate_probability(prediction.get("prob_away_spread")) or 0.0
    spread_selection = "home" if spread_home_prob >= spread_away_prob else "away"
    spread_probability = max(spread_home_prob, spread_away_prob)
    spread_line = prediction.get("spread_line")
    if spread_line is None:
        spread_conclusion = (
            f"Proyección: {away if margin < 0 else home} -{abs(margin):.1f} pts"
        )
        spread_detail = "Sin línea real antes del partido; no se evaluó cobertura."
        spread_probability_value = None
        spread_key = None
        spread_delta = None
    else:
        selected_line = float(spread_line if spread_selection == "home" else -spread_line)
        spread_key = f"spread:{spread_selection}"
        spread_label = (
            f"{home if spread_selection == 'home' else away} Spread {selected_line:+.1f}"
        )
        spread_conclusion = f"{spread_label} · {spread_probability:.1%}"
        model_selected_margin = margin if spread_selection == "home" else -margin
        spread_detail = outcome_detail(
            "spread",
            f"Margen proyectado {model_selected_margin:+.1f} · "
            f"Δ contra la línea {model_selected_margin + selected_line:+.1f} pts",
        )
        spread_probability_value = spread_probability
        spread_delta = model_selected_margin + selected_line
    spread_pick = {
        "title": "Spread · hándicap",
        "conclusion": spread_conclusion,
        "detail": spread_detail,
        "confidence": probability_confidence(spread_probability_value),
        "probability": spread_probability_value,
        "market": "spread",
        "selection": spread_selection,
        "market_line": spread_line is not None,
        "model_delta": spread_delta,
    }
    if spread_key:
        spread_pick.update(ev_detail(spread_key, spread_probability_value) or {})

    over = calibrate_probability(prediction.get("prob_over")) or 0.0
    under = calibrate_probability(prediction.get("prob_under")) or 0.0
    total_selection = "over" if over >= under else "under"
    total_probability = max(over, under)
    total_line = prediction.get("total_line")
    if total_line is None:
        total_conclusion = f"{float(prediction.get('exp_total') or 0):.1f} pts proyectados"
        total_detail = "Total real no publicado antes del partido; no se asignó Over/Under."
        total_probability_value = None
        total_key = None
        total_delta = None
    else:
        total_key = f"total:{total_selection}"
        total_conclusion = (
            f"{total_selection.upper()} {float(total_line):.1f} · {total_probability:.1%}"
        )
        total_detail = outcome_detail(
            "total",
            f"Total proyectado {float(prediction.get('exp_total') or 0):.1f} · "
            f"Δ {float(prediction.get('exp_total') or 0) - float(total_line):+.1f} pts",
        )
        total_probability_value = total_probability
        total_delta = (
            float(prediction.get("exp_total") or 0) - float(total_line)
        )
        if total_selection == "under":
            total_delta = -total_delta
    total_pick = {
        "title": "Total del partido",
        "conclusion": total_conclusion,
        "detail": total_detail,
        "confidence": probability_confidence(total_probability_value),
        "probability": total_probability_value,
        "market": "total",
        "selection": total_selection,
        "market_line": total_line is not None,
        "model_delta": total_delta,
    }
    if total_key:
        total_pick.update(ev_detail(total_key, total_probability_value) or {})

    team_total_labels = []
    team_total_details = []
    team_total_ev = []
    team_probabilities = []
    for market, team, line_key, projected_key, over_key, under_key, result_key in (
        ("tt_home", home, "home_tt_line", "home_pts",
         "prob_home_tt_over", "prob_home_tt_under", "tt_home"),
        ("tt_away", away, "away_tt_line", "away_pts",
         "prob_away_tt_over", "prob_away_tt_under", "tt_away"),
    ):
        line = prediction.get(line_key)
        projected = float(prediction.get(projected_key) or 0)
        over_prob = calibrate_probability(prediction.get(over_key)) or 0.0
        under_prob = calibrate_probability(prediction.get(under_key)) or 0.0
        selection = "over" if over_prob >= under_prob else "under"
        probability = max(over_prob, under_prob)
        if line is None:
            team_total_labels.append(f"{team} {projected:.1f} pts proyectados")
            team_total_details.append(f"{team}: Team Total sin línea real; no evaluado")
            continue
        line_value = float(line)
        key = f"{market}:{selection}"
        team_total_labels.append(
            f"{team} {selection.upper()} {line_value:.1f} · {probability:.1%}"
        )
        team_total_details.append(outcome_detail(
            result_key,
            f"{team}: proyección {projected:.1f} · Δ {projected - line_value:+.1f} pts",
        ))
        team_total_ev.append((key, probability))
        team_probabilities.append(probability)
    team_pick = {
        "title": "Team Totals",
        "conclusion": " · ".join(team_total_labels),
        "detail": " | ".join(team_total_details),
        "confidence": probability_confidence(
            max(team_probabilities) if team_probabilities else None
        ),
        "probability": max(team_probabilities) if team_probabilities else None,
        "market": "team_totals",
    }
    available_ev = [
        (
            key,
            ev_per_unit(
                probability,
                ((prediction.get("odds") or {}).get(key) or {}).get("odds"),
            ),
            probability,
        )
        for key, probability in team_total_ev
    ]
    available_ev = [item for item in available_ev if item[1] is not None]
    if available_ev:
        key, _value, probability = max(available_ev, key=lambda item: item[1])
        extra = ev_detail(key, probability)
        if extra:
            team_pick.update(extra)
    return [ml_pick, spread_pick, total_pick, team_pick]


def _prediction_outcomes(
    prediction: Optional[Dict[str, Any]],
    home: str,
    away: str,
    home_score: Optional[int] = None,
    away_score: Optional[int] = None,
) -> Dict[str, Any]:
    if not prediction:
        return {"settled": False, "pending": False, "outcomes": []}
    if not int(prediction.get("settled") or 0):
        return {"settled": False, "pending": True, "outcomes": []}

    def outcome(result: Any) -> str:
        if result is None:
            return "not_evaluated"
        result = int(result)
        return "hit" if result == 1 else "push" if result == -1 else "miss"

    def selected(prob_home: Any, prob_away: Any) -> str:
        return "home" if float(prob_home or 0) >= float(prob_away or 0) else "away"

    ml_selection = selected(prediction.get("prob_home_ml"), prediction.get("prob_away_ml"))
    spread_selection = selected(
        prediction.get("prob_home_spread"), prediction.get("prob_away_spread")
    )
    total_selection = (
        "over" if float(prediction.get("prob_over") or 0) >=
        float(prediction.get("prob_under") or 0) else "under"
    )
    home_tt_selection = (
        "over" if float(prediction.get("prob_home_tt_over") or 0) >=
        float(prediction.get("prob_home_tt_under") or 0) else "under"
    )
    away_tt_selection = (
        "over" if float(prediction.get("prob_away_tt_over") or 0) >=
        float(prediction.get("prob_away_tt_under") or 0) else "under"
    )
    spread_line = prediction.get("spread_line")
    total_line = prediction.get("total_line")
    home_tt_line = prediction.get("home_tt_line")
    away_tt_line = prediction.get("away_tt_line")

    # EV pre-partido congelado por clave de mercado (para la evaluacion de picks).
    ev_map = prediction.get("ev") or {}
    def frozen_ev(key: str) -> Optional[float]:
        value = ev_map.get(key)
        if value is None:
            return None
        try:
            return round(float(value) * 100.0, 2)
        except (TypeError, ValueError):
            return None

    entries = [
        {
            "market": "ml",
            "label": f"{home if ml_selection == 'home' else away} Moneyline",
            "probability": calibrate_probability(prediction.get(
                "prob_home_ml" if ml_selection == "home" else "prob_away_ml"
            )),
            "result": outcome(prediction.get("res_ml")),
            "ev_pct": frozen_ev(f"ml:{ml_selection}"),
        },
        {
            "market": "spread",
            "label": (
                f"{home if spread_selection == 'home' else away} Spread "
                f"{float(spread_line if spread_selection == 'home' else -spread_line):+.1f}"
                if spread_line is not None else "Spread · sin línea real"
            ),
            "probability": calibrate_probability(prediction.get(
                "prob_home_spread" if spread_selection == "home" else "prob_away_spread"
            )),
            "result": outcome(
                prediction.get("res_spread") if spread_line is not None else None
            ),
            "ev_pct": frozen_ev(f"spread:{spread_selection}"),
        },
        {
            "market": "total",
            "label": (
                f"{total_selection.upper()} {float(total_line):.1f}"
                if total_line is not None else "Total · sin línea real"
            ),
            "probability": calibrate_probability(prediction.get(
                "prob_over" if total_selection == "over" else "prob_under"
            )),
            "result": outcome(
                prediction.get("res_total") if total_line is not None else None
            ),
            "ev_pct": frozen_ev(f"total:{total_selection}"),
        },
        {
            "market": "tt_home",
            "label": (
                f"{home} Team Total {home_tt_selection.upper()} {float(home_tt_line):.1f}"
                if home_tt_line is not None else f"{home} Team Total · sin línea real"
            ),
            "probability": calibrate_probability(prediction.get(
                "prob_home_tt_over" if home_tt_selection == "over"
                else "prob_home_tt_under"
            )),
            "result": outcome(
                prediction.get("res_home_tt") if home_tt_line is not None else None
            ),
            "ev_pct": frozen_ev(f"tt_home:{home_tt_selection}"),
        },
        {
            "market": "tt_away",
            "label": (
                f"{away} Team Total {away_tt_selection.upper()} {float(away_tt_line):.1f}"
                if away_tt_line is not None else f"{away} Team Total · sin línea real"
            ),
            "probability": calibrate_probability(prediction.get(
                "prob_away_tt_over" if away_tt_selection == "over"
                else "prob_away_tt_under"
            )),
            "result": outcome(
                prediction.get("res_away_tt") if away_tt_line is not None else None
            ),
            "ev_pct": frozen_ev(f"tt_away:{away_tt_selection}"),
        },
    ]
    evaluated = [row for row in entries if row["result"] in {"hit", "miss", "push"}]
    return {
        "settled": True,
        "pending": False,
        "score": (
            f"{away_score}–{home_score}"
            if home_score is not None and away_score is not None else None
        ),
        "hits": sum(row["result"] == "hit" for row in evaluated),
        "evaluated": len(evaluated),
        "outcomes": entries,
    }


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return None
    return value


def _valid_date(raw: Optional[str], fallback: date) -> date:
    try:
        return date.fromisoformat(raw) if raw else fallback
    except ValueError:
        return fallback


def _first(query: Dict[str, List[str]], key: str) -> Optional[str]:
    return query.get(key, [None])[0]


def _to_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _optional_float(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace(",", "."))
    except ValueError as exc:
        raise ValueError(f"Línea no numérica: {value}") from exc


_LOGO_CACHE: Dict[int, Tuple[bytes, str]] = {}


def make_handler(dashboard: Dashboard) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "MavericksDashboard/1.0"

        def log_message(self, fmt: str, *args: Any) -> None:
            LOG.info("%s - %s", self.address_string(), fmt % args)

        def _send(self, status: int, content: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(content)))
            # Cabeceras de seguridad
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(content)

        def _json(self, status: int, value: Any) -> None:
            self._send(status, json.dumps(_json_safe(value), ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/api/state":
                try:
                    _q = parse_qs(parsed.query)
                    if str((_q.get("sport") or [""])[0]).upper() == "NHL":
                        self._json(200, get_nhl_state(_q))
                    else:
                        self._json(200, dashboard.state(_q))
                except Exception as exc:
                    LOG.exception("Error armando estado del dashboard")
                    self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
                return
            if parsed.path == "/api/refresh":
                if READ_ONLY:
                    self._json(403, {"error": "Servidor en modo solo lectura."})
                    return
                self._json(202, {"started": dashboard.request_refresh(force=True)})
                return
            if parsed.path == "/api/refresh_injuries":
                if READ_ONLY:
                    self._json(403, {"error": "Servidor en modo solo lectura."})
                    return
                q = parse_qs(parsed.query)
                game_id = q.get("game_id", [None])[0]
                if not game_id:
                    self._json(400, {"error": "game_id requerido"})
                    return
                from data_connectors import fetch_game_injuries_espn
                injuries = fetch_game_injuries_espn(game_id)
                if injuries:
                    dashboard.db.save_injury_snapshot(injuries, game_id=game_id)
                self._json(200, {"game_id": game_id, "injuries_count": len(injuries), "injuries": injuries})
                return
            if parsed.path == "/api/live":
                q = parse_qs(parsed.query)
                self._json(200, dashboard.live_details((q.get("game_id", [""])[0])))
                return
            if parsed.path == "/api/health":
                self._json(200, {"ok": True, "app": APP_NAME, "db": str(DB_PATH)})
                return
            if parsed.path == "/api/performance":
                q = parse_qs(parsed.query)
                days = int(q.get("days", ["7"])[0])
                self._json(200, get_performance_history(dashboard.db, days=days))
                return
            if parsed.path == "/api/learning":
                q = parse_qs(parsed.query)
                days = int(q.get("days", ["7"])[0])
                self._json(200, get_learning_insights(dashboard.db, days=days))
                return
            if parsed.path == "/api/agents":
                q = parse_qs(parsed.query)
                game_id = q.get("game_id", [None])[0]
                game = dashboard.db.get_game(game_id) if game_id else None
                # Usar adaptador de solo lectura para consistencia
                ro = _get_ro_adapter()
                self._json(200, agents_status(ro, game))
                return
            if parsed.path == "/api/football/sync":
                if READ_ONLY:
                    self._json(403, {"error": "Servidor en modo solo lectura (MAVERICKS_READ_ONLY=1)."})
                    return
                try:
                    from datetime import timedelta as _td
                    from config import local_today as _fb_today
                    from football_connectors import sync_football_date
                    from football_db import connect as football_connect
                    _q = parse_qs(parsed.query)
                    _tomorrow = _q.get("tomorrow", [None])[0]
                    _date = _q.get("date", [None])[0] or _fb_today().isoformat()
                    if _tomorrow and str(_tomorrow).lower() in ("1", "true", "yes", "on"):
                        _date = (_fb_today() + _td(days=1)).isoformat()
                    _conn = football_connect(readonly=False)
                    try:
                        _summary = sync_football_date(_conn, _date)
                        if _q.get("metrics", [None])[0] == "1":
                            from football_connectors import sync_metrics
                            _summary["metrics"] = sync_metrics(_conn)
                        try:
                            from football_db import settle_finished_picks
                            _summary["settled_picks"] = settle_finished_picks(_conn)
                        except Exception:
                            pass
                    finally:
                        _conn.close()
                    self._json(200, _summary)
                except Exception as exc:
                    self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
                return
            if parsed.path == "/api/nhl/standings":
                try:
                    import nhl_db

                    _conn = nhl_db.connect(readonly=True)
                    try:
                        _rows = nhl_db.get_standings(_conn)
                    finally:
                        _conn.close()
                    _source = "nhl_db"
                    if len(_rows) < 30:
                        _fetched = _nhl_connector().fetch_standings()
                        _rows = _fetched.get("rows") or []
                        _source = _fetched.get("source") or "espn-stats-fallback"
                    self._json(200, {
                        "sport": "NHL", "source": _source,
                        "groups": _nhl_standings_groups(_rows), "rows": _rows,
                    })
                except Exception as exc:
                    self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
                return
            if parsed.path == "/api/nhl/h2h":
                try:
                    import nhl_db

                    _q = parse_qs(parsed.query)
                    _home = str((_q.get("home") or [""])[0]).upper().strip()
                    _away = str((_q.get("away") or [""])[0]).upper().strip()
                    if not _home.isalpha() or not _away.isalpha() or _home == _away:
                        self._json(400, {"error": "Indica ?home=ABC&away=XYZ válidos y distintos."})
                        return
                    _conn = nhl_db.connect(readonly=True)
                    try:
                        _result = _nhl_h2h_from_db(_conn, _home, _away)
                    finally:
                        _conn.close()
                    if _result is None:
                        _result = _nhl_connector().fetch_h2h(_home, _away)
                        _result["source"] = _result.get("source") or "espn-schedule"
                    _result["sport"] = "NHL"
                    self._json(200, _result)
                except Exception as exc:
                    self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
                return
            if parsed.path == "/api/nhl/learning":
                try:
                    import nhl_db
                    from nhl_engine import MODEL_VERSION as _NHL_MODEL_VERSION

                    _conn = nhl_db.connect(readonly=True)
                    try:
                        _metrics = nhl_db.backtest_metrics(_conn)
                        _recent = nhl_db.recent_snapshots(_conn, limit=10)
                    finally:
                        _conn.close()
                    self._json(200, {
                        "sport": "NHL",
                        "model_version": _NHL_MODEL_VERSION,
                        "params": {
                            "shrinkage": "w = clamp(12/(gp+12), 0.12, 0.35) hacia la media de liga",
                            "pdo_regression": "ataque x clamp(1-(PDO-100)*0.004, 0.85, 1.08)",
                            "dixon_coles_rho": -0.08,
                            "ot_decision_share": 0.62,
                            "ot_home_base": 0.54,
                            "goalie": "GSAx proxy (save%-.905)*SA esperados; delta acotado ±0.45 (±50% si no confirmado)",
                            "settlement": [
                                "ML 3 vías: probabilidades de regulación (60 min)",
                                "ML 2 vías y Puck Line: incluyen OT/SO (ganador +1)",
                                "Total 60: goles de regulación; Total completo: +gol OT, shootout no suma",
                            ],
                        },
                        "metrics": _metrics,
                        "calibration": _metrics.get("calibration") or [],
                        "recent_snapshots": [
                            {
                                "matchup": f"{r.get('away_abbr') or '?'} @ {r.get('home_abbr') or '?'}",
                                "market": r.get("market"), "selection": r.get("selection"),
                                "prob": r.get("model_prob"), "odds": r.get("odds"),
                                "result": r.get("result"), "clv_pct": r.get("clv_pct"),
                                "home_score": r.get("home_score"), "away_score": r.get("away_score"),
                            }
                            for r in _recent
                        ],
                    })
                except Exception as exc:
                    self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
                return
            if parsed.path == "/api/nhl/performance":
                try:
                    import nhl_db

                    _conn = nhl_db.connect(readonly=True)
                    try:
                        _metrics = nhl_db.backtest_metrics(_conn)
                    finally:
                        _conn.close()
                    _metrics["sport"] = "NHL"
                    self._json(200, _metrics)
                except Exception as exc:
                    self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
                return
            if parsed.path == "/api/nhl/sync":
                if READ_ONLY:
                    self._json(403, {"error": "Servidor en modo solo lectura (MAVERICKS_READ_ONLY=1)."})
                    return
                _authorized, _reason = _nhl_sync_authorized(parse_qs(parsed.query), self.headers)
                if not _authorized:
                    self._json(403, {"error": _reason})
                    return
                try:
                    import nhl_db
                    from data_connectors import NHLConnector

                    _q = parse_qs(parsed.query)
                    _date = _q.get("date", [None])[0] or local_today().isoformat()
                    _conn = nhl_db.connect(readonly=False)
                    try:
                        _summary = NHLConnector().sync_date(_conn, _date)
                    finally:
                        _conn.close()
                    self._json(200, _summary)
                except Exception as exc:
                    self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
                return
            if parsed.path == "/api/football/odds/manual":
                if READ_ONLY:
                    self._json(403, {"error": "Servidor en modo solo lectura (MAVERICKS_READ_ONLY=1)."})
                    return
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self.rfile.read(length) or b"{}")
                    match_id = int(body.get("match_id"))
                    market = str(body.get("market", "")).strip()
                    selection = str(body.get("selection", "")).strip()
                    odds_decimal = float(body.get("odds_decimal"))
                    line = body.get("line")
                    line = float(line) if line is not None and line != "" else None
                    bookmaker = str(body.get("bookmaker", "manual_house")).strip() or "manual_house"
                    if market not in ("1X2", "AH", "OU", "BTTS", "DNB", "DC"):
                        self._json(400, {"error": "mercado invalido"})
                        return
                    if selection not in ("home", "draw", "away", "yes", "no", "over", "under", "1X", "12", "X2"):
                        self._json(400, {"error": "seleccion invalida"})
                        return
                    from football_db import connect as football_connect, match_analysis
                    _conn = football_connect(readonly=False)
                    try:
                        _conn.execute(
                            "INSERT INTO market_odds_ticks(match_id,market,selection,line,bookmaker,odds_decimal,odds_input,ts)"
                            " VALUES (?,?,?,?,?,?,?,?)",
                            (match_id, market, selection, line, bookmaker, odds_decimal, "manual",
                             datetime.now(timezone.utc).isoformat()))
                        _conn.commit()
                        # Recalcular análisis del partido.
                        _analysis = match_analysis(_conn, match_id)
                    finally:
                        _conn.close()
                    self._json(200, {"ok": True, "match_id": match_id, "market": market,
                                     "selection": selection, "odds_decimal": odds_decimal,
                                     "bookmaker": bookmaker, "analysis": _analysis})
                except Exception as exc:
                    self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
                return
            if parsed.path == "/api/football/audit":
                try:
                    from football_db import audit_summary, connect as football_connect, settle_finished_picks
                    conn = football_connect(readonly=READ_ONLY)
                    try:
                        if not READ_ONLY:
                            try:
                                settle_finished_picks(conn)
                            except Exception:
                                pass
                        _qq = parse_qs(parsed.query)
                        _win = _qq.get("window", ["30"])[0]
                        payload = audit_summary(conn, as_of=_qq.get("date", [None])[0],
                                                  window_days=int(_win or 30))
                    finally:
                        conn.close()
                    self._json(200, payload)
                except Exception as exc:
                    self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
                return
            if parsed.path.startswith("/api/football/logo/"):
                # Escudos servidos desde nuestro servidor (cache en memoria):
                # inmune a hotlink/lazy-load del CDN de ESPN en el navegador.
                try:
                    _tid = int(parsed.path.rsplit("/", 1)[1])
                except Exception:
                    self._json(404, {"error": "logo invalido"})
                    return
                try:
                    _cached = _LOGO_CACHE.get(_tid)
                    if _cached is None:
                        from football_db import connect as _fb_conn2, get_team_logo
                        _cc = _fb_conn2(readonly=READ_ONLY)
                        try:
                            _lurl = get_team_logo(_cc, _tid)
                        finally:
                            _cc.close()
                        if not _lurl:
                            self._json(404, {"error": "sin logo"})
                            return
                        import urllib.request as _ulr
                        _req = _ulr.Request(_lurl, headers={"User-Agent": "Mozilla/5.0"})
                        with _ulr.urlopen(_req, timeout=20) as _resp:
                            _bytes = _resp.read()
                            _ctype = _resp.headers.get_content_type() or "image/png"
                        if len(_LOGO_CACHE) >= 512:
                            _LOGO_CACHE.pop(next(iter(_LOGO_CACHE)))
                        _LOGO_CACHE[_tid] = (_bytes, _ctype)
                    else:
                        _bytes, _ctype = _cached
                    self.send_response(200)
                    self.send_header("Content-Type", _ctype)
                    self.send_header("Cache-Control", "public, max-age=2592000")
                    self.send_header("Content-Length", str(len(_bytes)))
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    self.wfile.write(_bytes)
                except Exception as exc:
                    self._json(404, {"error": f"{type(exc).__name__}: {exc}"})
                return
            if parsed.path in ("/api/football/competitions", "/api/football/matches", "/api/football/analysis"):
                try:
                    from football_db import connect as football_connect, list_competitions, list_matches, match_analysis
                    conn = football_connect(readonly=READ_ONLY)
                    try:
                        qq = parse_qs(parsed.query)
                        if parsed.path.endswith("/competitions"):
                            payload = {"competitions": list_competitions(conn)}
                        elif parsed.path.endswith("/matches"):
                            _sync_info = None
                            _date_exact = qq.get("date", [None])[0]
                            _date_from = qq.get("from", [None])[0]
                            _tomorrow = qq.get("tomorrow", [None])[0]
                            from datetime import timedelta as _td
                            from config import local_today as _fb_today0
                            if _tomorrow and str(_tomorrow).lower() in ("1", "true", "yes", "on"):
                                _date_exact = (_fb_today0() + _td(days=1)).isoformat()
                            if not READ_ONLY:
                                try:
                                    from config import local_today as _fb_today2
                                    from football_connectors import sync_football_date
                                    _sdate = _date_exact or _date_from or _fb_today2().isoformat()
                                    _sync_info = sync_football_date(conn, _sdate)
                                    try:
                                        from football_db import settle_finished_picks as _settle_fb
                                        _settle_fb(conn)
                                    except Exception:
                                        pass
                                except Exception as _sexc:
                                    _sync_info = {"error": f"{type(_sexc).__name__}: {_sexc}"}
                            if _date_exact:
                                payload = {"matches": list_matches(conn, qq.get("competition", [None])[0], date_exact=_date_exact), "sync": _sync_info}
                            elif _date_from:
                                payload = {"matches": list_matches(conn, qq.get("competition", [None])[0], date_from=_date_from), "sync": _sync_info}
                            else:
                                from config import local_today as _fb_today3
                                payload = {"matches": list_matches(conn, qq.get("competition", [None])[0], date_exact=_fb_today3().isoformat()), "sync": _sync_info}
                            # Overlay en vivo (tambien en RO): marcadores frescos de ESPN
                            # sin escribir BD, fusionados por provider_match_id.
                            try:
                                from football_connectors import fetch_live_scores as _fls
                                _dates_seen: list = []
                                for _m in payload.get("matches", []):
                                    _d = str(_m.get("match_date") or "")[:10]
                                    if _d and _d not in _dates_seen:
                                        _dates_seen.append(_d)
                                _live_all: dict = {}
                                for _d in _dates_seen[:3]:
                                    _live_all.update(_fls(_d))
                                for _m in payload.get("matches", []):
                                    if _m.get("provider") != "espn":
                                        continue
                                    _ov = _live_all.get(str(_m.get("provider_match_id") or ""))
                                    if _ov:
                                        _m.update(_ov)
                            except Exception:
                                pass
                        else:
                            _mid = qq.get("match_id", [None])[0]
                            if not _mid:
                                _first = list_matches(conn)
                                _mid = _first[0]["id"] if _first else None
                            payload = match_analysis(conn, int(_mid)) if _mid else {"error": "sin partidos de futbol"}
                            if _mid and not READ_ONLY:
                                try:
                                    from football_db import register_match_pick
                                    payload["registered"] = register_match_pick(conn, int(_mid))
                                except Exception:
                                    pass
                    finally:
                        conn.close()
                    self._json(200, payload)
                except KeyError as exc:
                    self._json(404, {"error": str(exc)})
                except Exception as exc:
                    self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
                return
            if parsed.path == "/api/daily_learning":
                query = parse_qs(parsed.query)
                game_date = query.get("date", [None])[0]
                self._json(200, dashboard.get_daily_learning(game_date))
                return
            if parsed.path == "/api/parlays_history":
                query = parse_qs(parsed.query)
                game_date = query.get("date", [None])[0]
                self._json(200, dashboard.get_parlays_history(game_date))
                return
            if parsed.path == "/api/learning_insights":
                query = parse_qs(parsed.query)
                limit = int(query.get("limit", ["12"])[0])
                self._json(200, dashboard.get_learning_insights(limit))
                return
            if parsed.path == "/api/pick_performance":
                query = parse_qs(parsed.query)
                days = int(query.get("days", ["30"])[0])
                market = query.get("market", [None])[0]
                self._json(200, dashboard.get_pick_performance(days, market))
                return
            if parsed.path in ("/", "/nhl"):
                if not _JINJA2_AVAILABLE:
                    self._send(500, b"Jinja2 no disponible", "text/plain; charset=utf-8")
                    return
                try:
                    game_date = parse_qs(parsed.query).get("date", [date.today().isoformat()])[0]
                    games = get_games_for_date(dashboard.db, game_date)
                    # Overlay en vivo (solo lectura) para reflejar marcador/estado reales.
                    overlay = dashboard._live_overlay([game_date])
                    if overlay:
                        for gm in games:
                            live = overlay.get(gm["game_id"])
                            if live:
                                gm["status"] = _norm_status(live.get("status") or gm["status"])
                                gm["home_score"] = live.get("home_score") if live.get("home_score") is not None else gm.get("home_score")
                                gm["away_score"] = live.get("away_score") if live.get("away_score") is not None else gm.get("away_score")
                                gm["period"] = live.get("period") if live.get("period") is not None else gm.get("period")
                                gm["clock"] = live.get("clock") or gm.get("clock")
                    live_games = [
                        {
                            "game_id": gm["game_id"],
                            "away_abbr": gm["away"]["abbr"],
                            "home_abbr": gm["home"]["abbr"],
                            "away_score": gm.get("away_score"),
                            "home_score": gm.get("home_score"),
                            "period": gm.get("period"),
                            "clock": gm.get("clock"),
                            "status": gm.get("status"),
                        }
                        for gm in games
                        if str(gm.get("status") or "").lower()
                        in ("live", "in_progress", "in progress", "progress")
                    ]
                    parleys = build_parleys(games)
                    standings = get_standings(dashboard.db)
                    standings_full = get_full_standings(dashboard.db)
                    stats_table = get_team_stats_table(dashboard.db)
                    perf_history = get_performance_history(dashboard.db)
                    learning = get_learning_insights(dashboard.db)
                    line_movement = [
                        {
                            "matchup": f"{gm['away']['abbr']} @ {gm['home']['abbr']}",
                            "spread": gm.get("spread_line"),
                            "home_fav": (gm.get("spread_line_num") or 0) < 0,
                        }
                        for gm in games
                        if gm.get("spread_line_num") is not None
                    ][:3]
                    html = _JINJA_ENV.get_template("index.html").render(
                        games=games,
                        live_games=live_games,
                        parley_3=parleys["parley_3"],
                        parley_6=parleys["parley_6"],
                        standings=standings,
                        standings_full=standings_full,
                        stats_table=stats_table,
                        perf_history=perf_history,
                        learning=learning,
                        line_movement=line_movement,
                        today=game_date,
                        yesterday=(date.fromisoformat(game_date) - timedelta(days=1)).isoformat(),
                    )
                    self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
                except Exception as exc:
                    LOG.exception("Error renderizando schedule")
                    self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
                return
            path = WEB_DIR / parsed.path.lstrip("/")
            if not path.is_file() or WEB_DIR.resolve() not in path.resolve().parents:
                self._send(404, b"Not found", "text/plain; charset=utf-8")
                return
            content_type = {
                ".html": "text/html; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".js": "application/javascript; charset=utf-8",
                ".svg": "image/svg+xml",
                ".png": "image/png",
                ".ico": "image/x-icon",
            }.get(path.suffix, "application/octet-stream")
            self._send(200, path.read_bytes(), content_type)

        def do_POST(self) -> None:
            # --- Seguridad P0 ---
            client_ip = self.headers.get("CF-Connecting-IP") or (
                self.client_address[0] if self.client_address else ""
            )
            if AUTH_TOKEN:
                provided = self.headers.get("X-Auth-Token") or ""
                if not hmac.compare_digest(provided, AUTH_TOKEN):
                    self._json(403, {"error": "Token inválido o ausente."})
                    return
            if self.path == "/api/admin/reanalyze":
                # Endpoint privado del dueño (sin botón en la UI pública):
                # token propio siempre; en READ_ONLY calcula sin escribir.
                try:
                    _alen = int(self.headers.get("Content-Length") or 0)
                    _abody = json.loads(self.rfile.read(_alen) or b"{}") if _alen else {}
                except Exception:
                    self._json(400, {"error": "JSON inválido."})
                    return
                _code, _payload = _admin_reanalyze_payload(_abody, self.headers)
                self._json(_code, _payload)
                return
            if READ_ONLY:
                self._json(403, {"error": "Servidor en modo solo lectura (MAVERICKS_READ_ONLY=1)."})
                return
            if not _rate_ok(client_ip, self.path):
                self._json(429, {"error": "Demasiadas peticiones; espera un momento."})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 128_000:
                    self._json(413, {"error": "Solicitud demasiado grande."})
                    return
                body = json.loads(self.rfile.read(length) or b"{}")
                if self.path == "/api/lines":
                    self._json(200, dashboard.save_lines(body))
                elif self.path == "/api/injury":
                    self._json(200, dashboard.save_injury(body))
                elif self.path == "/api/parlay":
                    self._json(200, dashboard.calculate_parlay(body))
                elif self.path == "/api/explain":
                    self._json(200, dashboard.explain_pick(body))
                elif self.path == "/api/explain_parlay":
                    self._json(200, dashboard.explain_parlay(body))
                elif self.path == "/api/closing":
                    self._json(200, dashboard.capture_closing(body))
                else:
                    self._json(404, {"error": "Ruta no encontrada."})
            except (ValueError, json.JSONDecodeError) as exc:
                self._json(400, {"error": str(exc)})
            except Exception as exc:
                LOG.exception("Falló una operación del dashboard")
                self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

    return Handler


def _start_periodic_backup(db: "Database", interval_sec: int = 6 * 3600) -> None:
    """Hilo ligero opcional: respaldo WAL seguro periódico con backup_live()
    (valida integrity_check/foreign_key_check/conteos y promueve atómicamente).
    No bloquea lecturas/escrituras activas. Se puede desactivar con
    MAVERICKS_NO_BACKUP=1."""
    import os
    if os.environ.get("MAVERICKS_NO_BACKUP") == "1":
        return

    def _loop():
        while True:
            try:
                time.sleep(max(600, int(interval_sec)))
                path = db.backup_live()
                LOG.info("Respaldo WAL periódico validado -> %s", path)
            except Exception as exc:  # nunca romper el hilo
                LOG.warning("Respaldo periódico falló: %s", exc)

    t = threading.Thread(target=_loop, name="mavericks-backup", daemon=True)
    t.start()


def _start_refresh_loop(dashboard: "Dashboard", interval_sec: int = 8) -> None:
    """Refresco periódico del servidor (independiente del sondeo del navegador).
    Mantiene marcadores/líneas frescos aunque la pestaña esté en segundo plano.
    request_refresh() ya limita la cadencia (6 s en vivo / 20 s programado)."""

    def _loop():
        while True:
            try:
                time.sleep(max(3, int(interval_sec)))
                dashboard.request_refresh()
            except Exception as exc:
                LOG.warning("Refresh loop falló: %s", exc)

    threading.Thread(target=_loop, name="mavericks-refresh", daemon=True).start()


def serve(host: str = "0.0.0.0", port: int = 8765, open_browser: bool = True) -> None:
    dashboard = Dashboard()
    server = ThreadingHTTPServer((host, port), make_handler(dashboard))
    server.daemon_threads = True
    dashboard.request_refresh(force=True)
    _start_periodic_backup(dashboard.db)
    _start_refresh_loop(dashboard)
    url = f"http://{host}:{server.server_port}/"
    LOG.info("%s disponible en %s", APP_NAME, url)
    if READ_ONLY:
        LOG.warning("Modo SOLO LECTURA activo (POST/refresh rechazados con 403)")
    if AUTH_TOKEN:
        LOG.info("Token de autenticación requerido (X-Auth-Token)")
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOG.info("Cerrando servidor local")
    finally:
        server.server_close()
        dashboard.db.close()



def get_matchup_details(db: "Database", game_id: str) -> Dict[str, Any]:
    """
    Obtiene detalles completos de enfrentamiento para un partido específico.
    Devuelve H2H (últimos 10), últimos 10 de cada equipo, y resúmenes.
    """
    from config import normalize_abbr
    
    # Get game info
    game_row = db.query_one("SELECT * FROM games WHERE game_id=?", (game_id,))
    if not game_row:
        return {"h2h_matches": [], "away_last10": [], "home_last10": [], 
                "h2h_summary": {"win_loss": "—", "ats": "—", "ou": "—"},
                "away_summary": {"win_loss": "—", "ats": "—", "ou": "—"},
                "home_summary": {"win_loss": "—", "ats": "—", "ou": "—"}}
    
    home_abbr = normalize_abbr(game_row["home_abbr"])
    away_abbr = normalize_abbr(game_row["away_abbr"])
    game_date = game_row["game_date"]
    
    # Helper: get spread and total for a game
    def get_spread_total(gid: str):
        spread = None
        total = None
        spread_rows = db.query(
            "SELECT line FROM market_lines WHERE game_id=? AND market='spread' AND selection='home'",
            (gid,)
        )
        if spread_rows:
            spread = spread_rows[0]["line"]
        total_rows = db.query(
            "SELECT line FROM market_lines WHERE game_id=? AND market='total' AND selection='over'",
            (gid,)
        )
        if total_rows:
            total = total_rows[0]["line"]
        return spread, total
    
    # Helper: determine ATS result for a team in a game
    def calc_ats(team_abbr: str, home_abbr: str, away_abbr: str, 
                 home_score: int, away_score: int, spread: float) -> str:
        """Returns 'W', 'L', or 'P' for ATS result for the given team."""
        if spread is None:
            return "—"
        # Spread is from home perspective (negative = home favored)
        # If team is home: they cover if home_score + spread > away_score
        # If team is away: they cover if away_score - spread > home_score
        if team_abbr == home_abbr:
            margin = home_score - away_score
        else:
            margin = away_score - home_score
        if abs(margin + spread) < 0.5:  # Push (within 0.5 points)
            return "P"
        return "W" if margin > -spread else "L"
    
    # Helper: determine O/U result
    def calc_ou(home_score: int, away_score: int, total: float) -> str:
        """Returns 'O', 'U', or 'P' for Over/Under."""
        if total is None:
            return "—"
        total_pts = home_score + away_score
        if abs(total_pts - total) < 0.5:
            return "P"
        return "O" if total_pts > total else "U"
    
    # Helper: format ATS display (Covers style)
    def format_ats_display(winner_abbr: str, spread: float, team_abbr: str, 
                           home_abbr: str, away_abbr: str, 
                           home_score: int, away_score: int) -> tuple:
        """Returns (display_str, class_str) for ATS."""
        if spread is None:
            return "—", "ats-push"
        if team_abbr == home_abbr:
            margin = home_score - away_score
        else:
            margin = away_score - home_score
        if abs(margin + spread) < 0.5:
            return f"{team_abbr} 0", "ats-push"
        if margin > -spread:
            # Winner covered
            pts = round(abs(spread), 1)
            return f"{winner_abbr} {pts}", "ats-win"
        else:
            pts = round(abs(spread), 1)
            return f"{winner_abbr} -{pts}", "ats-loss"
    
    # Helper: format O/U display (Covers style)
    def format_ou_display(ou_result: str, total: float) -> tuple:
        """Returns (display_str, class_str) for O/U."""
        if total is None:
            return "—", "ou-push"
        if ou_result == "O":
            return f"o{total}", "ou-over"
        elif ou_result == "U":
            return f"u{total}", "ou-under"
        else:
            return f"{total}", "ou-push"
    
    # 1. H2H Matches (last 10 direct matchups)
    h2h_rows = db.query(
        """SELECT * FROM games WHERE game_date<? AND status='Final' 
           AND ((home_abbr=? AND away_abbr=?) OR (home_abbr=? AND away_abbr=?)) 
           ORDER BY game_date DESC LIMIT 10""",
        (game_date, home_abbr, away_abbr, away_abbr, home_abbr)
    )
    
    h2h_matches = []
    h2h_w = h2h_l = h2h_ats_w = h2h_ats_l = h2h_ats_p = 0
    h2h_o = h2h_u = h2h_p = 0
    
    for h2h in h2h_rows:
        h_home = h2h["home_abbr"]
        h_away = h2h["away_abbr"]
        h_home_score = h2h["home_score"] or 0
        h_away_score = h2h["away_score"] or 0
        
        spread, total = get_spread_total(h2h["game_id"])
        
        winner = h_home if h_home_score > h_away_score else h_away
        result_str = f"{h_away_score} - {h_home_score}"
        
        # ATS from perspective of winner
        ats_result = calc_ats(winner, h_home, h_away, h_home_score, h_away_score, spread)
        
        # O/U
        ou_result = calc_ou(h_home_score, h_away_score, total)
        
        if winner == h_home:
            h2h_w += 1
        else:
            h2h_l += 1
        if ats_result == "W":
            h2h_ats_w += 1
        elif ats_result == "L":
            h2h_ats_l += 1
        elif ats_result == "P":
            h2h_ats_p += 1
        if ou_result == "O":
            h2h_o += 1
        elif ou_result == "U":
            h2h_u += 1
        elif ou_result == "P":
            h2h_p += 1
        
        # Format display fields
        ats_display, ats_class = format_ats_display(winner, spread, winner, h_home, h_away, h_home_score, h_away_score)
        ou_display, ou_class = format_ou_display(ou_result, total)
        
        h2h_matches.append({
            "date": h2h["game_date"],
            "home": h_home,
            "winner_abbr": winner,
            "result": result_str,
            "ats_display": ats_display,
            "ats_class": ats_class,
            "ou_display": ou_display,
            "ou_class": ou_class,
        })
    
    # 2. Last 10 games for each team
    def get_last10(team_abbr: str, exclude_game_id: str):
        rows = db.query(
            """SELECT * FROM games WHERE game_date<? AND status='Final' 
               AND game_id!=? AND (home_abbr=? OR away_abbr=?) 
               ORDER BY game_date DESC LIMIT 10""",
            (game_date, exclude_game_id, team_abbr, team_abbr)
        )
        matches = []
        w = l = ats_w = ats_l = ats_p = o = u = p = 0
        for r in rows:
            r_home = r["home_abbr"]
            r_away = r["away_abbr"]
            r_home_score = r["home_score"] or 0
            r_away_score = r["away_score"] or 0
            is_home = team_abbr == r_home
            opponent = r_away if is_home else r_home
            
            spread, total = get_spread_total(r["game_id"])
            
            # Result
            team_score = r_home_score if is_home else r_away_score
            opp_score = r_away_score if is_home else r_home_score
            result = "W" if team_score > opp_score else "L"
            if result == "W":
                w += 1
            else:
                l += 1
            
            # ATS
            ats_result = calc_ats(team_abbr, r_home, r_away, r_home_score, r_away_score, spread)
            if ats_result == "W":
                ats_w += 1
            elif ats_result == "L":
                ats_l += 1
            elif ats_result == "P":
                ats_p += 1
            
            # O/U
            ou_result = calc_ou(r_home_score, r_away_score, total)
            if ou_result == "O":
                o += 1
            elif ou_result == "U":
                u += 1
            elif ou_result == "P":
                p += 1
            
            # Format display fields
            winner_abbr = team_abbr if result == "W" else opponent
            ats_display, ats_class = format_ats_display(winner_abbr, spread, team_abbr, r_home, r_away, r_home_score, r_away_score)
            ou_display, ou_class = format_ou_display(ou_result, total)
            
            matches.append({
                "date": r["game_date"],
                "opponent": opponent,
                "result": result,
                "ats_display": ats_display,
                "ats_class": ats_class,
                "ou_display": ou_display,
                "ou_class": ou_class,
            })
        summary = {
            "win_loss": f"{w}-{l}",
            "ats": f"{ats_w}-{ats_l}" + (f"-{ats_p}" if ats_p else ""),
            "ou": f"{o}-{u}" + (f"-{p}" if p else ""),
        }
        return matches, summary
    
    away_last10, away_summary = get_last10(away_abbr, game_id)
    home_last10, home_summary = get_last10(home_abbr, game_id)
    
    # H2H Summary
    h2h_summary = {
        "win_loss": f"{h2h_w}-{h2h_l}",
        "ats": f"{h2h_ats_w}-{h2h_ats_l}" + (f"-{h2h_ats_p}" if h2h_ats_p else ""),
        "ou": f"{h2h_o}-{h2h_u}" + (f"-{h2h_p}" if h2h_p else ""),
    }
    
    return {
        "h2h_matches": h2h_matches,
        "away_last10": away_last10,
        "home_last10": home_last10,
        "h2h_summary": h2h_summary,
        "away_summary": away_summary,
        "home_summary": home_summary,
    }


def backfill(days: int = 30) -> Dict[str, Any]:
    """
    Backfill histórico: ingiere y liquida los últimos `days` días (pasados) para
    crecer la muestra de calibración. Respeta congelamiento y 0 duplicados.
    Úsalo: python web_app.py backfill 30
    """
    db = Database()
    connector = DataConnector(db)
    today = local_today()
    settled_total = 0
    per_day = []
    try:
        for i in range(1, max(1, int(days)) + 1):
            d = (today - timedelta(days=i)).isoformat()
            try:
                connector.refresh_scores(d, days=1)
            except Exception as exc:
                LOG.debug("backfill %s falló: %s", d, exc)
            res = settle_predictions(db)
            settled_total += int(res.get("settled") or 0)
            per_day.append({"date": d, "settled": res.get("settled")})
        # Recalibrar una vez con toda la muestra nueva (walk-forward).
        cal = calibrate(db)
        return {"ok": True, "days": int(days), "settled": settled_total,
                "per_day": per_day, "calibration": {"ok": cal.get("ok"),
                "activated": cal.get("activated"), "n": cal.get("n")}}
    finally:
        db.close()


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "backfill":
        n = int(sys.argv[2]) if len(sys.argv) > 2 else 30
        out = backfill(n)
        print("Backfill:", out)
    else:
        serve()
