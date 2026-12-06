"""MAVERICKS Â| Runner de SOMBRA (Paso 2).

Ejecuta el motor de sombra para una fecha y muestra la comparaciÃ³n
actual vs. sombra vs. lÃ­neas/resultado, sin tocar producciÃ³n.

Uso:
    python run_shadow.py 2026-12-02
    python run_shadow.py            # fecha por defecto: hoy (local)
"""
from __future__ import annotations

import sys
from datetime import date

from config import local_today
from database import Database
from shadow_engine import ensure_default_ruleset, run_shadow


def _fmt(value, digits=1, signed=False):
    if value is None:
        return "â€”"
    try:
        return f"{float(value):{signed and '+' or ''}.{digits}f}"
    except (TypeError, ValueError):
        return str(value)


def main(argv):
    day = argv[1] if len(argv) > 1 else local_today().isoformat()
    db = Database()
    ruleset = ensure_default_ruleset(db)
    res = run_shadow(db, day, ruleset=ruleset, write=True)
    print(f"=== SOMBRA {day} Â| ruleset v{ruleset.get('version')} Â| {res['games']} partidos ===")
    if not res["results"]:
        print("(sin partidos con predicciÃ³n para la fecha)")
        return
    for r in res["results"]:
        cur = r["current"]; sh = r["shadow"]; d = r["diff"]; ln = r["lines"]
        print(
            f"\n{r['game_id']}  actual(margin/total)={_fmt(cur['exp_margin'])}/{_fmt(cur['exp_total'])}"
            f"  sombra={_fmt(sh['exp_margin'])}/{_fmt(sh['exp_total'])}"
            f"  Î”={_fmt(d['margin'],signed=True)}/{_fmt(d['total'],signed=True)}"
        )
        print(
            f"   impacto local={_fmt(sh['home_impact'])} visita={_fmt(sh['away_impact'])}"
            f"  USGÎ” local={_fmt(sh['home_usg_shift'],3)} visita={_fmt(sh['away_usg_shift'],3)}"
        )
        print(
            f"   vs lÃ­nea: margin {_fmt(d['margin_vs_line'],signed=True)} Â| total {_fmt(d['total_vs_line'],signed=True)}"
            f"  | vs real: margin {_fmt(d['margin_vs_actual'],signed=True)} Â| total {_fmt(d['total_vs_actual'],signed=True)}"
        )
    print(f"\nCorridas registradas en shadow_runs para {day}: {len(db.get_shadow_runs(day))}")


if __name__ == "__main__":
    main(sys.argv)
