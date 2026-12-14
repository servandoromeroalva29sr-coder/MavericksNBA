# -*- coding: utf-8 -*-
"""
MAVERICKS · Agente de IA (solo lectura).
Diagnostica calidad de datos, calibración y rendimiento, y genera sugerencias.
Opcional: usa un LLM compatible OpenAI si OPENAI_API_KEY está definido; si no,
devuelve un resumen basado en reglas. Nunca muta datos congelados.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Dict, List

from training_engine import calibration_metrics, walk_forward_eval, market_confidence_factors


def _data_quality(db) -> Dict[str, Any]:
    def one(sql, args=()):
        r = db.query_one(sql, args) if hasattr(db, "query_one") else None
        return (r or {}).get("c", 0) if r else 0
    dup_games = one("SELECT COUNT(*) c FROM (SELECT game_date,home_abbr,away_abbr,COUNT(*) n FROM games GROUP BY game_date,home_abbr,away_abbr HAVING n>1)")
    dup_preds = one("SELECT COUNT(*) c FROM (SELECT game_id,COUNT(*) n FROM predictions GROUP BY game_id HAVING n>1)")
    final_unsettled = one("SELECT COUNT(*) c FROM predictions p JOIN games g ON g.game_id=p.game_id WHERE lower(g.status)='final' AND p.settled=0")
    closing = one("SELECT COUNT(*) c FROM predictions WHERE closing_spread IS NOT NULL OR closing_total IS NOT NULL")
    return {"duplicados_games": dup_games, "duplicados_predictions": dup_preds,
            "final_sin_liquidar": final_unsettled, "con_cierre": closing}


def _llm_narrative(prompt: str) -> str | None:
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        return None
    try:
        import requests
        base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        model = os.environ.get("MAVERICKS_LLM_MODEL", "gpt-4o-mini")
        r = requests.post(
            base + "/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": model, "temperature": 0.3,
                  "messages": [{"role": "user", "content": prompt}]},
            timeout=30,
        )
        if r.status_code == 200:
            return r.json()["choices"][0]["message"]["content"]
    except Exception:
        return None
    return None


def master_agent(db) -> Dict[str, Any]:
    dq = _data_quality(db)
    cal = calibration_metrics(db)
    wf = walk_forward_eval(db)
    mf = market_confidence_factors(db)
    try:
        from training_engine import performance_report
        perf = performance_report(db).get("summary", {})
    except Exception:
        perf = {}

    suggestions: List[str] = []
    if dq["duplicados_games"] or dq["duplicados_predictions"]:
        suggestions.append("Hay duplicados: ejecutar dedupe/canonicalización.")
    if dq["final_sin_liquidar"]:
        suggestions.append(f"{dq['final_sin_liquidar']} finales sin liquidar: correr settle.")
    if (cal.get("n") or 0) < 40:
        suggestions.append("Muestra corta (<40): priorizar Log Loss/CLV, no sobreajustar.")
    if cal.get("ece") is not None and cal["ece"] > 0.10:
        suggestions.append("ECE alto: revisar calibración (Platt) con más datos.")
    if not suggestions:
        suggestions.append("Sistema estable; seguir acumulando muestra diaria.")

    narrative = _llm_narrative(
        "Eres un analista cuantitativo NBA. Resume en 3 frases el estado del sistema y "
        f"recomienda mejoras con estos datos: quality={dq}, calibration={cal}, walk_forward={wf}, "
        f"market_confidence={mf}, performance={perf}."
    )

    return _json_safe({
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "data_quality": dq,
        "calibration": {k: cal.get(k) for k in ("n", "log_loss", "brier", "ece", "method", "small_sample")},
        "walk_forward": {"eligible": wf.get("eligible"), "n": wf.get("n"), "test": wf.get("test")},
        "market_confidence": mf,
        "suggestions": suggestions,
        "narrative": narrative,
        "llm": bool(os.environ.get("OPENAI_API_KEY")),
    })


def _json_safe(v):
    try:
        import json
        return json.loads(json.dumps(v, default=str))
    except Exception:
        return v


def maintain(db) -> Dict[str, Any]:
    """
    Mantenimiento autónomo SEGURO (solo lectura/escritura de datos, nunca código):
    - Liquida finales pendientes (settle_predictions).
    - Captura cierre de programados (capture_closing_for_scheduled).
    - Devuelve el reporte del agente (calidad/calibración/sugerencias).
    Respeta congelamiento (live/final no se recalculan).
    """
    actions = {}
    try:
        from training_engine import settle_predictions
        actions["settled"] = (settle_predictions(db) or {}).get("settled")
    except Exception as exc:
        actions["settle_error"] = str(exc)
    try:
        # capture_closing_for_scheduled devuelve int (lineas copiadas);
        # se acepta tambien dict legacy con clave "updated".
        _closed = db.capture_closing_for_scheduled()
        actions["closing"] = _closed if isinstance(_closed, int) else (_closed or {}).get("updated")
    except Exception as exc:
        actions["closing_error"] = str(exc)
    rep = master_agent(db)
    rep["last_actions"] = actions
    return rep