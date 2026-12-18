"""MAVERICKS · Runner del motor (Paso 3.5) — LOCAL, solo lectura/escritura local.

Ejecuta analyze_game (que llama a _store_prediction) para una fecha y rellena
l5_wins/l5_losses en team_stats desde los últimos 5 partidos Finales.
No toca producción.

NHL (v1.3): `python run_engine.py nhl YYYY-MM-DD [--slim]`
sincroniza ESPN (secuencial), liquida snapshots de juegos Finales,
analiza con el motor Poisson v1.3, persiste predicción + snapshots y,
con --slim, exporta nhl_slim.db liviana para Render READ_ONLY.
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


def export_nba_slim(src_path=None, dest_path=None):
    """Exporta nba_slim.db liviana (mismo criterio que publicar_slim.ps1).

    Copia la BD NBA, conserva solo tablas esenciales, poda juegos antiguos
    (últimos 45 días), deduplica injuries_log al último snapshot por
    juego/jugador y hace VACUUM.
    Lo usa el bake diario (GitHub Actions) para que Render READ_ONLY
    arranque con predicciones pre-partido persistidas."""
    import shutil
    from datetime import date, timedelta
    from pathlib import Path

    src = Path(src_path or DB_PATH)
    dest = Path(dest_path or (Path(__file__).resolve().parent / "nba_slim.db"))
    _src_conn = sqlite3.connect(str(src))
    try:
        _src_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    finally:
        _src_conn.close()
    if dest.exists():
        dest.unlink()
    shutil.copy2(src, dest)
    conn = sqlite3.connect(str(dest))
    try:
        cutoff = (date.today() - timedelta(days=45)).isoformat()
        essential = {"games", "market_lines", "market_lines_history", "predictions",
                     "teams", "team_stats", "daily_top3", "daily_parlay", "parlays",
                     "model_weights", "ruleset_versions", "settings_meta",
                     "injuries_log", "training_samples"}
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()]
        for t in tables:
            if t == "sqlite_sequence":
                continue
            if t not in essential:
                conn.execute(f"DROP TABLE IF EXISTS {t}")
        # Poda juegos antiguos (slim solo necesita ventana reciente)
        conn.execute(
            "DELETE FROM predictions WHERE game_id IN"
            " (SELECT game_id FROM games WHERE game_date < ?)", (cutoff,))
        conn.execute(
            "DELETE FROM market_lines WHERE game_id IN"
            " (SELECT game_id FROM games WHERE game_date < ?)", (cutoff,))
        conn.execute(
            "DELETE FROM market_lines_history WHERE game_id IN"
            " (SELECT game_id FROM games WHERE game_date < ?)", (cutoff,))
        conn.execute(
            "DELETE FROM injuries_log WHERE game_id IN"
            " (SELECT game_id FROM games WHERE game_date < ?)", (cutoff,))
        conn.execute(
            "DELETE FROM training_samples WHERE game_date < ?", (cutoff,))
        conn.execute("DELETE FROM games WHERE game_date < ?", (cutoff,))
        if "injuries_log" in tables:
            conn.execute(
                "DELETE FROM injuries_log WHERE id NOT IN"
                " (SELECT MAX(id) FROM injuries_log GROUP BY game_id, player_name, team_abbr)")
        conn.commit()
        conn.isolation_level = None
        conn.execute("VACUUM")
        ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
        assert ok == "ok", f"integrity_check: {ok}"
    finally:
        conn.close()
    return dest


def export_football_slim(src_path=None, dest_path=None):
    """Exporta football_slim.db liviana para Render READ_ONLY.

    Criterio idéntico al slim NHL/NBA: solo tablas esenciales, poda de
    partidos antiguos (últimos 45 días), VACUUM. No toca la BD completa.
    """
    import shutil
    from datetime import date, timedelta
    from pathlib import Path

    from football_db import resolve_db_path as _fb_resolve

    src = Path(src_path or _fb_resolve())
    dest = Path(dest_path or (Path(__file__).resolve().parent / "football_slim.db"))
    _src_conn = sqlite3.connect(str(src))
    try:
        _src_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    finally:
        _src_conn.close()
    if dest.exists():
        dest.unlink()
    shutil.copy2(src, dest)
    conn = sqlite3.connect(str(dest))
    try:
        cutoff = (date.today() - timedelta(days=45)).isoformat()
        essential = {"matches", "prediction_snapshots", "picks", "pick_settlements",
                     "match_metrics", "teams", "team_metrics",
                     "standings", "model_weights", "settings_meta"}
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()]
        for t in tables:
            if t == "sqlite_sequence":
                continue
            if t.startswith("tactical_") or t == "tactical_chunks_fts" or t == "tactical_vec":
                continue
            if t not in essential:
                conn.execute(f"DROP TABLE IF EXISTS {t}")
        # Poda partidos antiguos (a través de prediction_snapshots)
        conn.execute(
            "DELETE FROM picks WHERE snapshot_id IN"
            " (SELECT id FROM prediction_snapshots WHERE match_id IN"
            "  (SELECT id FROM matches WHERE substr(match_date,1,10) < ?))", (cutoff,))
        conn.execute(
            "DELETE FROM pick_settlements WHERE pick_id IN"
            " (SELECT p.id FROM picks p"
            "  JOIN prediction_snapshots sn ON sn.id=p.snapshot_id"
            "  WHERE sn.match_id IN"
            "   (SELECT id FROM matches WHERE substr(match_date,1,10) < ?))", (cutoff,))
        conn.execute(
            "DELETE FROM match_metrics WHERE match_id IN"
            " (SELECT id FROM matches WHERE substr(match_date,1,10) < ?)", (cutoff,))
        conn.execute("DELETE FROM matches WHERE substr(match_date,1,10) < ?", (cutoff,))
        conn.commit()
        conn.isolation_level = None
        conn.execute("VACUUM")
        ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
        assert ok == "ok", f"integrity_check: {ok}"
    finally:
        conn.close()
    return dest


def _extract_prev_nhl_slim():
    """Slim previa para recuperación retroactiva (Git HEAD o archivo actual)."""
    import subprocess
    import tempfile
    from pathlib import Path

    try:
        out = subprocess.run(
            ["git", "show", "HEAD:nhl_slim.db"], capture_output=True, timeout=60,
        )
        if out.returncode == 0 and len(out.stdout) > 10_000 and out.stdout[:6] == b"SQLite":
            tmp = Path(tempfile.mktemp(suffix=".db"))
            tmp.write_bytes(out.stdout)
            return tmp
    except Exception:
        pass
    cur = Path(__file__).resolve().parent / "nhl_slim.db"
    return cur if cur.exists() else None


def _reanalyze_diff(prev_picks, new_picks):
    """Diff auditado entre picks congelados previos y los nuevos (por mercado/selección)."""
    def _key(p):
        return (str(p.get("market") or ""), str(p.get("selection") or ""))

    prev_map = {_key(p): p for p in (prev_picks or []) if isinstance(p, dict)}
    new_map = {_key(p): p for p in (new_picks or []) if isinstance(p, dict)}
    changes = []
    for key in sorted(set(prev_map) | set(new_map)):
        if key not in prev_map:
            changes.append({"market": key[0], "selection": key[1], "change": "added", "new": new_map[key]})
        elif key not in new_map:
            changes.append({"market": key[0], "selection": key[1], "change": "removed", "previous": prev_map[key]})
        else:
            for field in ("label", "line", "odds", "prob", "ev_pct"):
                if prev_map[key].get(field) != new_map[key].get(field):
                    changes.append({"market": key[0], "selection": key[1], "field": field,
                                    "old": prev_map[key].get(field), "new": new_map[key].get(field)})
    return changes


def _append_reanalyze_audit(record, audit_path=None):
    """Registra cada re-análisis del dueño (JSONL local, fuera del payload público)."""
    import json as _json
    from datetime import datetime, timezone
    from pathlib import Path

    path = Path(audit_path or os.environ.get("MAVERICKS_REANALYZE_AUDIT")
                or (Path(__file__).resolve().parent / "logs" / "reanalyze_audit.jsonl"))
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {"ts": datetime.now(timezone.utc).astimezone().isoformat(timespec="minutes"), **record}
    with path.open("a", encoding="utf-8") as fh:
        fh.write(_json.dumps(rec, ensure_ascii=False) + "\n")
    return path


def run_reanalyze_nba(
    date_str: str, include_live: bool = False, reason: str = "",
    export_slim: bool = False,
    freeze_only: bool = False, watch_only: bool = False,
) -> None:
    """Re-análisis privado NBA: sync fresco + recálculo solo `pre` (o `in` con flag).

    freeze_only: congela partidos pre con odds reales (is_frozen=1, source='bake'),
                 no sobrescribe congelados existentes.
    watch_only:  reanálisis de partidos pre afectados por cambios de línea/lesiones,
                 registra auditoría de diff.
    """
    from datetime import date as _date_cls, timedelta as _td
    from datetime import datetime, timezone

    from data_connectors import DataConnector
    from web_app import get_games_for_date

    db = Database()
    start = (_date_cls.fromisoformat(date_str) - _td(days=2)).isoformat()
    prev_by_id = {g["game_id"]: (g.get("two_picks") or []) for g in get_games_for_date(db, date_str)}
    print(f"=== NBA {'FREEZE' if freeze_only else 'WATCH' if watch_only else 'REANALYZE'} {date_str} · ESPN fresco desde {start} ===")
    sync = DataConnector(db).refresh_scores(
        start_date=start, days=5, fresh=True, espn_only=True,
        replace_frozen_date=date_str,
    )
    print(f"  sync={sync}")
    for game in db.get_games(date_str, days=1):
        st = str(game.get("status") or "").lower()
        _is_pre = st in ("scheduled", "pre", "pregame")
        _is_live = "progress" in st or st == "live"
        eligible = _is_pre or (include_live and _is_live)
        if not eligible:
            continue
        gid = str(game["game_id"])
        # En modo freeze_only: no sobrescribir predicciones ya congeladas.
        if freeze_only:
            existing_pred = db.get_prediction(gid)
            if existing_pred and int(existing_pred.get("is_frozen") or 0) == 1:
                print(f"  {gid} {game['away_abbr']}@{game['home_abbr']} ya congelado, se omite")
                continue
        prev = prev_by_id.get(gid, [])
        analysis = analyze_game(db, game)
        new_picks = analysis.get("two_picks") or []
        diff = _reanalyze_diff(prev, new_picks)
        _frozen_source_val = "bake" if _is_pre else ("live_reanalyze" if _is_live else None)
        _is_frozen_val = 1 if _is_pre else 0
        # Sobrescribir is_frozen/frozen_source tras analyze_game (que usa _store_prediction)
        existing_after = db.get_prediction(gid)
        if existing_after:
            db.upsert_prediction({
                **existing_after,
                "is_frozen": _is_frozen_val,
                "frozen_source": _frozen_source_val,
                "frozen_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="minutes") if _is_pre else existing_after.get("frozen_at"),
            })
        _append_reanalyze_audit({
            "sport": "nba", "game_id": gid, "date": date_str, "reason": reason,
            "include_live": include_live, "previous": prev, "new": new_picks, "changes": diff,
            "freeze_only": freeze_only, "watch_only": watch_only,
        })
        print(f"  {gid} {game['away_abbr']}@{game['home_abbr']} cambios={len(diff)} motivo={reason!r} frozen={_is_frozen_val} source={_frozen_source_val}")
        for pick in new_picks:
            prob = pick.get("prob")
            odds = pick.get("odds")
            ev_pct = pick.get("ev_pct")
            prob_text = f"{float(prob):.1%}" if prob is not None else "pendiente"
            odds_text = f"{float(odds):.2f}" if odds is not None else "pendiente"
            ev_text = f"{float(ev_pct):+.1f}%" if ev_pct is not None else "pendiente"
            print(
                f"    {pick.get('market')} {pick.get('selection')} {pick.get('label')} "
                f"prob={prob_text} cuota={odds_text} EV={ev_text}"
            )
        if not new_picks:
            print("    Sin picks +EV con línea y cuotas completas.")
    if export_slim:
        dest = export_nba_slim()
        print(f"=== NBA SLIM exportada: {dest} ===")


def run_nhl_engine(date_str: str, export_slim: bool = False, reanalyze: bool = False,
                   include_live: bool = False, reason: str = "",
                   freeze_only: bool = False, watch_only: bool = False) -> None:
    """Runner NHL v1.3: sync + settle + análisis + snapshots (+ slim).

    Uso: python run_engine.py nhl 2026-12-15 [--slim]
    Escribe en la BD NHL (MAVERICKS_NHL_DB o nhl_analytics.db); no toca
    la BD de NBA. En producción READ_ONLY la web lee nhl_slim.db si
    existe o sintetiza en memoria; este runner es el paso offline
    diario (o POST /api/nhl/sync con token en local)."""
    from datetime import date as _date
    from datetime import datetime, timezone

    import nhl_db
    from data_connectors import NHLConnector
    from nhl_engine import analyze_nhl, goalie_assessment
    from tzutil import parse_instant_utc

    conn = nhl_db.connect(readonly=False)
    try:
        connector = NHLConnector()
        summary = connector.sync_date(conn, date_str)
        settled = nhl_db.settle_finished(conn)
        print(f"=== NHL {'FREEZE' if freeze_only else 'WATCH' if watch_only else 'MOTOR'} {date_str} · sync={summary} liquidados={settled} ===")
        # Recuperación retroactiva (v2.0.7): snapshots locales + slim previa en Git.
        def _odds_age_minutes(raw_lines) -> tuple[str | None, float | None]:
            stamps = [v.get("captured_at") for v in (raw_lines or {}).values() if v.get("captured_at")]
            if not stamps:
                return None, None
            latest = max(stamps)
            instant = parse_instant_utc(latest)
            if instant is None:
                return latest, None
            age = (datetime.now(timezone.utc) - instant).total_seconds() / 60.0
            return latest, max(age, 0.0)

        for game in nhl_db.get_games(conn, date_str):
            # En modo freeze_only: solo procesar partidos pre (scheduled).
            if freeze_only and str(game.get("status") or "").lower() != "scheduled":
                continue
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
            odds_timestamp, odds_age_min = _odds_age_minutes(raw_lines)
            goalies = nhl_db.get_goalies(conn, game["game_id"])
            home_goalie = goalies.get(game["home_abbr"]) or nhl_db.get_last_goalie(conn, game["home_abbr"])
            away_goalie = goalies.get(game["away_abbr"]) or nhl_db.get_last_goalie(conn, game["away_abbr"])

            def _goalie_for_engine(row):
                if not row:
                    return None
                return {
                    "name": row.get("player_name") or row.get("name") or "",
                    "confirmed": bool(row.get("confirmed")),
                    "save_pct": row.get("save_pct"),
                }

            injuries_all = nhl_db.get_injuries_for_teams(
                conn, game["home_abbr"], game["away_abbr"])
            home_injuries = [r for r in injuries_all if r.get("team_abbr") == game["home_abbr"]]
            away_injuries = [r for r in injuries_all if r.get("team_abbr") == game["away_abbr"]]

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
                home_goalie=_goalie_for_engine(home_goalie),
                away_goalie=_goalie_for_engine(away_goalie),
                home_rest_days=_rest_days(game["home_abbr"]),
                away_rest_days=_rest_days(game["away_abbr"]),
                home_injuries=home_injuries, away_injuries=away_injuries,
                home_games_last4=nhl_db.count_games_last4(conn, game["home_abbr"], date_str),
                away_games_last4=nhl_db.count_games_last4(conn, game["away_abbr"], date_str),
                odds_timestamp=odds_timestamp, odds_age_min=odds_age_min,
            )
            probs = analysis["probabilities"]
            # No pisar una predicción ya congelada (bake previo o recuperada).
            _existing_pred = nhl_db.get_prediction(conn, game["game_id"])
            _st_low_r = str(game.get("status") or "").lower()
            _is_scheduled = _st_low_r == "scheduled"
            _is_live = "progress" in _st_low_r or _st_low_r == "live"
            _eligible_re = bool(reanalyze and (_is_scheduled or (include_live and _is_live)))
            _skip_overwrite = bool(_existing_pred and _existing_pred.get("is_frozen")) and not _eligible_re
            _prev_picks_re = []
            if reanalyze and _existing_pred:
                try:
                    import json as _json_re

                    _prev_picks_re = ((_json_re.loads(_existing_pred.get("features_json") or "{}") or {}).get("two_picks") or [])
                except Exception:
                    _prev_picks_re = []
            _existing_features = {}
            if _skip_overwrite:
                import json as _json_runner

                try:
                    _existing_features = _json_runner.loads(_existing_pred.get("features_json") or "{}") or {}
                except Exception:
                    _existing_features = {}
            # is_frozen: 1 para pre-game (scheduled) o skip_overwrite; 0 para live reanalyze
            _is_frozen_val = 1 if (_skip_overwrite or _is_scheduled) else 0
            # frozen_source: bake para scheduled, live_reanalyze para live reanalize, None para otros
            if _skip_overwrite:
                _frozen_src = _existing_pred.get("frozen_source")
            elif _is_scheduled:
                _frozen_src = "bake"
            elif _is_live and include_live and reanalyze:
                _frozen_src = "live_reanalyze"
            else:
                _frozen_src = None
            _frozen_at = ((_existing_pred.get("frozen_at") if _skip_overwrite else None)
                          or (datetime.now(timezone.utc).astimezone().isoformat(timespec="minutes")
                              if _is_scheduled else None))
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
                "features": _existing_features if _skip_overwrite else {"two_picks": analysis.get("two_picks") or []},
                "lambda_home": analysis["projection"]["exp_home_goals"],
                "lambda_away": analysis["projection"]["exp_away_goals"],
                "p_home_reg": probs.get("p_home_reg"), "p_draw_reg": probs.get("p_draw_reg"),
                "p_away_reg": probs.get("p_away_reg"),
                "p_home_2way": probs.get("p_home_2way"), "p_away_2way": probs.get("p_away_2way"),
                "total_60": probs.get("total_60"), "total_full": probs.get("total_full"),
                "odds_timestamp": odds_timestamp,
                "ev_basis": "offered" if odds else None,
                "metrics_source": analysis.get("metrics_source"),
                "model_version": analysis.get("model_version"),
                "is_frozen": _is_frozen_val,
                "frozen_source": _frozen_src,
                "frozen_at": _frozen_at,
            })
            # Re-guardar porteros con GSAx/delta ya calculados por el motor.
            for _side, _abbr, _stats in (
                ("home", game["home_abbr"], home_stats),
                ("away", game["away_abbr"], away_stats),
            ):
                _row = goalies.get(_abbr)
                if _row and _row.get("player_name"):
                    _assess = goalie_assessment(_goalie_for_engine(_row), _stats)
                    nhl_db.save_goalie(conn, game["game_id"], _abbr, {
                        "name": _row.get("player_name"),
                        "confirmed": bool(_row.get("confirmed")),
                        "save_pct": _row.get("save_pct"),
                        "gsax_proxy": _assess["gsax_proxy"],
                        "goalie_delta": _assess["goalie_delta"],
                    })
            frozen = not analysis.get("odds_stale")
            # Snapshots solo pre-partido: en vivo/final no se pisa la captura original.
            if not _skip_overwrite and str(game.get("status") or "").lower() == "scheduled":
                nhl_db.save_snapshots(conn, game, analysis, frozen=frozen)
            if _eligible_re and not _skip_overwrite:
                _diff_re = _reanalyze_diff(_prev_picks_re, analysis.get("two_picks") or [])
                _append_reanalyze_audit({
                    "sport": "nhl", "game_id": game["game_id"], "date": date_str,
                    "reason": reason, "include_live": include_live,
                    "previous": _prev_picks_re, "new": analysis.get("two_picks") or [], "changes": _diff_re,
                })
                print(f"  REANALYZE {game['game_id']} cambios={len(_diff_re)} motivo={reason!r}")
            print(
                f"  {game['game_id']} {game['away_abbr']}@{game['home_abbr']} "
                f"status={game['status']} exp={analysis['projection']['exp_home_goals']:.2f}-"
                f"{analysis['projection']['exp_away_goals']:.2f} ml_home={probs.get('ml_home')}"
            )
        # Recuperación retroactiva DESPUÉS de analizar (no pisar lo recuperado):
        # snapshots locales pre-partido primero, slim previa en Git después.
        _rec_snap = nhl_db.recover_frozen_from_snapshots(conn)
        _prev_slim = _extract_prev_nhl_slim()
        _rec_git = nhl_db.recover_frozen_from_previous_slim(conn, _prev_slim) if _prev_slim else {"recovered_git": 0}
        print(
            f"=== NHL RECUPERACIÓN: snapshots={_rec_snap.get('recovered_snapshot', 0)} "
            f"git={_rec_git.get('recovered_git', 0)} sin_snapshot={_rec_snap.get('missing', 0)} ==="
        )
        print(f"=== NHL MOTOR {date_str}: predicciones+snapshots guardados ===")
        if export_slim:
            from pathlib import Path

            dest = Path(__file__).resolve().parent / "nhl_slim.db"
            nhl_db.export_slim(conn, dest)
            print(f"=== NHL SLIM exportada: {dest} ===")
    finally:
        conn.close()


if __name__ == "__main__":
    _reason_val = ""
    if "--reason" in sys.argv:
        _ri = sys.argv.index("--reason")
        if _ri + 1 < len(sys.argv):
            _reason_val = sys.argv[_ri + 1]
    _is_reanalyze = "--reanalyze" in sys.argv
    _include_live = "--include-live" in sys.argv
    _freeze_only = "--freeze-only" in sys.argv
    _watch_only = "--watch-only" in sys.argv
    if len(sys.argv) > 1 and sys.argv[1].lower() == "nhl":
        from config import local_today as _local_today

        _args = sys.argv[2:]
        _date_arg = next((a for a in _args if not a.startswith("-")), None)
        run_nhl_engine(_date_arg or _local_today().isoformat(), export_slim="--slim" in _args,
                       reanalyze=_is_reanalyze or _watch_only, include_live=_include_live or _watch_only,
                       reason=_reason_val,
                       freeze_only=_freeze_only, watch_only=_watch_only)
    else:
        _positional = [a for a in sys.argv[1:] if not a.startswith("-") and a != _reason_val]
        date_str = _positional[0] if _positional else "2026-12-04"
        if _is_reanalyze:
            run_reanalyze_nba(
                date_str, include_live=_include_live, reason=_reason_val,
                export_slim="--slim" in sys.argv,
                freeze_only=_freeze_only, watch_only=_watch_only,
            )
        else:
            run_engine(date_str)
            backfill_l5()
        if "--slim" in sys.argv and not _is_reanalyze:
            _dest = export_nba_slim()
            print(f"=== NBA SLIM exportada: {_dest} ===")
            _dest_fb = export_football_slim()
            print(f"=== FÚTBOL SLIM exportada: {_dest_fb} ===")
