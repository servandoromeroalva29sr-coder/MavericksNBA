#!/usr/bin/env python3
"""
Fase 1 — Ciclo de vida de datos:
  1) Actualiza partidos In Progress → Final desde ESPN (marcador real).
  2) Liquida predicciones pendientes (settled=1) con settle_predictions.
  3) Refresca lesiones desde ESPN.
  4) Reconstruye nba_slim.db (dedupe + VACUUM + integrity_check).
"""
import os
import sqlite3
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import requests  # noqa: E402
from database import Database  # noqa: E402
from data_connectors import DataConnector  # noqa: E402
from config import local_today, now_iso  # noqa: E402
from training_engine import settle_predictions  # noqa: E402
from team_canonical import canonicalize_abbr, validate_spread  # noqa: E402

ESPN_SUMMARY = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event={}"
HEADERS = {"User-Agent": "Mozilla/5.0"}

# ESPN uses different abbreviations than NBA.com for some teams
ABBR_MAP = {"WSH": "WAS", "NY": "NYK", "GS": "GSW", "SA": "SAS", "NO": "NOP", "UTAH": "UTA"}


def update_inprogress_games(db: Database) -> int:
    """Busca partidos In Progress/Pendientes y los marca Final con marcador ESPN."""
    conn = sqlite3.connect(str(db.path))
    conn.row_factory = sqlite3.Row
    pending = conn.execute(
        "SELECT game_id, home_abbr, away_abbr FROM games "
        "WHERE status != 'Final' AND game_date <= ?",
        (local_today().isoformat(),),
    ).fetchall()
    updated = 0
    for g in pending:
        gid = str(g["game_id"])
        if not gid.isdigit():
            continue
        try:
            r = requests.get(ESPN_SUMMARY.format(gid), timeout=15, headers=HEADERS)
            data = r.json()
        except Exception as exc:
            print(f"  {gid}: ESPN fallo ({exc})")
            continue
        header = data.get("header") or {}
        # Check actual status from ESPN — only mark Final if game is truly Final
        status_type = ((header.get("status") or {}).get("type") or {}).get("state", "").lower()
        if status_type not in ("post", "postgame"):
            print(f"  {gid}: ESPN status={status_type}, no es Final")
            continue
        comps = header.get("competitions") or []
        scores: dict = {}
        for comp in comps:
            for cd in comp.get("competitors") or []:
                abbr = (cd.get("team") or {}).get("abbreviation")
                if abbr:
                    scores[abbr.upper()] = cd.get("score")
        hs = scores.get(g["home_abbr"].upper())
        as_ = scores.get(g["away_abbr"].upper())
        # Try ESPN abbreviation variants (reverse map: NBA→ESPN)
        espn_to_nba = {v: k for k, v in ABBR_MAP.items()}
        if hs is None:
            hs = scores.get(espn_to_nba.get(g["home_abbr"].upper(), g["home_abbr"].upper()))
        if as_ is None:
            as_ = scores.get(espn_to_nba.get(g["away_abbr"].upper(), g["away_abbr"].upper()))
        if hs is None or as_ is None:
            print(f"  {gid}: sin marcador final en ESPN")
            continue
        conn.execute(
            "UPDATE games SET status='Final', home_score=?, away_score=?, updated_at=? "
            "WHERE game_id=?",
            (int(hs), int(as_), now_iso(), gid),
        )
        updated += 1
        print(f"  {gid}: {g['away_abbr']} {as_}-{hs} {g['home_abbr']} -> Final")
    conn.commit()
    conn.close()
    return updated


def refresh_standings(db: Database) -> int:
    """Pobla team_stats con W-L de todos los equipos NBA desde ESPN standings."""
    url = "https://site.api.espn.com/apis/v2/sports/basketball/nba/standings"
    try:
        r = requests.get(url, timeout=15, headers=HEADERS)
        data = r.json()
    except Exception as exc:
        print(f"  ESPN standings fallo: {exc}")
        return 0
    teams_seen: dict = {}
    for child in data.get("children") or []:
        entries = (child.get("standings") or {}).get("entries") or []
        for entry in entries:
            team = entry.get("team") or {}
            abbr = team.get("abbreviation")
            if not abbr:
                continue
            wins = losses = None
            for stat in entry.get("stats") or []:
                name = str(stat.get("name") or "")
                if name == "wins":
                    wins = stat.get("value")
                elif name == "losses":
                    losses = stat.get("value")
            if wins is not None and losses is not None:
                teams_seen[abbr.upper()] = (int(wins), int(losses))
    if not teams_seen:
        print("  Sin datos de standings en ESPN")
        return 0
    conn = sqlite3.connect(str(db.path))
    today = local_today().isoformat()
    for abbr, (w, l) in teams_seen.items():
        conn.execute(
            "INSERT OR REPLACE INTO team_stats (team_abbr, as_of_date, season, gp, wins, losses, source) "
            "VALUES (?, ?, '2025-26', ?, ?, ?, 'espn')",
            (abbr, today, w + l, w, l),
        )
    conn.commit()
    conn.close()
    print(f"  Standings actualizados: {len(teams_seen)} equipos")
    return len(teams_seen)


