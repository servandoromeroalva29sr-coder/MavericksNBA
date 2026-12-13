# -*- coding: utf-8 -*-
"""Demo local del Motor de Futbol: inicializa la BD desacoplada, siembra los
ejemplos (eliminatoria UEFA + linea asiatica de cuarto de gol) y muestra el
analisis completo de ambos partidos."""
import json
import sqlite3

from football_db import build_demo_scenario, init_schema, list_competitions, list_matches, match_analysis


def _show(title, a):
    print(f"\n=== {title} ===")
    print(f"  {a['match']['away']} @ {a['match']['home']} ({a['match']['competition']}) "
          f"lambdas {a['lambdas']['home']:.2f} - {a['lambdas']['away']:.2f}")
    m = a["markets"]
    print(f"  1X2: {m['1X2']['home']:.1%} / {m['1X2']['draw']:.1%} / {m['1X2']['away']:.1%}   "
          f"BTTS si: {m['btts']['yes']:.1%}   DNB home: {m['dnb']['home']:.1%}")
    print(f"  snapshot: {a['snapshot']}")
    print("  Mejores picks por EV:")
    for r in a["best_picks"][:5]:
        print(f"    {r['label']:<28} prob={r['prob']:.3f} odds={r['odds']} EV={r['ev_pct']:+.1f}% "
              f"kelly={r['kelly']:.4f} accion={r['action']}")


def main():
    # Demo aislada en memoria: nunca siembra partidos ficticios en la BD real.
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=MEMORY;")
    init_schema(conn)
    build_demo_scenario(conn)
    try:
        comps = list_competitions(conn)
        print("Competiciones:", ", ".join(c["code"] for c in comps))
        for match in list_matches(conn):
            a = match_analysis(conn, match["id"])
            _show(f"{match['competition_code']} · {match['home']} vs {match['away']}", a)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
