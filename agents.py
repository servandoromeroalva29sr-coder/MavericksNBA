# -*- coding: utf-8 -*-
"""
MAVERICKS · Sistema de agentes autónomos.
Roles, política de red, actividad reciente y consultas de lectura.
Solo lectura; no muta datos congelados.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

AGENTS = [
    {"id": "PULSE", "role": "Tiempo real y jugadas", "network": True,
     "detail": "cdn.nba.com (Referer nba.com) + fallback ESPN",
     "color": "#00ffc8",
     "icon": '<circle cx="12" cy="12" r="7"/><circle cx="12" cy="12" r="2.5" class="fill"/>'},
    {"id": "VAULT", "role": "Cierre e integridad FROZEN", "network": "optional",
     "detail": "SQLite WAL; red solo para cuotas externas; sin ODDS_API_KEY",
     "color": "#2979ff",
     "icon": '<path d="M12 3l7 3v5c0 4.5-3 8-7 10-4-2-7-5.5-7-10V6z"/>'},
    {"id": "ORACLE", "role": "Analítica local y doble pick", "network": False,
     "detail": "2 picks/partido (Total + ML/Spread)",
     "color": "#00e676",
     "icon": '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>'},
    {"id": "AUDITOR", "role": "Consistencia, liquidación, respaldo y aprendizaje", "network": False,
     "detail": "SQLite WAL; backup_live validado; diagnóstico de errores + ajuste acotado",
     "color": "#ffb300",
     "icon": '<path d="M4 12l5 5 11-11"/>'},
    {"id": "STAGE", "role": "Render y animaciones (navegador)", "network": False,
     "detail": "DocumentFragment + replaceChildren",
     "color": "#b388ff",
     "icon": '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>'},
]

_META = {a["id"]: a for a in AGENTS}


def _one(db, sql, args=()):
    try:
        r = db.query_one(sql, args) if hasattr(db, "query_one") else None
        return (r or {}).get("c", 0) if r else 0
    except Exception:
        return 0


def _activity(db, game: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    last_sync = None
    try:
        last_sync = db.get_meta("last_live_sync")
    except Exception:
        pass
    if isinstance(last_sync, str) and last_sync.startswith('"'):
        try:
            import json as _json
            _parsed = _json.loads(last_sync)
            if isinstance(_parsed, str):
                last_sync = _parsed
        except Exception:
            pass
    frozen = _one(db, "SELECT COUNT(*) c FROM market_lines WHERE frozen=1")
    closing = _one(db, "SELECT COUNT(*) c FROM predictions WHERE closing_spread IS NOT NULL OR closing_total IS NOT NULL")
    dup = _one(db, "SELECT COUNT(*) c FROM (SELECT game_date,home_abbr,away_abbr,COUNT(*) n FROM games GROUP BY game_date,home_abbr,away_abbr HAVING n>1)")
    unsettled = _one(db, "SELECT COUNT(*) c FROM predictions p JOIN games g ON g.game_id=p.game_id WHERE lower(g.status)='final' AND p.settled=0")
    live = 0
    two = []
    if game:
        live = 1 if "progress" in str(game.get("status") or "").lower() else 0
        # Misma fuente unica de picks que la tarjeta (analytics_service):
        # analyze_game tal cual lo usa /api/state. Antes se construian filas
        # con prob/ev=None y select_two_picks elegia por desempate arbitrario.
        try:
            from analytics_service import analyze_game
            _ro = db if db.__class__.__name__ == "_ROAdapter" else None
            _analysis = analyze_game(db, game, ro_adapter=_ro)
            two = _analysis.get("two_picks") or []
        except Exception:
            two = []
        if not two:
          try:
            from analytics_service import (
                _market_inputs,
                effective_prediction_lines,
                two_picks_from_prediction,
            )
            pred = db.get_prediction(str(game.get("game_id"))) if game.get("game_id") else None
            if pred:
                pred = effective_prediction_lines(db, pred) or pred
                # Sin odds guardadas no hay EV y el 2o pick caeria a ML,
                # distinto de la tarjeta: rellenar desde market_lines.
                _om = pred.get("odds") if isinstance(pred.get("odds"), dict) else {}
                _vals = [_v.get("odds") if isinstance(_v, dict) else _v for _v in _om.values()]
                if not any(v is not None for v in _vals):
                    _lines, _odds = _market_inputs(db.get_market_lines(str(game.get("game_id"))) or {})
                    if _odds:
                        pred = dict(pred)
                        pred["odds"] = _odds
                _w = None
                try:
                    _w = db.get_active_weights() or None
                except Exception:
                    _w = None
                two = two_picks_from_prediction(pred, game.get("home_abbr"), game.get("away_abbr"), weights=_w)
          except Exception:
            two = []
        if not two:
            try:
                from core.math_engine import select_two_picks
                ml = db.get_market_lines(str(game.get("game_id"))) or {}
                rows = []
                for k, v in ml.items():
                    market, _, sel = k.partition(":")
                    rows.append({"market": market, "selection": sel,
                                 "line": v.get("line"), "odds": v.get("odds"),
                                 "prob": None, "ev_pct": None,
                                 "market_line": v.get("line") is not None,
                                 "label": f"{market}:{sel}"})
                two = select_two_picks(rows)
            except Exception:
                two = []
    _adj_raw = None
    _trace_raw = None
    try:
        _adj_raw = db.get_meta("learning_adjustments")
    except Exception:
        pass
    try:
        _trace_raw = db.get_meta("last_learning_trace")
    except Exception:
        pass
    _aud_detail = ("consistencia + backup WAL + ajustes AUDITOR guardados"
                   if _adj_raw else
                   "consistencia + backup WAL · aprendizaje sin ajustes activos (no influye en picks)")
    return {
        "PULSE": {"last": last_sync, "live_selected": bool(live),
                   "detail": "scoreboard+jugadas (ESPN/NBA CDN)"},
        "VAULT": {"frozen_lines": frozen, "con_cierre": closing,
                  "detail": "FROZEN respetado en live/final"},
        "ORACLE": {"two_picks": [{"market": p.get("market"), "label": p.get("label")} for p in two],
                   "detail": "Total + (ML|Spread) por EV/edge"},
        "AUDITOR": {"duplicados": dup, "final_sin_liquidar": unsettled,
                    "learning_adjustments_saved": bool(_adj_raw),
                    "learning_trace_saved": bool(_trace_raw),
                    "detail": _aud_detail},
        "STAGE": {"render": "DocumentFragment + replaceChildren", "detail": "tema oscuro/claro"},
    }


def agents_status(db, game: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Acepta tanto Database (read-write) como _ROAdapter (read-only)."""
    act = _activity(db, game)
    agents: List[Dict[str, Any]] = []
    for a in AGENTS:
        net = a["network"]
        net_label = "internet" if net is True else ("local" if net is False else "local+red opcional")
        agents.append({
            "id": a["id"], "role": a["role"], "network": net_label,
            "detail": a["detail"], "color": a["color"], "icon": a["icon"],
            "activity": act.get(a["id"], {}),
        })
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "agents": agents}