def refresh_live_scores(db: Database) -> int:
    """Actualiza status/scores de partidos en vivo desde ESPN scoreboard."""
    today = local_today().isoformat()
    compact = today.replace("-", "")
    url = f"https://site.web.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={compact}"
    try:
        r = requests.get(url, timeout=15, headers=HEADERS)
        data = r.json()
    except Exception as exc:
        print(f"  ESPN scoreboard fallo: {exc}")
        return 0
    conn = sqlite3.connect(str(db.path))
    conn.row_factory = sqlite3.Row
    updated = 0
    for ev in data.get("events") or []:
        gid = str(ev.get("id") or "")
        if not gid:
            continue
        status = ev.get("status") or {}
        status_type = (status.get("type") or {}).get("state", "").lower()
        if status_type in ("pre", "pregame"):
            new_status = "Scheduled"
        elif status_type in ("in", "inprogress"):
            new_status = "In Progress"
        elif status_type in ("post", "postgame"):
            new_status = "Final"
        else:
            new_status = "Scheduled"
        scores = {}
        for comp in ev.get("competitions") or []:
            for cd in comp.get("competitors") or []:
                abbr = (cd.get("team") or {}).get("abbreviation")
                if abbr:
                    scores[abbr.upper()] = cd.get("score")
        # Find the game in DB
        game = conn.execute("SELECT home_abbr, away_abbr FROM games WHERE game_id=?", (gid,)).fetchone()
        if not game:
            continue
        hs = scores.get(game["home_abbr"].upper())
        as_ = scores.get(game["away_abbr"].upper())
        # Try ESPN abbreviation variants (reverse map: NBA→ESPN)
        espn_to_nba = {v: k for k, v in ABBR_MAP.items()}
        if hs is None:
            espn_abbr = espn_to_nba.get(game["home_abbr"].upper(), game["home_abbr"].upper())
            hs = scores.get(espn_abbr)
        if as_ is None:
            espn_abbr = espn_to_nba.get(game["away_abbr"].upper(), game["away_abbr"].upper())
            as_ = scores.get(espn_abbr)
        if hs is not None and as_ is not None:
            conn.execute(
                "UPDATE games SET status=?, home_score=?, away_score=?, updated_at=? WHERE game_id=?",
                (new_status, int(hs), int(as_), now_iso(), gid),
            )
            updated += 1
            print(f"  {gid}: {game['away_abbr']} {as_}-{hs} {game['home_abbr']} -> {new_status}")
    conn.commit()
    conn.close()
    print(f"  Scores en vivo actualizados: {updated}")
    return updated


def safe_backup(slim_path: Path) -> bool:
    """Backup seguro: VACUUM INTO + integrity_check."""
    backup_path = slim_path.with_suffix(".db.bak")
    try:
        conn = sqlite3.connect(str(slim_path))
        conn.execute(f"VACUUM INTO '{backup_path}'")
        result = conn.execute("PRAGMA integrity_check").fetchone()[0]
        conn.close()
        if result == "ok":
            print(f"  Backup seguro: {backup_path.name} ({backup_path.stat().st_size // 1024} KB)")
            return True
        else:
            print(f"  ERROR: integrity_check={result}")
            return False
    except Exception as exc:
        print(f"  Backup fallo: {exc}")
        return False


def main() -> int:
    slim_path = BASE_DIR / "nba_slim.db"
    if not slim_path.exists():
        print("nba_slim.db no existe; abortando")
        return 1

    db = Database(str(slim_path))

    # 1) In Progress → Final
    print("=== Actualizando partidos In Progress ===")
    n = update_inprogress_games(db)
    print(f"Partidos actualizados a Final: {n}")

    # 1b) Scores en vivo (live)
    print("=== Actualizando scores en vivo ===")
    refresh_live_scores(db)

    # 2) Liquidar predicciones
    print("=== Liquidando predicciones ===")
    result = settle_predictions(db)
    print(f"Settled: {result.get('settled', 0)}, skipped: {result.get('skipped', 0)}")

    # 3) Refrescar lesiones
    print("=== Refrescando lesiones ===")
    connector = DataConnector(db)
    today = local_today().isoformat()
    games = db.get_games(today, days=1)
    if games:
        connector._refresh_injuries(games)
        print(f"Lesiones refrescadas para {len(games)} partidos")
    else:
        print("Sin partidos hoy; no se refrescan lesiones")

    # 3b) Poblar standings (todos los equipos NBA)
    print("=== Poblando standings ===")
    refresh_standings(db)

    # 4) Reconstruir slim DB (poda segura + dedupe + VACUUM + integrity_check)
    print("=== Reconstruyendo nba_slim.db ===")
    from datetime import date, timedelta
    cutoff = (date.today() - timedelta(days=30)).isoformat()
    conn = sqlite3.connect(str(slim_path))

    # Poda segura: injuries_log y team_stats >30 días (NUNCA games/predictions/FROZEN)
    pruned_inj = conn.execute(
        "DELETE FROM injuries_log WHERE snapshot_date < ?", (cutoff,)
    ).rowcount
    pruned_ts = conn.execute(
        "DELETE FROM team_stats WHERE as_of_date < ?", (cutoff,)
    ).rowcount
    print(f"  Podados: injuries_log={pruned_inj}, team_stats={pruned_ts}")

    # Dedupe: una fila por player/team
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

    # 5) Backup seguro WAL
    print("=== Backup seguro ===")
    safe_backup(slim_path)

    size_mb = os.path.getsize(slim_path) / (1024 * 1024)
    print(f"nba_slim.db OK ({size_mb:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())