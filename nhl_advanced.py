# -*- coding: utf-8 -*-
"""Adaptador OPCIONAL de métricas avanzadas NHL reales (xG/Corsi/HDCF/GSAx).

Configuración por entorno:
- `MAVERICKS_NHL_ADVANCED_SOURCE`: `none` (default), `moneypuck`, `nst`
  o `custom`.
- `MAVERICKS_NHL_ADVANCED_URL`: endpoint JSON propio con forma
  `{ "BOS": {"xgf_pg": ..., "xga_pg": ..., "corsi_pct": ..., "pdo": ...,
  "pp_pct": ..., "pk_pct": ..., "hdcf_pct": ..., "goalies": {"Nombre": {"gsax": ...}}},
  ... }` (también acepta lista `[{team_abbr|abbr|team, ...}]`).

Sin URL configurada, o ante cualquier fallo/timeout (≤4s), devuelve
None/vacío y el motor degrada a los proxies ESPN existentes
(`metrics_source="proxy"`) sin romper ni bloquear el render. En
READ_ONLY solo usa caché en memoria (nunca escribe disco/BD).
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any, Dict, Optional

LOG = logging.getLogger("mavericks.nhl_advanced")

_CACHE: Dict[str, Any] = {}
CACHE_TTL_SEC = 3600


def advanced_source() -> str:
    return (os.environ.get("MAVERICKS_NHL_ADVANCED_SOURCE") or "none").strip().lower()


def _fetch_payload(url: str) -> Any:
    """Fetch corto del endpoint configurado; None ante cualquier fallo."""
    try:
        from data_connectors import fetch_json_backoff

        return fetch_json_backoff(url, source="nhl-advanced", timeout=4.0, max_attempts=1)
    except Exception as exc:  # red, JSON, circuit breaker…: degradar
        LOG.debug("Fuente avanzada NHL no disponible (%s): %s", url, exc)
        return None


def _normalize(payload: Any) -> Dict[str, Dict[str, Any]]:
    """Normaliza dict-por-equipo o lista a {ABBR: métricas} con claves del motor."""
    out: Dict[str, Dict[str, Any]] = {}

    def _one(abbr: Any, raw: Any) -> None:
        if not isinstance(raw, dict):
            return
        key = str(abbr or raw.get("team_abbr") or raw.get("abbr") or raw.get("team") or "").upper()
        if not key:
            return
        item: Dict[str, Any] = {}
        for src, dst in (
            ("xgf_pg", "xgf_pg"), ("xgf60", "xgf_pg"), ("xgf", "xgf_pg"),
            ("xga_pg", "xga_pg"), ("xga60", "xga_pg"), ("xga", "xga_pg"),
            ("corsi_pct", "corsi_pct"), ("cf_pct", "corsi_pct"), ("corsi", "corsi_pct"),
            ("fenwick_pct", "fenwick_pct"), ("ff_pct", "fenwick_pct"),
            ("hdcf_pct", "hdcf_pct"), ("pdo", "pdo"),
            ("pp_pct", "pp_pct"), ("pk_pct", "pk_pct"),
        ):
            if raw.get(src) is not None:
                item[dst] = raw[src]
        if isinstance(raw.get("goalies"), dict):
            item["goalies"] = raw["goalies"]
        if item:
            out[key] = item

    if isinstance(payload, dict):
        # Puede venir anidado bajo una clave (data/teams/metrics).
        for nest_key in ("data", "teams", "metrics"):
            if isinstance(payload.get(nest_key), (dict, list)):
                return _normalize(payload[nest_key])
        for abbr, raw in payload.items():
            _one(abbr, raw)
    elif isinstance(payload, list):
        for raw in payload:
            if isinstance(raw, dict):
                _one(None, raw)
    return out


def get_advanced_metrics(abbr: str, fetcher=None) -> Optional[Dict[str, Any]]:
    """Métricas reales del equipo o None (→ el motor usa proxies ESPN).

    `fetcher` es inyectable para tests: callable(url) -> payload crudo.
    """
    source = advanced_source()
    if source not in ("moneypuck", "nst", "custom"):
        return None
    url = (os.environ.get("MAVERICKS_NHL_ADVANCED_URL") or "").strip()
    if not url:
        return None
    abbr_u = str(abbr or "").upper()
    cache_key = f"{source}|{url}|{abbr_u}"
    hit = _CACHE.get(cache_key)
    if hit is not None and time.monotonic() < hit[0]:
        return hit[1]
    try:
        payload = (fetcher or _fetch_payload)(url)
    except Exception:
        return None
    normalized = _normalize(payload)
    result = normalized.get(abbr_u)
    _CACHE[cache_key] = (time.monotonic() + CACHE_TTL_SEC, result)
    return result


def goalie_gsax_from_advanced(advanced: Optional[Dict[str, Any]], goalie_name: str) -> Optional[float]:
    """GSAx real del portero si la fuente externa lo trae por nombre."""
    if not advanced or not goalie_name:
        return None
    goalies = advanced.get("goalies")
    if not isinstance(goalies, dict):
        return None
    entry = goalies.get(goalie_name)
    if not isinstance(entry, dict):
        return None
    value = entry.get("gsax_proxy", entry.get("gsax"))
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None