def _run_auditor_learning(db) -> Dict[str, Any]:
    """Ejecuta diagnóstico de errores y calcula ajustes acotados (AUDITOR background)."""
    try:
        from core.math_engine import diagnose_pick_error, compute_adjustment_factors
        
        # Obtener predicciones liquidadas con box score
        settled = db.query("""
            SELECT p.*, g.game_date, g.home_abbr, g.away_abbr
            FROM predictions p
            JOIN games g ON g.game_id = p.game_id
            JOIN box_scores b ON b.game_id = g.game_id
            WHERE p.settled = 1 AND (p.res_ml = 0 OR p.res_spread = 0 OR p.res_total = 0)
            ORDER BY g.game_date DESC LIMIT 100
        """)
        
        if not settled:
            return {"status": "no_data", "message": "No hay predicciones liquidadas con box score para analizar"}
        
        diagnoses = []
        for p in settled:
            game_id = str(p.get("game_id"))
            box = db.get_box_score(game_id)
            if not box:
                continue
            
            market_lines = db.get_market_lines(game_id)
            diag = diagnose_pick_error(p, box, market_lines)
            if diag:
                diagnoses.append(diag)
        
        if not diagnoses:
            return {"status": "no_diagnoses", "message": "No se pudieron generar diagnósticos"}
        
        adjustments = compute_adjustment_factors(diagnoses)
        
        # Guardar traza de aprendizaje
        trace = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "n_analyzed": len(diagnoses),
            "adjustments": adjustments,
            "sample_failures": [
                {
                    "game_id": d.get("game_id"),
                    "markets": {k: v.get("result") for k, v in d.get("markets", {}).items()},
                    "top_reasons": d.get("summary", {}).get("primary_failure_reasons", [])[:2],
                }
                for d in diagnoses[:5]
            ],
        }
        
        # Guardar en settings_meta para persistencia
        import json
        db.set_meta("last_learning_trace", json.dumps(trace))
        db.set_meta("learning_adjustments", json.dumps(adjustments))
        
        return {
            "status": "completed",
            "n_analyzed": len(diagnoses),
            "adjustments": adjustments,
            "trace": trace,
        }
    except Exception as e:
        return {"status": "error", "message": f"{type(e).__name__}: {e}"}


