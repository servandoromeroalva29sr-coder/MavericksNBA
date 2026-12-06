"""MAVERICKS · Diagnóstico de SOMBRA (Paso 3).

Lee `shadow_runs` y compara actual vs. sombra frente a la línea y al resultado
real, segmentando por bajas (Out/Questionable), back-to-back y favoritos de alta
confianza. Ayuda a decidir si los topes/caps quedan cortos o excesivos.

Uso:
    python shadow_report.py 2026-12-02
    python shadow_report.py            # todas las fechas registradas
"""
from __future__ import annotations

import sys
from typing import Any, Dict, List, Optional

from database import Database


def _mean(values: List[float]) -> Optional[float]:
    vals = [v for v in values if v is not None]
    return round(sum(vals) / len(vals), 3) if vals else None


def _mae(pairs: List[tuple]) -> Optional[float]:
    diffs = [abs(a - b) for a, b in pairs if a is not None and b is not None]
    return round(sum(diffs) / len(diffs), 3) if diffs else None


def _enrich(db: Database, run: Dict[str, Any]) -> Dict[str, Any]:
    gid = str(run.get("game_id"))
    pred = db.get_prediction(gid) or {}
    injuries = db.get_latest_injuries(gid) or []
    feats = pred.get("features") or {}
    hf = feats.get("home") or {}
    af = feats.get("away") or {}
    statuses = [str(i.get("status") or "").lower() for i in injuries]
    has_out = any("out" in s for s in statuses)
    has_q = any("question" in s or "doubt" in s for s in statuses)
    b2b = bool(hf.get("b2b")) or bool(af.get("b2b"))
    high_conf = abs(float(pred.get("exp_margin") or 0)) >= 8 or max(
        float(pred.get("prob_home_ml") or 0), float(pred.get("prob_away_ml") or 0)
    ) >= 0.65
    return {
        **run,
        "real_margin": pred.get("actual_margin"),
        "real_total": pred.get("actual_total"),
        "has_out": has_out,
        "has_q": has_q,
        "b2b": b2b,
        "high_conf": high_conf,
        "injuries": len(injuries),
    }


def _segment(rows: List[Dict[str, Any]], key: str) -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        out.setdefault(str(r.get(key)), []).append(r)
    return out


