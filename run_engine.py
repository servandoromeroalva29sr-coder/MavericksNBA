"""MAVERICKS · Runner del motor (Paso 3.5) — LOCAL, solo lectura/escritura local.

Ejecuta analyze_game (que llama a _store_prediction) para una fecha y rellena
l5_wins/l5_losses en team_stats desde los últimos 5 partidos Finales.
No toca producción.
"""
from __future__ import annotations

import os
import sqlite3
import sys

sys.path.insert(0, r"C:\Users\Jose\Documents\NBA PREDICCION")
os.environ.setdefault("MAVERICKS_NO_BACKUP", "1")

from database import Database, DB_PATH  # noqa: E402
from analytics_service import analyze_game  # noqa: E402


def run_engine(date_str: str) -> None:
    db = Database()
    games = db.get_games(date_str, days=1)
    print(f"=== MOTOR {date_str} · {len(games)} partidos ===")
    for game in games:
        # Sin ro_adapter: analyze_game usa la BD lectura/escritura y _store_prediction
        # persiste los valores reales (con ro_adapter sería un no-op).
        analysis = analyze_game(db, game)
        probs = analysis.get("probabilities") or {}
        print(
            f"  {game['game_id']} {game['away_abbr']}@{game['home_abbr']} "
            f"status={game['status']} prob_over={probs.get('over')} "
            f"prob_under={probs.get('under')} exp_total={analysis.get('projection',{}).get('exp_total')}"
        )


def backfill_l5() -> None:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    teams = [r[0] for r in conn.execute(
        "SELECT DISTINCT home_abbr FROM games UNION SELECT DISTINCT away_abbr FROM games"
    ) if r[0]]
    updated = 0
    for team in teams:
        rows = conn.execute(
            """
            SELECT home_abbr, away_abbr, home_score, away_score
            FROM games
            WHERE (home_abbr=? OR away_abbr=?) AND status='Final'
            ORDER BY game_date DESC, start_time DESC
            LIMIT 5
            """,
            (team, team),
        ).fetchall()
        wins = losses = 0
        for gm in rows:
            if gm["home_abbr"] == team:
                won = (gm["home_score"] or 0) > (gm["away_score"] or 0)
            else:
                won = (gm["away_score"] or 0) > (gm["home_score"] or 0)
            wins += 1 if won else 0
            losses += 0 if won else 1
        if not rows:
            continue
        cur = conn.execute(
            "UPDATE team_stats SET l5_wins=?, l5_losses=? WHERE team_abbr=?",
            (wins, losses, team),
        )
        if cur.rowcount == 0:
            conn.execute(
                "INSERT OR IGNORE INTO team_stats (team_abbr, as_of_date, season, l5_wins, l5_losses) "
                "VALUES (?, date('now'), '2026-27', ?, ?)",
                (team, wins, losses),
            )
        updated += 1
    conn.commit()
    conn.close()
    print(f"=== L5 backfill: {updated} equipos actualizados ===")


if __name__ == "__main__":
    date_str = sys.argv[1] if len(sys.argv) > 1 else "2026-12-04"
    run_engine(date_str)
    backfill_l5()