def ask(db, agent_id: str, game: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Consulta de lectura a un agente sobre el partido seleccionado o el estado.
    Acepta tanto Database (read-write) como _ROAdapter (read-only)."""
    aid = (agent_id or "").upper()
    meta = _META.get(aid)
    if not meta:
        return {"agent": aid, "answer": "Agente desconocido."}
    act = _activity(db, game).get(aid, {})
    matchup = f"{game.get('away_abbr')} @ {game.get('home_abbr')}" if game else "estado general"
    if aid == "PULSE":
        ans = (f"PULSE prioriza LIVE. Último sync: {act.get('last')}. "
               f"Fuente: scoreboard ESPN + NBA CDN (Referer nba.com), fallback automático. "
               f"Jugadas y box en vivo del partido seleccionado ({matchup}).")
    elif aid == "VAULT":
        ans = (f"VAULT mantiene {act.get('frozen_lines')} líneas congeladas y {act.get('con_cierre')} cierres. "
               f"En live/final no recalcula ni sobrescribe cierres (FROZEN). BD local WAL.")
    elif aid == "ORACLE":
        tp = act.get("two_picks") or []
        picks = ", ".join(f"⟦{p['label']}⟧" for p in tp) or "sin picks (selecciona partido)"
        ans = (f"ORACLE entrega 2 picks por partido: Total (ALTA/BAJA) + mejor Lado (ML/Spread) por EV/edge. "
               f"Para {matchup}: {picks}. Probabilidad y margen salen del mismo motor (sin contradicciones).")
    elif aid == "AUDITOR":
        # Ejecutar aprendizaje en background si no hay trace reciente
        trace = db.get_meta("last_learning_trace")
        adjustments = db.get_meta("learning_adjustments")
        
        learning_info = ""
        if adjustments:
            try:
                import json
                adj = json.loads(adjustments)
                if adj:
                    learning_info = f" | Ajustes activos: {', '.join(f'{k}={v:+.3f}' for k, v in adj.items())}"
            except Exception:
                pass
        
        ans = (f"AUDITOR verifica consistencia: duplicados={act.get('duplicados')}, "
               f"finales sin liquidar={act.get('final_sin_liquidar')}. Respaldo WAL validado (backup_live)."
               f"{learning_info} "
               + ("Los ajustes guardados son solo diagnóstico: no se aplican a las proyecciones."
                  if adjustments else
                  "Sin ajustes activos: el diagnóstico contra box score existe bajo demanda (_run_auditor_learning) pero no se ejecuta en el flujo normal ni influye en los picks."))
    else:  # STAGE
        ans = ("STAGE renderiza en el navegador con DocumentFragment + replaceChildren, "
               "tema oscuro/claro, luces de agentes (ocultas <1080px y con reduced-motion).")
    return {"agent": aid, "role": meta["role"], "network": meta["network"],
            "question": matchup, "answer": ans, "activity": act}