def _metrics(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    cur = [r["current"] for r in rows]
    sh = [r["shadow"] for r in rows]
    ln = [r["lines"] for r in rows]
    pairs_m_line = [(c.get("exp_margin"), l.get("spread")) for c, l in zip(cur, ln)]
    pairs_t_line = [(c.get("exp_total"), l.get("total")) for c, l in zip(cur, ln)]
    sh_m_line = [(s.get("exp_margin"), l.get("spread")) for s, l in zip(sh, ln)]
    sh_t_line = [(s.get("exp_total"), l.get("total")) for s, l in zip(sh, ln)]
    pairs_m_real = [(c.get("exp_margin"), r.get("real_margin")) for c, r in zip(cur, rows)]
    pairs_t_real = [(c.get("exp_total"), r.get("real_total")) for c, r in zip(cur, rows)]
    sh_m_real = [(s.get("exp_margin"), r.get("real_margin")) for s, r in zip(sh, rows)]
    sh_t_real = [(s.get("exp_total"), r.get("real_total")) for s, r in zip(sh, rows)]
    return {
        "n": len(rows),
        "mae_margin_line": _mae(pairs_m_line),
        "mae_total_line": _mae(pairs_t_line),
        "shadow_mae_margin_line": _mae(sh_m_line),
        "shadow_mae_total_line": _mae(sh_t_line),
        "mae_margin_real": _mae(pairs_m_real),
        "mae_total_real": _mae(pairs_t_real),
        "shadow_mae_margin_real": _mae(sh_m_real),
        "shadow_mae_total_real": _mae(sh_t_real),
    }


def _fmt(v) -> str:
    return "—" if v is None else f"{v:.3f}"


def _print_block(title: str, rows: List[Dict[str, Any]]) -> None:
    m = _metrics(rows)
    if not rows:
        print(f"  {title}: (sin datos)")
        return
    print(
        f"  {title}: n={m['n']} | vs LINEA margin {fmt(m['mae_margin_line'])}->{fmt(m['shadow_mae_margin_line'])} "
        f"total {fmt(m['mae_total_line'])}->{fmt(m['shadow_mae_total_line'])} | "
        f"vs REAL margin {fmt(m['mae_margin_real'])}->{fmt(m['shadow_mae_margin_real'])} "
        f"total {fmt(m['mae_total_real'])}->{fmt(m['shadow_mae_total_real'])}"
    )


def fmt(v) -> str:
    return _fmt(v)


def main(argv) -> None:
    day = argv[1] if len(argv) > 1 else None
    db = Database()
    runs = db.get_shadow_runs(day, limit=1000)
    if not runs:
        print("(sin corridas en shadow_runs)")
        return
    # Deduplica por game_id (conserva la corrida más reciente).
    seen: Dict[str, Dict[str, Any]] = {}
    for r in runs:
        seen[str(r.get("game_id"))] = r
    rows = [_enrich(db, r) for r in seen.values()]
    dates = sorted({r.get("game_date") for r in rows if r.get("game_date")})
    print(f"=== DIAGNOSTICO SOMBRA · {day or 'todas las fechas'} · {len(rows)} corridas ===")
    _print_block("GLOBAL", rows)
    print("\n-- Segmentos --")
    _print_block("con bajas", [r for r in rows if r["injuries"] > 0])
    _print_block("Out", [r for r in rows if r["has_out"]])
    _print_block("Questionable", [r for r in rows if r["has_q"]])
    _print_block("Back-to-back", [r for r in rows if r["b2b"]])
    _print_block("Alta confianza", [r for r in rows if r["high_conf"]])

    # Topes: ¿se activan con frecuencia?
    caps = (db.get_ruleset() or {}).get("caps") or {}
    max_m = float(caps.get("max_margin_adjust", 6.0))
    max_t = float(caps.get("max_total_adjust", 8.0))
    max_i = float(caps.get("max_per_100_impact", 6.0))
    bind_m = sum(1 for r in rows if abs(abs((r["diff"] or {}).get("margin") or 0) - max_m) < 1e-6)
    bind_t = sum(1 for r in rows if abs(abs((r["diff"] or {}).get("total") or 0) - max_t) < 1e-6)
    bind_i = sum(
        1 for r in rows
        if abs((r["shadow"] or {}).get("home_impact", 0) - max_i) < 1e-6
        or abs((r["shadow"] or {}).get("away_impact", 0) - max_i) < 1e-6
    )
    print("\n-- Topes (caps) --")
    print(f"  max_margin_adjust={max_m} activado en {bind_m}/{len(rows)} · max_total_adjust={max_t} en {bind_t}/{len(rows)} · max_per_100_impact={max_i} en {bind_i}/{len(rows)}")
    if bind_m + bind_t + bind_i == 0:
        print("  Diagnóstico: los topes NO se activan; no quedan cortos (podrían relajarse si la sombra mejora).")
    else:
        print("  Diagnóstico: algún tope se activa; revisar si limita mejoras reales (podría quedar corto).")

    # Mejor/peor por partido (vs real)
    improved = []
    for r in rows:
        cm, sm = (r["current"] or {}).get("exp_margin"), (r["shadow"] or {}).get("exp_margin")
        real = r.get("real_margin")
        if None not in (cm, sm, real):
            improved.append((abs(cm - real) - abs(sm - real), r["game_id"]))
    improved.sort(reverse=True)
    if improved:
        print("\n-- Mayor mejora de margen vs real (sombra - actual) --")
        for delta, gid in improved[:3]:
            print(f"  {gid}: {delta:+.2f}")
        print("  Peor:")
        for delta, gid in improved[-3:]:
            print(f"  {gid}: {delta:+.2f}")


if __name__ == "__main__":
    main(sys.argv)