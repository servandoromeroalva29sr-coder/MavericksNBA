# -*- coding: utf-8 -*-
"""Zona horaria única de la app (helper compartido, sin dependencias NBA).

Fuente: env `MAVERICKS_TZ`; default `America/Caracas` (fallback seguro
UTC-4 fijo si zoneinfo no está disponible, con warning). Las horas de
partido se convierten desde el instante UTC de la fuente a esta zona
para etiqueta y agrupación por fecha local.
"""
from __future__ import annotations

import logging
import os
from datetime import date, datetime, timedelta, timezone
from typing import Optional

LOG = logging.getLogger("mavericks.tz")

DEFAULT_TZ_NAME = "America/Caracas"
FALLBACK_TZ = timezone(timedelta(hours=-4))  # UTC-4 fijo (Caracas sin DST)


def get_tz():
    """Zona horaria configurada (MAVERICKS_TZ o America/Caracas)."""
    name = os.environ.get("MAVERICKS_TZ") or DEFAULT_TZ_NAME
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception as exc:  # zoneinfo ausente o zona desconocida
        LOG.warning("MAVERICKS_TZ=%s no disponible (%s); fallback UTC-4 fijo", name, exc)
        return FALLBACK_TZ


def local_today(tz=None) -> date:
    """Fecha actual en la zona configurada."""
    return datetime.now(tz or get_tz()).date()


def parse_instant_utc(value) -> Optional[datetime]:
    """Parsea un instante ISO a datetime aware en UTC.

    Acepta sufijo Z, offsets explícitos y naive. Los naive guardados por
    los conectores son hora pared del servidor de sincronización
    (MAVERICKS_TZ en este proyecto), así que se interpretan en esa zona
    —no como UTC— para que las etiquetas no se desplacen al servir la
    slim desde un contenedor UTC. Devuelve None si no es parseable."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=get_tz())
    return dt.astimezone(timezone.utc)


def local_date_of(value, tz=None) -> Optional[date]:
    """Fecha local (MAVERICKS_TZ) de un instante ISO/datetime."""
    instant = parse_instant_utc(value)
    if instant is None:
        return None
    return instant.astimezone(tz or get_tz()).date()


def _offset_label(dt_local: datetime) -> str:
    offset = dt_local.utcoffset() or timedelta(0)
    total_min = int(offset.total_seconds() // 60)
    sign = "+" if total_min >= 0 else "-"
    total_min = abs(total_min)
    hh, mm = divmod(total_min, 60)
    if mm:
        return f"UTC{sign}{hh}:{mm:02d}"
    return f"UTC{sign}{hh}"


def format_start_label(value, tz=None) -> str:
    """'8:00 p.m. (UTC-4)' para un instante ISO; '' si no es parseable."""
    instant = parse_instant_utc(value)
    if instant is None:
        return ""
    local = instant.astimezone(tz or get_tz())
    h12 = local.hour % 12 or 12
    suffix = "p.m." if local.hour >= 12 else "a.m."
    return f"{h12}:{local.strftime('%M')} {suffix} ({_offset_label(local)})"


def local_naive_iso(value, tz=None) -> Optional[str]:
    """Instante convertido a la zona local como ISO naive (compat. BD)."""
    instant = parse_instant_utc(value)
    if instant is None:
        return None
    return instant.astimezone(tz or get_tz()).strftime("%Y-%m-%dT%H:%M:%S")
