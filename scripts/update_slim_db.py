#!/usr/bin/env python3
"""
Actualiza nba_slim.db: refresca lesiones desde ESPN (IP de GitHub no bloqueada),
reconstruye el slim DB y lo deja listo para commit.
"""
import os
import shutil
import sqlite3
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from database import Database  # noqa: E402
from data_connectors import DataConnector  # noqa: E402
from config import local_today  # noqa: E402


def main() -> int:
    slim_path = BASE_DIR / "nba_slim.db"
    full_path = BASE_DIR / "nba_analytics.db"

    # 1) Partir del slim DB actual (o crear desde cero si no existe)
    if not slim_path.exists():
        print("nba_slim.db no existe; abortando")
        return 1

    # 2) Refrescar lesiones desde ESPN (GitHub runner IP no está bloqueada)
    db = Database(str(slim_path))
    connector = DataConnector(db)
    today = local_today().isoformat()
    games = db.get_games(today, days=1)
    if games:
        connector._refresh_injuries(games)
        print(f"Lesiones refrescadas para {len(games)} partidos")
    else:
        print("Sin partidos hoy; no se refrescan lesiones")

    # 3) Reconstruir slim DB (dedupe + VACUUM)
    conn = sqlite3.connect(str(slim_path))
    conn.execute(
        "DELETE FROM injuries_log WHERE id NOT IN "
        "(SELECT MAX(id) FROM injuries_log GROUP BY player_name, team_abbr)"
    )
    conn.execute(
        "DELETE FROM games WHERE game_id NOT IN "
        "(SELECT game_id FROM games ORDER BY game_date DESC LIMIT 200)"
    )
    conn.commit()
    conn.execute("VACUUM")
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    conn.close()

    if integrity != "ok":
        print(f"ERROR: integrity_check={integrity}")
        return 1

    size_mb = os.path.getsize(slim_path) / (1024 * 1024)
    print(f"nba_slim.db OK ({size_mb:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())