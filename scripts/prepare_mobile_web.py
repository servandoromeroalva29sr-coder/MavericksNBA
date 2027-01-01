"""Prepare an evaluated, snapshot-backed web directory for Capacitor."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
JINJA_MARKERS = re.compile(r"\{%|\{\{")


def prepare_mobile_web(
    source_dir: Path,
    snapshot_path: Path,
    output_dir: Path,
) -> Path:
    """Copy web assets and render index.html without changing the desktop PWA."""
    source_dir = source_dir.resolve()
    snapshot_path = snapshot_path.resolve()
    output_dir = output_dir.resolve()
    if source_dir == output_dir or source_dir in output_dir.parents:
        raise ValueError("La salida móvil debe estar fuera de web/ para preservar la PWA de escritorio.")

    snapshot: Dict[str, Any] = json.loads(snapshot_path.read_text(encoding="utf-8"))
    nba = snapshot.get("nba")
    if (
        not isinstance(snapshot.get("date"), str)
        or not isinstance(nba, dict)
        or not isinstance(nba.get("games"), list)
    ):
        raise ValueError(f"Snapshot móvil inválido: {snapshot_path}")

    # Use the same Jinja environment and filters as the desktop HTTP renderer.
    from web_app import _JINJA_ENV

    if _JINJA_ENV is None:
        raise RuntimeError("Jinja2 no está disponible; no se puede preparar webDir para Capacitor.")

    performance = {
        "metrics": {},
        "accuracy": 0,
        "hits": 0,
        "misses": 0,
        "total": 0,
        "history": [],
    }
    rendered = _JINJA_ENV.get_template("index.html").render(
        games=[],
        live_games=[],
        parley_3=[],
        parley_6=[],
        standings=[],
        standings_full=[],
        stats_table=[],
        perf_history=performance,
        learning=[],
        line_movement=[],
        today=snapshot["date"],
        yesterday=snapshot["date"],
    )
    if JINJA_MARKERS.search(rendered):
        raise ValueError("La plantilla móvil todavía contiene expresiones Jinja sin renderizar.")

    # app.js loads this exact snapshot and paints the NBA cards in the WebView.
    shutil.copytree(source_dir, output_dir, dirs_exist_ok=True)
    snapshot_output = output_dir / "assets" / "mobile-snapshot.json"
    snapshot_output.parent.mkdir(parents=True, exist_ok=True)
    if snapshot_path != snapshot_output.resolve():
        shutil.copy2(snapshot_path, snapshot_output)
    (output_dir / "index.html").write_text(rendered, encoding="utf-8")
    return output_dir / "index.html"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT / "web")
    parser.add_argument(
        "--snapshot",
        type=Path,
        default=ROOT / "web" / "assets" / "mobile-snapshot.json",
    )
    parser.add_argument("--output", type=Path, default=ROOT / "mobile" / "web-build")
    args = parser.parse_args()

    index_path = prepare_mobile_web(args.source, args.snapshot, args.output)
    print(f"webDir móvil preparado: {index_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
