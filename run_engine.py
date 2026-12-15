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


def run_nhl_engine(date_str: str) -> None:
    """Runner NHL: sincroniza ESPN (secuencial) y persiste predicciones.

    Uso: python run_engine.py nhl 2026-12-15
    Escribe en la BD NHL (MAVERICKS_NHL_DB o nhl_analytics.db); no toca
    la BD de NBA. En producción READ_ONLY la web sintetiza en memoria y
    este runner es el paso offline (o POST /api/nhl/sync en local)."""
    from datetime import date as _date

    import nhl_db
    from data_connectors import NHLConnector
    from nhl_engine import analyze_nhl

    conn = nhl_db.connect(readonly=False)
    try:
        connector = NHLConnector()
        summary = connector.sync_date(conn, date_str)
        print(f"=== NHL MOTOR {date_str} · sync={summary} ===")
        for game in nhl_db.get_games(conn, date_str):
            home_stats = nhl_db.get_team_stats(conn, game["home_abbr"], date_str) or {}
            away_stats = nhl_db.get_team_stats(conn, game["away_abbr"], date_str) or {}
            raw_lines = nhl_db.get_market_lines(conn, game["game_id"])
            lines = {
                "spread_home": (raw_lines.get("spread:home") or {}).get("line"),
                "total": (raw_lines.get("total:over") or raw_lines.get("total:under") or {}).get("line"),
                "home_tt": (raw_lines.get("tt_home:over") or raw_lines.get("tt_home:under") or {}).get("line"),
                "away_tt": (raw_lines.get("tt_away:over") or raw_lines.get("tt_away:under") or {}).get("line"),
            }
            odds = {key: val.get("odds") for key, val in raw_lines.items()}
            goalies = nhl_db.get_goalies(conn, game["game_id"])
            home_goalie = goalies.get(game["home_abbr"]) or nhl_db.get_last_goalie(conn, game["home_abbr"])
            away_goalie = nhl_db.get_last_goalie(conn, game["away_abbr"]) or goalies.get(game["away_abbr"])

            def _rest_days(abbr: str) -> int | None:
                last = nhl_db.last_game_date_before(conn, abbr, date_str)
                if not last:
                    return None
                try:
                    return (_date.fromisoformat(date_str) - _date.fromisoformat(last)).days
                except ValueError:
                    return None

            analysis = analyze_nhl(
                home_stats, away_stats, lines=lines, odds=odds,
                home_abbr=game["home_abbr"], away_abbr=game["away_abbr"],
                home_goalie=home_goalie, away_goalie=away_goalie,
                home_rest_days=_rest_days(game["home_abbr"]),
                away_rest_days=_rest_days(game["away_abbr"]),
            )
            probs = analysis["probabilities"]
            nhl_db.save_prediction(conn, {
                "game_id": game["game_id"],
                "exp_home_goals": analysis["projection"]["exp_home_goals"],
                "exp_away_goals": analysis["projection"]["exp_away_goals"],
                "exp_total": analysis["projection"]["exp_total"],
                "exp_diff": analysis["projection"]["exp_diff"],
                "prob_home_ml": probs.get("ml_home"), "prob_away_ml": probs.get("ml_away"),
                "prob_home_puck": probs.get("puck_home"), "prob_away_puck": probs.get("puck_away"),
                "prob_over": probs.get("over"), "prob_under": probs.get("under"),
                "spread_line": probs.get("lines", {}).get("spread_home"),
                "total_line": probs.get("lines", {}).get("total"),
                "odds": odds,
                "features": {"two_picks": analysis.get("two_picks") or []},
            })
            print(
                f"  {game['game_id']} {game['away_abbr']}@{game['home_abbr']} "
                f"status={game['status']} exp={analysis['projection']['exp_home_goals']:.2f}-"
                f"{analysis['projection']['exp_away_goals']:.2f} ml_home={probs.get('ml_home')}"
            )
        print(f"=== NHL MOTOR {date_str}: predicciones guardadas ===")
    finally:
        conn.close()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1].lower() == "nhl":
        from config import local_today as _local_today

        run_nhl_engine(sys.argv[2] if len(sys.argv) > 2 else _local_today().isoformat())
    else:
        date_str = sys.argv[1] if len(sys.argv) > 1 else "2026-12-04"
        run_engine(date_str)
        backfill_l5()