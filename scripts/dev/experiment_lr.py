#!/usr/bin/env python3
"""
Experimento offline — variables de equipo + LogisticRegression.
NO modifica BD, NO toca FROZEN, NO altera producción.
"""
import sqlite3
import sys
from pathlib import Path
from datetime import date, timedelta

BASE_DIR = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE_DIR))

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline
from calibration_ev import brier_score, audit_calibration

DB_PATH = BASE_DIR / "nba_analytics.db"


def extract_features(conn, game_row):
    """Extrae variables de equipo para un partido."""
    home = game_row["home_abbr"]
    away = game_row["away_abbr"]
    gdate = game_row["game_date"]
    
    # Rest days
    def rest_days(abbr, before_date):
        row = conn.execute(
            "SELECT MAX(game_date) d FROM games WHERE game_date<? AND status='Final' "
            "AND (home_abbr=? OR away_abbr=?)",
            (before_date, abbr, abbr)
        ).fetchone()
        if row and row["d"]:
            return (date.fromisoformat(before_date) - date.fromisoformat(row["d"])).days - 1
        return 3  # default
    
    home_rest = rest_days(home, gdate)
    away_rest = rest_days(away, gdate)
    
    # Team stats (L10)
    def l10_stats(abbr):
        row = conn.execute(
            "SELECT l10_wins, l10_losses, l10_margin, ortg, drtg, pace "
            "FROM team_stats WHERE team_abbr=? ORDER BY as_of_date DESC LIMIT 1",
            (abbr,)
        ).fetchone()
        if row:
            gp = (row["l10_wins"] or 0) + (row["l10_losses"] or 0)
            pct = (row["l10_wins"] or 0) / gp if gp > 0 else 0.5
            return pct, row["l10_margin"] or 0, row["ortg"] or 110, row["drtg"] or 110, row["pace"] or 99
        return 0.5, 0, 110, 110, 99
    
    h_l10_pct, h_l10_diff, h_ortg, h_drtg, h_pace = l10_stats(home)
    a_l10_pct, a_l10_diff, a_ortg, a_drtg, a_pace = l10_stats(away)
    
    return {
        "home_rest": home_rest, "away_rest": away_rest,
        "home_b2b": int(home_rest == 0), "away_b2b": int(away_rest == 0),
        "rest_diff": home_rest - away_rest,
        "home_l10_pct": h_l10_pct, "away_l10_pct": a_l10_pct,
        "home_l10_diff": h_l10_diff, "away_l10_diff": a_l10_diff,
        "home_ortg": h_ortg, "away_ortg": a_ortg,
        "home_drtg": h_drtg, "away_drtg": a_drtg,
        "home_pace": h_pace, "away_pace": a_pace,
        "home_net": h_ortg - h_drtg, "away_net": a_ortg - a_drtg,
    }


