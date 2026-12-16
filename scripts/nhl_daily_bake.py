#!/usr/bin/env python3
"""Hornea `nhl_slim.db` diariamente (uso local y GitHub Actions).

Secuencia (fechas en MAVERICKS_TZ=America/Caracas por defecto):
1. `run_engine.py nhl <ayer> --slim` — sincroniza, liquida snapshots de
   Finales y exporta slim.
2. `run_engine.py nhl <hoy> --slim` — analiza hoy sobre la misma BD
   acumulada y re-exporta la slim definitiva para Render READ_ONLY.

Con `--tomorrow` se añade además el análisis de mañana. Con
`--dry-run` solo se imprimen los comandos (no ejecuta nada).
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tzutil import local_today  # noqa: E402


def dates_for(today: date) -> dict:
    return {
        "ayer": today - timedelta(days=1),
        "hoy": today,
        "manana": today + timedelta(days=1),
    }


def build_commands(dates: dict, include_tomorrow: bool = False) -> list:
    cmds = [
        [sys.executable, "run_engine.py", "nhl", dates["ayer"].isoformat(), "--slim"],
        [sys.executable, "run_engine.py", "nhl", dates["hoy"].isoformat(), "--slim"],
    ]
    if include_tomorrow:
        cmds.append([sys.executable, "run_engine.py", "nhl", dates["manana"].isoformat(), "--slim"])
    return cmds


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Hornea nhl_slim.db (ayer + hoy, America/Caracas)")
    parser.add_argument("--dry-run", action="store_true", help="Solo imprimir los comandos")
    parser.add_argument("--date", default=None, help="Fecha 'hoy' YYYY-MM-DD (default: hoy en MAVERICKS_TZ)")
    parser.add_argument("--tomorrow", action="store_true", help="Incluir también el análisis de mañana")
    args = parser.parse_args(argv)

    today = date.fromisoformat(args.date) if args.date else local_today()
    dates = dates_for(today)
    commands = build_commands(dates, include_tomorrow=args.tomorrow)
    for cmd in commands:
        print("+ " + " ".join(cmd), flush=True)
        if not args.dry_run:
            subprocess.run(cmd, check=True)
    if args.dry_run:
        print(f"[dry-run] {len(commands)} comando(s) sin ejecutar (ayer={dates['ayer']}, hoy={dates['hoy']}, manana={dates['manana']})")
    else:
        print(f"=== NHL daily bake listo (hoy={dates['hoy']}) ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
