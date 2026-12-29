#!/usr/bin/env python3
"""Auditoría técnica end-to-end de MAVERICKS (Fase 1 v2.2.0-AUDIT).

Comprueba sin red: integridad de slims, coherencia de probabilidades
(NHL/NBA/Fútbol), redondeo de cuotas, contratos de payload, READ_ONLY
sin escritura y configuración del bake diario. Uso:

    python scripts/audit_mavericks.py

Imprime tabla PASS/WARN/FAIL y sale con código 1 si hay algún FAIL.
Ver AUDIT_REPORT.md para el informe completo.
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))


def _check(area, name, ok, detail="", warn=False):
    status = "PASS" if ok else ("WARN" if warn else "FAIL")
    return {"area": area, "name": name, "status": status, "detail": str(detail)}


def check_databases(root=BASE):
    out = []
    for fname, games_table, pred_table in (
        ("nba_slim.db", "games", "predictions"),
        ("nhl_slim.db", "nhl_games", "nhl_predictions"),
    ):
        p = root / fname
        if not p.exists():
            out.append(_check("DB/Slim", fname, False, "archivo ausente", warn=True))
            continue
        try:
            conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
            ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
            out.append(_check("DB/Slim", f"{fname} integrity", ok == "ok", ok))
            n_games = conn.execute(f"SELECT COUNT(*) FROM {games_table}").fetchone()[0]
            n_pred = conn.execute(f"SELECT COUNT(*) FROM {pred_table}").fetchone()[0]
            out.append(_check("DB/Slim", f"{fname} contenido", n_games > 0,
                              f"games={n_games} predictions={n_pred}", warn=n_pred == 0))
            dup = conn.execute(
                f"SELECT COUNT(*) FROM (SELECT game_id FROM {pred_table} GROUP BY game_id HAVING COUNT(*) > 1)"
            ).fetchone()[0]
            out.append(_check("DB/Slim", f"{fname} sin duplicados", dup == 0, f"dup={dup}"))
            if fname == "nhl_slim.db":
                orphan = conn.execute(
                    "SELECT COUNT(*) FROM nhl_snapshots s LEFT JOIN nhl_games g"
                    " ON g.game_id = s.game_id WHERE g.game_id IS NULL"
                ).fetchone()[0]
                out.append(_check("DB/Slim", "nhl snapshots sin huérfanos", orphan == 0,
                                  f"orphan={orphan}", warn=orphan > 0))
            conn.close()
        except Exception as exc:
            out.append(_check("DB/Slim", fname, False, f"{type(exc).__name__}: {exc}"))
    return out


def check_nhl_engine():
    out = []
    from nhl_engine import analyze_nhl

    strong = {"gp": 30, "goals_for_pg": 3.6, "goals_against_pg": 2.5, "save_pct": 0.915}
    weak = {"gp": 30, "goals_for_pg": 2.6, "goals_against_pg": 3.3, "save_pct": 0.89}
    a = analyze_nhl(strong, weak, odds={"ml:home": 1.9090909090909092, "total:over": 1.9090909090909092})
    p = a["probabilities"]
    s_reg = p["p_home_reg"] + p["p_draw_reg"] + p["p_away_reg"]
    out.append(_check("Motor NHL", "regulación suma 1", abs(s_reg - 1.0) < 1e-6, f"sum={s_reg:.6f}"))
    s_2w = p["p_home_2way"] + p["p_away_2way"]
    out.append(_check("Motor NHL", "2 vías suma 1", abs(s_2w - 1.0) < 1e-6, f"sum={s_2w:.6f}"))
    out.append(_check("Motor NHL", "total_60 <= total_full", p["total_60"] <= p["total_full"] + 1e-9,
                      f"60={p['total_60']:.3f} full={p['total_full']:.3f}"))
    bad_odds = [m["key"] for m in a["markets"] if m.get("odds") is not None and round(float(m["odds"]), 2) != float(m["odds"])]
    out.append(_check("Motor NHL", "odds redondeadas a 2dp", not bad_odds, f"mal={bad_odds}"))
    b = analyze_nhl(strong, weak)
    ev_none_ok = all(m["ev_pct"] is None for m in b["markets"])
    out.append(_check("Motor NHL", "sin cuota ev_pct=None", ev_none_ok, ""))
    out.append(_check("Motor NHL", "máx 2 picks sin props", len(a["two_picks"]) <= 2 and all(
        pk["market"] in ("ml", "puck_line", "total", "tt_home", "tt_away") for pk in a["two_picks"]), ""))
    return out


def check_football_engine():
    out = []
    from football_engine import analyze_match

    r = analyze_match(1.6, 1.1, odds_map={"1": 1.9090909090909092})
    m = (r.get("markets") or {}).get("1X2") or {}
    total = sum(float(m.get(k) or 0) for k in ("home", "draw", "away"))
    out.append(_check("Motor Fútbol", "1X2 suma 1", abs(total - 1.0) < 1e-3, f"sum={total:.4f}"))
    bad = [row.get("key") for row in (r.get("rows") or [])
           if row.get("odds") is not None and round(float(row["odds"]), 2) != float(row["odds"])]
    out.append(_check("Motor Fútbol", "odds redondeadas a 2dp", not bad, f"mal={bad}"))
    return out


def check_nba_payload(tmpdir):
    out = []
    import web_app
    from database import Database

    path = Path(tmpdir) / "audit_nba.db"
    db = Database(path)
    try:
        db.execute(
            "INSERT OR IGNORE INTO teams(team_id, abbreviation, full_name, city) "
            "VALUES (1, 'CLE', 'Cleveland Cavaliers', 'Cleveland'), "
            "(2, 'SAS', 'San Antonio Spurs', 'San Antonio')"
        )
        db.upsert_games([{
            "game_id": "audit-1", "game_date": "2026-12-15",
            "start_time": "2026-12-16T00:00:00Z",
            "home_abbr": "CLE", "away_abbr": "SAS", "status": "Scheduled",
            "home_team_id": "5", "away_team_id": "24", "source": "espn",
        }])
        games = web_app.get_games_for_date(db, "2026-12-15")
        g0 = games[0]
        out.append(_check("API NBA", "start_time_label con AM/PM y zona",
                          ("p.m." in (g0.get("start_time_label") or "") or "a.m." in (g0.get("start_time_label") or ""))
                          and "(UTC-" in (g0.get("start_time_label") or ""),
                          g0.get("start_time_label")))
        out.append(_check("API NBA", "label nunca 00:00 crudo",
                          g0.get("start_time_label") != "00:00", g0.get("start_time_label")))
    finally:
        db.close()
    return out


def check_readonly_no_write(tmpdir):
    out = []
    import nhl_db
    import web_app

    src = BASE / "nhl_slim.db"
    if not src.exists():
        return [_check("READ_ONLY", "nhl_slim presente", False, "ausente", warn=True)]
    dst = Path(tmpdir) / "nhl_ro_copy.db"
    dst.write_bytes(src.read_bytes())
    before = hashlib.sha256(dst.read_bytes()).hexdigest()
    os.environ["MAVERICKS_NHL_DB"] = str(dst)
    old_ro = web_app.READ_ONLY
    web_app.READ_ONLY = True
    web_app._NHL_STATE_CACHE.clear()
    try:
        from tzutil import local_today
        _con_nhl = sqlite3.connect(str(BASE / "nhl_slim.db"))
        _nhl_date_row = _con_nhl.execute("SELECT MIN(game_date) FROM nhl_games").fetchone()
        _con_nhl.close()
        today = _nhl_date_row[0] if _nhl_date_row and _nhl_date_row[0] else local_today().isoformat()
        state = web_app.get_nhl_state({"date": [today]}, connector=_OfflineConnector())
        ok = len(state.get("games") or []) > 0
        out.append(_check("READ_ONLY", "state NHL desde slim sin red", ok, f"games={len(state.get('games') or [])}"))
    finally:
        web_app.READ_ONLY = old_ro
        web_app._NHL_STATE_CACHE.clear()
        os.environ.pop("MAVERICKS_NHL_DB", None)
    after = hashlib.sha256(dst.read_bytes()).hexdigest()
    out.append(_check("READ_ONLY", "GET no escribe SQLite", before == after, "hash estable" if before == after else "hash cambió"))
    return out


class _OfflineConnector:
    """Conector inerte para auditoría: nunca toca red."""

    def fetch_scoreboard(self, day):
        return []

    def fetch_team_stats(self, espn_id, abbr):
        return None

    def fetch_injuries(self):
        return []

    def fetch_goalies_for_game(self, game):
        return {"home": None, "away": None}


def check_bake_config():
    out = []
    wf = BASE / ".github" / "workflows" / "nhl-daily-bake.yml"
    text = wf.read_text(encoding="utf-8") if wf.exists() else ""
    out.append(_check("Bake/CI", "workflow existe", bool(text), ""))
    for needle, name in (
        ("contents: write", "permissions contents:write"),
        ("0 7 * * *", "cron 07:00 UTC"),
        ("workflow_dispatch", "dispatch manual"),
        ("nhl_slim.db", "incluye nhl_slim"),
        ("nba_slim.db", "incluye nba_slim"),
        ("[skip ci]", "commit anti-loop"),
        ("auto-bake slims", "mensaje slims"),
    ):
        out.append(_check("Bake/CI", name, needle in text, ""))
    interactive = (BASE / ".dockerignore").read_text(encoding="utf-8")
    out.append(_check("Bake/CI", "dockerignore permite slims",
                      "!nhl_slim.db" in interactive and "dashboard-portal" in interactive, ""))
    return out


def check_state_json():
    """Valida docs/data/state.json: campos requeridos, sport_health y tipos válidos."""
    out = []
    path = BASE / "docs" / "data" / "state.json"
    if not path.exists():
        return [_check("Payload", "state.json existe", False, "ausente", warn=True)]
    try:
        import json as _json
        data = _json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [_check("Payload", "state.json válido", False, f"{type(exc).__name__}: {exc}")]

    # Campos requeridos de nivel raíz
    out.append(_check("Payload", "generated_at presente",
                      isinstance(data.get("generated_at"), str) and data["generated_at"].endswith("Z"),
                      str(data.get("generated_at"))))
    out.append(_check("Payload", "mode presente",
                      data.get("mode") == "static_slim", str(data.get("mode"))))

    # sport_health con los tres deportes
    sh = data.get("sport_health")
    if not isinstance(sh, dict):
        out.append(_check("Payload", "sport_health presente", False, "ausente o inválido"))
        sh = {}
    for sport in ("nba", "nhl", "football"):
        block = sh.get(sport)
        ok = isinstance(block, dict) and "games" in block and "predictions" in block and "available" in block
        out.append(_check("Payload", f"sport_health.{sport}", ok, str(block)))

    # Ausencia de NaN / Infinity / tipos inválidos (json.loads de Python no produce
    # NaN/Infinity por defecto, pero validamos que no haya valores inesperados)
    text = path.read_text(encoding="utf-8")
    has_nan = "NaN" in text or "Infinity" in text or "-Infinity" in text
    out.append(_check("Payload", "sin NaN/Infinity", not has_nan, ""))
    return out


def run_checks(root=BASE):
    checks = []
    checks += check_databases(root)
    checks += check_nhl_engine()
    checks += check_football_engine()
    with tempfile.TemporaryDirectory() as tmp:
        checks += check_nba_payload(tmp)
        checks += check_readonly_no_write(tmp)
    checks += check_bake_config()
    checks += check_state_json()
    return checks


def main() -> int:
    checks = run_checks()
    width = max(len(c["area"] + " / " + c["name"]) for c in checks) if checks else 0
    fails = 0
    for c in checks:
        marker = {"PASS": "[PASS]", "WARN": "[WARN]", "FAIL": "[FAIL]"}[c["status"]]
        if c["status"] == "FAIL":
            fails += 1
        print(f"{marker} {c['area'] + ' / ' + c['name']:<{width}}  {c['detail']}")
    n_pass = sum(1 for c in checks if c["status"] == "PASS")
    n_warn = sum(1 for c in checks if c["status"] == "WARN")
    print(f"\nResumen: {n_pass} PASS, {n_warn} WARN, {fails} FAIL (total {len(checks)})")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