def main():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    
    # Get settled predictions with Final games
    rows = conn.execute("""
        SELECT p.game_id, p.res_ml, p.res_spread, p.res_total,
               p.prob_home_ml, p.prob_away_ml, p.prob_home_spread, p.prob_away_spread,
               p.prob_over, p.prob_under, p.spread_line, p.total_line,
               g.home_abbr, g.away_abbr, g.home_score, g.away_score, g.game_date
        FROM predictions p JOIN games g ON g.game_id = p.game_id
        WHERE p.settled = 1 AND g.status = 'Final'
        ORDER BY g.game_date ASC
    """).fetchall()
    
    print(f"Total settled Final games: {len(rows)}")
    
    # Build dataset
    X_ml, y_ml = [], []
    X_spread, y_spread = [], []
    X_total, y_total = [], []
    baseline_ml, baseline_spread, baseline_total = [], [], []
    market_ml, market_spread, market_total = [], [], []
    
    for r in rows:
        f = extract_features(conn, r)
        margin = (r["home_score"] or 0) - (r["away_score"] or 0)
        total = (r["home_score"] or 0) + (r["away_score"] or 0)
        
        # Feature vector
        x = [
            f["home_rest"], f["away_rest"], f["rest_diff"],
            f["home_b2b"], f["away_b2b"],
            f["home_l10_pct"], f["away_l10_pct"],
            f["home_l10_diff"], f["away_l10_diff"],
            f["home_ortg"], f["away_ortg"],
            f["home_drtg"], f["away_drtg"],
            f["home_pace"], f["away_pace"],
            f["home_net"], f["away_net"],
        ]
        
        # ML
        if r["res_ml"] is not None and r["res_ml"] >= 0:
            X_ml.append(x)
            y_ml.append(r["res_ml"])
            baseline_ml.append({"prob": r["prob_home_ml"] or 0.5, "outcome": r["res_ml"]})
        
        # Spread
        if r["res_spread"] is not None and r["res_spread"] >= 0 and r["spread_line"] is not None:
            X_spread.append(x)
            y_spread.append(r["res_spread"])
            home_sp = r["prob_home_spread"] or 0
            away_sp = r["prob_away_spread"] or 0
            baseline_spread.append({"prob": max(home_sp, away_sp), "outcome": r["res_spread"]})
        
        # Total
        if r["res_total"] is not None and r["res_total"] >= 0 and r["total_line"] is not None:
            X_total.append(x)
            y_total.append(r["res_total"])
            over = r["prob_over"] or 0
            under = r["prob_under"] or 0
            baseline_total.append({"prob": max(over, under), "outcome": r["res_total"]})
    
    conn.close()
    
    # Temporal split 70/30
    def split_data(X, y):
        n = len(X)
        split = int(n * 0.7)
        return X[:split], X[split:], y[:split], y[split:]
    
    print("\n=== RESULTADOS POR MERCADO ===")
    print(f"{'Market':<10} {'N':<5} {'Baseline Brier':<15} {'LR Brier':<12} {'Baseline Acc':<13} {'LR Acc':<10}")
    print("-" * 70)
    
    for name, X, y, baseline in [
        ("ML", X_ml, y_ml, baseline_ml),
        ("Spread", X_spread, y_spread, baseline_spread),
        ("Total", X_total, y_total, baseline_total),
    ]:
        if len(X) < 10:
            print(f"{name:<10} {len(X):<5} Muestra insuficiente (<10)")
            continue
        
        X_tr, X_te, y_tr, y_te = split_data(X, y)
        base_tr = baseline[:len(y_tr)]
        base_te = baseline[len(y_tr):]
        
        # Baseline
        base_brier = np.mean([brier_score(b["prob"], b["outcome"]) for b in base_te])
        base_acc = np.mean([1 if (b["prob"] >= 0.5) == (b["outcome"] == 1) else 0 for b in base_te])
        
        # LogisticRegression
        if len(X_tr) >= 5 and len(y_tr) >= 5:
            model = make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=200))
            model.fit(X_tr, y_tr)
            lr_probs = model.predict_proba(X_te)[:, 1]
            lr_brier = np.mean([brier_score(p, o) for p, o in zip(lr_probs, y_te)])
            lr_acc = np.mean([1 if (p >= 0.5) == (o == 1) else 0 for p, o in zip(lr_probs, y_te)])
            print(f"{name:<10} {len(X):<5} {base_brier:<15.4f} {lr_brier:<12.4f} {base_acc:<13.3f} {lr_acc:<10.3f}")
        else:
            print(f"{name:<10} {len(X):<5} {base_brier:<15.4f} {'N/A':<12} {base_acc:<13.3f} {'N/A':<10}")
    
    print("\n=== DIAGNÓSTICO ===")
    total_n = len(X_ml) + len(X_spread) + len(X_total)
    print(f"Total picks liquidados: {total_n}")
    if total_n < 100:
        print("⚠️ Muestra < 100. Acumular más datos antes de mover producción.")
    else:
        print("✅ Muestra >= 100. Resultados preliminares utilizables.")
    
    print("\n=== CONCLUSIÓN ===")
    print("No aplicar cambios automáticos a producción.")
    print("LogisticRegression requiere >=50 muestras por mercado para ser confiable.")
    print("Mantener motor actual hasta acumular >=200 picks liquidados.")


if __name__ == "__main__":
    main()