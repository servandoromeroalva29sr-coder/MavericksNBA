#!/usr/bin/env python3
"""MAVERICKS · Pipeline automático de picks (NBA, NHL, Fútbol).

Tres fases ejecutadas por GitHub Actions cada 2 horas:

  1. FREEZE   → congela picks de partidos `pre` con odds reales
                (is_frozen=1, frozen_source='bake')
  2. WATCH    → vigila bajas/lesiones/porteros/líneas en partidos `pre`;
                si cambia algo relevante, reanálisis solo ese juego y
                registra auditoría de diff
  3. SETTLE   → liquida partidos `post` (Ganado/Perdido/Push) y exporta
                slims nba_slim.db / nhl_slim.db

Uso local:
    python scripts/auto_pipeline.py --all
    python scripts/auto_pipeline.py --mode freeze
    python scripts/auto_pipeline.py --mode watch
    python scripts/auto_pipeline.py --mode settle
    python scripts/auto_pipeline.py --date 2026-12-17 --all

Respeta MAVERICKS_TZ=America/Caracas. No toca lógica de negocio salvo lo
estrictamente necesario para automatización."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from tzutil import local_today  # noqa: E402


def _dates_for(today: date) -> dict:
    return {
        "hoy": today.isoformat(),
        "manana": (today + timedelta(days=1)).isoformat(),
        "ayer": (today - timedelta(days=1)).isoformat(),
    }


def _run(cmd: list[str], description: str) -> int:
    print(f"+ {description}", flush=True)
    print(f"  $ {' '.join(cmd)}", flush=True)
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.stdout:
        print(res.stdout, end="")
    if res.stderr:
        print(res.stderr, end="")
    if res.returncode != 0:
        print(f"  !! {description} falló (código {res.returncode})", flush=True)
    return res.returncode


def _env_with_tz() -> dict:
    env = os.environ.copy()
    env.setdefault("MAVERICKS_TZ", "America/Caracas")
    env["MAVERICKS_NO_BACKUP"] = "1"
    return env


def freeze(mode: str, dates: dict, env: dict) -> int:
    """Congela picks de partidos pre con odds reales."""
    codes: int = 0
    for sport_arg, sport_name in (("nhl", "NHL"), ("", "NBA")):
        for d in (dates["hoy"], dates["manana"]):
            cmd = [sys.executable, "run_engine.py"]
            if sport_arg:
                cmd += [sport_arg]
            cmd += [d, "--slim", "--freeze-only"]
            rc = _run(cmd, f"{sport_name} FREEZE {d}")
            codes |= rc
    return codes


def watch(dates: dict, env: dict) -> int:
    """Revisa cambios en lesiones/líneas y reanálisis pre afectados."""
    codes: int = 0
    for sport_arg, sport_name in (("nhl", "NHL"), ("", "NBA")):
        for d in (dates["hoy"], dates["manana"], dates["ayer"]):
            cmd = [sys.executable, "run_engine.py"]
            if sport_arg:
                cmd += [sport_arg]
            cmd += [d, "--slim", "--watch-only"]
            rc = _run(cmd, f"{sport_name} WATCH {d}")
            codes |= rc
    return codes


def settle(dates: dict, env: dict) -> int:
    """Liquida partidos post y exporta slims."""
    codes: int = 0
    # NHL settle (run_engine ya llama a settle_finished)
    cmd = [sys.executable, "run_engine.py", "nhl", dates["ayer"], "--slim"]
    rc = _run(cmd, f"NHL SETTLE {dates['ayer']}")
    codes |= rc

    # NBA settle
    cmd = [sys.executable, "run_engine.py", dates["ayer"], "--slim"]
    rc = _run(cmd, f"NBA SETTLE {dates['ayer']}")
    codes |= rc
    return codes


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Pipeline automático de picks MAVERICKS")
    parser.add_argument("--mode", choices=["freeze", "watch", "settle", "all"], default="all")
    parser.add_argument("--date", default=None, help="Fecha base YYYY-MM-DD (default: hoy en MAVERICKS_TZ)")
    args = parser.parse_args(argv)

    today = date.fromisoformat(args.date) if args.date else local_today()
    dates = _dates_for(today)
    env = _env_with_tz()

    print("=== MAVERICKS AUTO PIPELINE ===", flush=True)
    print(f"Fecha base: {dates['hoy']} (hoy), {dates['manana']} (mañana), {dates['ayer']} (ayer)", flush=True)
    print(f"TZ: {env.get('MAVERICKS_TZ')}", flush=True)
    print(f"Modo: {args.mode}", flush=True)

    codes: int = 0
    if args.mode in ("freeze", "all"):
        print("\n--- FASE 1: FREEZE ---", flush=True)
        codes |= freeze(args.mode, dates, env)
    if args.mode in ("watch", "all"):
        print("\n--- FASE 2: WATCH ---", flush=True)
        codes |= watch(dates, env)
    if args.mode in ("settle", "all"):
        print("\n--- FASE 3: SETTLE ---", flush=True)
        codes |= settle(dates, env)

    print(f"\n=== PIPELINE TERMINADO (códigos de error: {codes}) ===", flush=True)
    return 0 if codes == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
