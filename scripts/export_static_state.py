# -*- coding: utf-8 -*-
"""Exporta estado estático solo-lectura desde *_slim.db hacia docs/data/state.json.

Reutiliza la lógica unificada de ``analytics_service.py`` (Fase 1 y 2) sin
escribir jamás en SQLite y sincroniza los assets PWA mínimos desde ``web/``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("MAVERICKS_READ_ONLY", "1")

from analytics_service import (  # noqa: E402
    _apply_data_integrity,
    _apply_freshness_integrity,
    _apply_playability_gate,
    _frozen_analysis,
    _frozen_clv_summary,
    _injury_audit,
    _json_map,
    two_picks_from_prediction,
)
from config import DEFAULT_WEIGHTS, local_today  # noqa: E402
from nba_schedule import canonical_nba_games  # noqa: E402
from tzutil import parse_instant_utc  # noqa: E402

ALLOWED_MARKETS = {"total", "ml", "spread", "tt_home", "tt_away"}
MAX_STATE_BYTES = 5 * 1024 * 1024  # 5 MB
FRESHNESS_THRESHOLD_HOURS = 12  # Umbral razonable de desfaso de generated_at
SOURCE_STALE_HOURS = 6
SYNC_FILES = ("manifest.json", "sw.js")
SYNC_ASSETS = ("mavericks-icon.png", "mavericks-logo.png", "mavericks-logo.svg", "favicon.png")


def _ro_connect(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro&uri=true"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


class _SlimROReader:
    """Adaptador mínimo de solo lectura para _frozen_analysis sobre *_slim.db."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._has_lines = _table_exists(conn, "market_lines")
        self._has_history = _table_exists(conn, "market_lines_history")

    def get_market_lines(self, game_id: str) -> Dict[str, Dict[str, Any]]:
        if not self._has_lines:
            return {}
        rows = self._conn.execute(
            "SELECT * FROM market_lines WHERE game_id=?", (str(game_id),)
        ).fetchall()
        out: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            d = dict(r)
            key = f"{d.get('market')}:{d.get('selection')}"
            out[key] = d
        return out

    def get_market_lines_history(self, game_id: str) -> List[Dict[str, Any]]:
        if not self._has_history:
            return []
        rows = self._conn.execute(
            "SELECT * FROM market_lines_history WHERE game_id=? ORDER BY snapshot_ts",
            (str(game_id),),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_market_consensus(self, game_id: str) -> Dict[str, Any]:
        return {}

    def get_team_records(self, abbr: str, game_date: Optional[str] = None) -> Dict[str, Any]:
        return {}

    def get_team_recent_games(
        self, abbr: str, game_date: Optional[str] = None, limit: int = 10
    ) -> List[Dict[str, Any]]:
        return []

    def get_h2h(self, away: str, home: str, game_date: Optional[str] = None) -> Dict[str, Any]:
        return {}


def _sanitize_pick(pick: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    market = str(pick.get("market") or "").lower()
    if market not in ALLOWED_MARKETS:
        return None
    odds_raw = pick.get("odds")
    odds_val: Optional[float] = None
    if odds_raw is not None:
        try:
            f = float(odds_raw)
            odds_val = round(f, 2) if f > 1.0 else None
        except (TypeError, ValueError):
            odds_val = None
    ev_val: Optional[float] = None
    if odds_val is not None and pick.get("ev_pct") is not None:
        try:
            ev_val = round(float(pick["ev_pct"]), 1)
        except (TypeError, ValueError):
            ev_val = None
    prob_val: Optional[float] = None
    if pick.get("prob") is not None:
        try:
            prob_val = round(float(pick["prob"]), 4)
        except (TypeError, ValueError):
            prob_val = None
    is_frozen = 1 if (pick.get("is_frozen") or pick.get("frozen")) else 0
    return {
        "market": market,
        "selection": pick.get("selection"),
        "label": pick.get("label") or "",
        "line": pick.get("line"),
        "prob": prob_val,
        "odds": odds_val,
        "ev_pct": ev_val,
        "edge_novig": pick.get("edge_novig"),
        "odds_pending": odds_val is None or bool(pick.get("odds_pending")),
        "ev_pending": (
            False if pick.get("data_complete") is False
            else ev_val is None or bool(pick.get("ev_pending"))
        ),
        "informational": bool(pick.get("informational")),
        "injury_uncertainty": bool(pick.get("injury_uncertainty")),
        "pick_status": pick.get("pick_status"),
        "data_complete": pick.get("data_complete"),
        "missing_fields": list(pick.get("missing_fields") or []),
        "frozen": bool(is_frozen),
        "is_frozen": is_frozen,
        "result": pick.get("result"),
    }


def _normalize_prediction_row(row: Dict[str, Any]) -> Dict[str, Any]:
    pred = dict(row)
    pred["features"] = _json_map(pred.get("features_json") or pred.get("features"))
    pred["odds"] = _json_map(pred.get("odds_json") or pred.get("odds"))
    pred["ev"] = _json_map(pred.get("ev_json") or pred.get("ev"))
    return pred


def _build_nba_payload(nba_db: Path, target_date: str) -> Dict[str, Any]:
    if not nba_db.exists():
        return {"available": False, "date": target_date, "games": [], "counts": {"games": 0, "predictions": 0}}
    conn = _ro_connect(nba_db)
    try:
        total_games = conn.execute("SELECT COUNT(*) FROM games").fetchone()[0] if _table_exists(conn, "games") else 0
        total_preds = conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0] if _table_exists(conn, "predictions") else 0

        if not _table_exists(conn, "games"):
            return {"available": True, "date": target_date, "games": [], "counts": {"games": total_games, "predictions": total_preds}}

        target_day = date.fromisoformat(target_date)
        date_start = (target_day - timedelta(days=1)).isoformat()
        date_end = (target_day + timedelta(days=1)).isoformat()
        rows = conn.execute(
            "SELECT * FROM games WHERE game_date BETWEEN ? AND ? "
            "AND game_id NOT LIKE 'oddsapi_%' "
            "ORDER BY start_time_utc, start_time, game_id",
            (date_start, date_end),
        ).fetchall()
        games_for_date = canonical_nba_games(
            [dict(row) for row in rows], {target_date}
        )

        reader = _SlimROReader(conn)
        has_preds = _table_exists(conn, "predictions")
        games_out: List[Dict[str, Any]] = []
        for game in games_for_date:
            gid = str(game.get("game_id") or "")
            stored: Optional[Dict[str, Any]] = None
            if has_preds:
                pr = conn.execute("SELECT * FROM predictions WHERE game_id=?", (gid,)).fetchone()
                if pr:
                    stored = _normalize_prediction_row(dict(pr))

            two_picks: List[Dict[str, Any]] = []
            injury_audit: Dict[str, Any] = {
                "home_out_count": 0,
                "away_out_count": 0,
                "total_out_count": 0,
                "high_injury_uncertainty": False,
            }
            data_integrity: Dict[str, Any] = {
                "data_complete": False,
                "missing_fields": ["prediction_missing"],
            }
            clv: Dict[str, Any] = _frozen_clv_summary({})
            is_frozen = 0

            if stored is not None:
                is_frozen = 1 if stored.get("is_frozen") else 0
                try:
                    analysis = _frozen_analysis(reader, game, stored, DEFAULT_WEIGHTS)
                    raw_picks = analysis.get("two_picks") or []
                    data_integrity = analysis.get("data_integrity") or data_integrity
                    injury_audit = analysis.get("injury_audit") or _injury_audit(stored.get("features") or {})
                    clv = analysis.get("clv") or _frozen_clv_summary(stored)
                except Exception:
                    raw_picks = two_picks_from_prediction(
                        stored, game.get("home_abbr"), game.get("away_abbr"), weights=DEFAULT_WEIGHTS
                    )
                    data_integrity = stored.get("features", {}).get("data_integrity") or {
                        "data_complete": False,
                        "missing_fields": ["integrity_metadata"],
                    }
                    _apply_data_integrity(data_integrity, [], raw_picks)
                    _apply_playability_gate(raw_picks)
                    injury_audit = _injury_audit(stored.get("features") or {})
                    clv = _frozen_clv_summary(stored, reader.get_market_lines(gid), reader.get_market_lines_history(gid))

                for p in raw_picks:
                    sp = _sanitize_pick(p)
                    if sp is not None:
                        if injury_audit.get("high_injury_uncertainty"):
                            sp["injury_uncertainty"] = True
                        two_picks.append(sp)
                    if len(two_picks) >= 2:
                        break

            games_out.append({
                "game_id": gid,
                "game_date": game.get("game_date"),
                "start_time": game.get("start_time"),
                "start_time_utc": game.get("start_time_utc"),
                "status": game.get("status") or "",
                "status_detail": game.get("status_detail") or "",
                "away_abbr": game.get("away_abbr"),
                "home_abbr": game.get("home_abbr"),
                "away_score": game.get("away_score"),
                "home_score": game.get("home_score"),
                "is_frozen": is_frozen,
                "two_picks": two_picks[:2],
                "injury_audit": injury_audit,
                "data_integrity": data_integrity,
                "data_complete": data_integrity.get("data_complete"),
                "missing_fields": data_integrity.get("missing_fields", []),
                "clv": clv,
            })

        return {
            "available": True,
            "date": target_date,
            "games": games_out,
            "counts": {
                "games": total_games,
                "predictions": total_preds,
                "today_games": len(games_out),
                "today_picks": sum(len(g["two_picks"]) for g in games_out),
            },
        }
    finally:
        conn.close()


def _source_freshness(nba_db: Path, now_utc: datetime) -> Dict[str, Any]:
    if not nba_db.exists():
        return {
            "age_hours": None,
            "stale_sources": ["sync", "schedule", "odds", "injuries", "statistics"],
            "source_timestamps": {},
        }
    conn = _ro_connect(nba_db)
    try:
        timestamps: Dict[str, Any] = {}
        sources = {
            "sync": ("settings_meta", None),
            "schedule": ("games", "updated_at"),
            "odds": ("market_lines", "updated_at"),
            "injuries": ("injuries_log", "snapshot_ts"),
            "statistics": ("team_stats", "updated_at"),
        }
        for source, (table, column) in sources.items():
            timestamp = None
            if _table_exists(conn, table):
                if column is None:
                    row = conn.execute(
                        "SELECT value FROM settings_meta WHERE key='last_live_sync'"
                    ).fetchone()
                    if row:
                        try:
                            timestamp = json.loads(row[0])
                        except (TypeError, ValueError):
                            timestamp = row[0]
                else:
                    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                    if column in columns:
                        row = conn.execute(
                            f"SELECT MAX({column}) FROM {table}"
                        ).fetchone()
                        timestamp = row[0] if row else None
            timestamps[source] = timestamp

        ages: List[float] = []
        stale_sources: List[str] = []
        for source, timestamp in timestamps.items():
            instant = parse_instant_utc(timestamp)
            if instant is None:
                stale_sources.append(source)
                continue
            age_hours = max((now_utc - instant).total_seconds() / 3600.0, 0.0)
            ages.append(age_hours)
            if age_hours > SOURCE_STALE_HOURS:
                stale_sources.append(source)
        return {
            "age_hours": round(max(ages), 2) if ages else None,
            "stale_sources": sorted(stale_sources),
            "source_timestamps": timestamps,
        }
    finally:
        conn.close()


def _summarize_sport_db(db_path: Path, games_table: str, preds_table: str) -> Dict[str, Any]:
    if not db_path.exists():
        return {"available": False, "games": 0, "predictions": 0, "latest_date": None}
    conn = _ro_connect(db_path)
    try:
        games = conn.execute(f"SELECT COUNT(*) FROM {games_table}").fetchone()[0] if _table_exists(conn, games_table) else 0
        preds = conn.execute(f"SELECT COUNT(*) FROM {preds_table}").fetchone()[0] if _table_exists(conn, preds_table) else 0
        latest = None
        if _table_exists(conn, games_table):
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({games_table})")}
            date_col = "game_date" if "game_date" in cols else ("match_date" if "match_date" in cols else None)
            if date_col:
                row = conn.execute(f"SELECT MAX({date_col}) FROM {games_table}").fetchone()
                latest = row[0] if row else None
        return {
            "available": True,
            "games": int(games),
            "predictions": int(preds),
            "latest_date": latest,
        }
    finally:
        conn.close()


def sync_static_assets(web_dir: Path, docs_dir: Path) -> List[str]:
    """Copia manifest.json, sw.js e iconos desde web/ hacia docs/."""
    synced: List[str] = []
    docs_dir.mkdir(parents=True, exist_ok=True)
    for fname in SYNC_FILES:
        src = web_dir / fname
        if src.exists():
            shutil.copy2(src, docs_dir / fname)
            synced.append(fname)
    assets_src = web_dir / "assets"
    if assets_src.exists():
        assets_dst = docs_dir / "assets"
        assets_dst.mkdir(parents=True, exist_ok=True)
        for aname in SYNC_ASSETS:
            src = assets_src / aname
            if src.exists():
                shutil.copy2(src, assets_dst / aname)
                synced.append(f"assets/{aname}")
    return synced


def _check_export_health(
    payload: Dict[str, Any],
    now_utc: datetime,
    root: Path = ROOT,
) -> List[str]:
    """Diagnóstico ligero de frescura y cobertura del exportador estático.

    Devuelve una lista de warnings (strings) sin lanzar excepciones, para que
    el exportador nunca falle por salud solo-lectura. Los warnings son útiles
    en logs de GitHub Actions y no rompen el contrato JSON de state.json.

    Distingue entre:
      * "día sin calendario real" (games == 0 pero available == True): solo
        informativo, no es fallo de fuente.
      * "posible caída de fuente" (available == False o bloque inválido): sí
        es señal de alarma para revisar la conexión a ESPN/la slim DB.
    """
    warnings: List[str] = []

    # 1. Frescura de generated_at
    gen = payload.get("generated_at")
    if not gen or not isinstance(gen, str) or not gen.endswith("Z"):
        warnings.append(
            "WARN [export_health]: generated_at ausente o con formato inválido en state.json"
        )
    else:
        try:
            gen_dt = datetime.fromisoformat(gen.replace("Z", "+00:00"))
            if now_utc.tzinfo is None:
                now_utc = now_utc.replace(tzinfo=timezone.utc)
            delta_hours = (now_utc - gen_dt).total_seconds() / 3600.0
            if abs(delta_hours) > FRESHNESS_THRESHOLD_HOURS:
                warnings.append(
                    f"WARN [export_health]: generated_at desfasado {delta_hours:.1f}h del ahora "
                    f"(umbral {FRESHNESS_THRESHOLD_HOURS}h)"
                )
        except (ValueError, TypeError):
            warnings.append("WARN [export_health]: generated_at no se pudo parsear en state.json")

    # 2. Cobertura por deporte esperado (nba, nhl, football)
    #    Consume sport_health normalizado cuando exista, con fallback a la
    #    estructura actual (counts anidado / claves en raíz).
    sport_blocks: Dict[str, Dict[str, Any]] = {}
    sh = payload.get("sport_health") or {}
    for sport in ("nba", "nhl", "football"):
        sh_block = sh.get(sport) or {}
        if sh_block:
            sport_blocks[sport] = sh_block
        else:
            raw = payload.get(sport) or {}
            sport_blocks[sport] = raw

    for sport, block in sport_blocks.items():
        if not isinstance(block, dict):
            warnings.append(
                f"WARN [export_health]: bloque '{sport}' ausente o inválido en state.json "
                f"(posible caída de fuente)"
            )
            continue

        available = block.get("available", True)

        # Extraer conteos (sport_health ya está normalizado)
        raw_games = block.get("games", 0)
        if isinstance(raw_games, list):
            games_count = len(raw_games)
        else:
            try:
                games_count = int(raw_games)
            except (TypeError, ValueError):
                games_count = 0
        preds_count = int(block.get("predictions", 0) or 0)
        today_games = int(block.get("today_games", games_count) or 0)
        today_picks = int(block.get("today_picks", preds_count) or 0)

        # a) Bloque inválido o no disponible -> posible caída de fuente
        if not available:
            warnings.append(
                f"WARN [export_health]: deporte '{sport}' no disponible "
                f"(available=False; posible caída de fuente o DB vacía)"
            )
            continue

        # b) Sin juegos para la fecha -> día sin calendario real (no es fallo)
        if games_count == 0:
            print(
                f"INFO [export_health]: deporte '{sport}' con 0 juegos para la fecha "
                f"(día sin calendario real, sin acción requerida)",
                file=sys.stderr,
            )
            continue

        # c) Juegos pero sin predicciones -> revisar si es normal o caída de fuente
        if preds_count == 0:
            warnings.append(
                f"WARN [export_health]: deporte '{sport}' con {games_count} juegos "
                f"pero 0 predicciones en state.json (verificar captura de cierres)"
            )

        # d) Resumen de cobertura para logs de GitHub Actions
        print(
            f"INFO [export_health]: {sport} juegos={games_count} "
            f"predicciones={preds_count} picks_hoy={today_picks}",
            file=sys.stderr,
        )

    # 3. sw.js coincide entre web/ y docs/
    docs_sw = root / "docs" / "sw.js"
    web_sw = root / "web" / "sw.js"
    if web_sw.exists():
        if not docs_sw.exists():
            warnings.append(
                "WARN [export_health]: docs/sw.js ausente mientras web/sw.js existe "
                f"(PWA desactualizada; ejecutar export con --sync-assets)"
            )
        else:
            try:
                docs_hash = hashlib.sha256(docs_sw.read_bytes()).hexdigest()
                web_hash = hashlib.sha256(web_sw.read_bytes()).hexdigest()
                if docs_hash != web_hash:
                    warnings.append(
                        "WARN [export_health]: docs/sw.js no coincide con web/sw.js "
                        f"(PWA desactualizada; ejecutar export con --sync-assets)"
                    )
            except OSError:
                warnings.append(
                    "WARN [export_health]: no se pudo comparar docs/sw.js con web/sw.js"
                )

    return warnings


def _validate_state_payload(payload: Dict[str, Any]) -> None:
    """Valida el esquema mínimo y reglas clave antes de escribir docs/data/state.json."""
    if payload.get("mode") != "static_slim":
        raise ValueError(f"mode inválido en state.json: {payload.get('mode')!r}")
    gen = payload.get("generated_at")
    if not isinstance(gen, str) or not gen.endswith("Z"):
        raise ValueError(f"generated_at inválido en state.json: {gen!r}")
    if not isinstance(payload.get("date"), str) or not payload["date"]:
        raise ValueError("date vacío o inválido en state.json")
    nba = payload.get("nba")
    if not isinstance(nba, dict) or not isinstance(nba.get("games"), list):
        raise ValueError("nba.games debe ser una lista")
    games = nba["games"]
    counts = nba.get("counts") or {}
    if counts.get("today_games") != len(games):
        raise ValueError(
            f"counts.today_games ({counts.get('today_games')}) != len(nba.games) ({len(games)})"
        )
    for g in games:
        for req_key in ("game_id", "away_abbr", "home_abbr", "two_picks", "injury_audit", "clv"):
            if req_key not in g:
                raise ValueError(f"Falta campo requerido '{req_key}' en juego {g.get('game_id')}")
        picks = g["two_picks"]
        if not isinstance(picks, list) or len(picks) > 2:
            raise ValueError(f"Juego {g['game_id']}: two_picks inválido ({len(picks) if isinstance(picks, list) else type(picks)})")
        if not picks:
            raise ValueError(f"Juego {g['game_id']}: no hay picks exportables")
        for p in picks:
            if p.get("market") not in ALLOWED_MARKETS:
                raise ValueError(f"Mercado no permitido en state.json: {p.get('market')!r}")
            if p.get("odds") is None and p.get("ev_pct") is not None:
                raise ValueError(f"ev_pct debe ser None sin cuota real en juego {g['game_id']}")


def export_static_state(
    root: Path = ROOT,
    target_date: Optional[str] = None,
    sync_assets: bool = True,
    output_path: Optional[Path] = None,
) -> Path:
    date_str = str(target_date or local_today())
    generated_at = datetime.now(timezone.utc)
    freshness = _source_freshness(root / "nba_slim.db", generated_at)
    nba_payload = _build_nba_payload(root / "nba_slim.db", date_str)
    for game in nba_payload.get("games") or []:
        integrity = _apply_freshness_integrity(
            game.get("data_integrity") or {
                "data_complete": bool(game.get("data_complete")),
                "missing_fields": game.get("missing_fields") or [],
            },
            freshness,
            SOURCE_STALE_HOURS,
        )
        game["data_integrity"] = integrity
        game["data_complete"] = integrity["data_complete"]
        game["missing_fields"] = integrity["missing_fields"]
        if not integrity["data_complete"]:
            _apply_data_integrity(integrity, [], game.get("two_picks") or [])
        else:
            _apply_playability_gate(game.get("two_picks") or [])
    nhl_summary = _summarize_sport_db(root / "nhl_slim.db", "nhl_games", "nhl_predictions")
    football_summary = _summarize_sport_db(root / "football_slim.db", "matches", "prediction_snapshots")

    # Bloque normalizado de salud por deporte (aditivo, retrocompatible con
    # nba.counts / nhl.games / football.games existentes).
    def _sport_health_block(block: Dict[str, Any], sport_key: str) -> Dict[str, Any]:
        if not isinstance(block, dict):
            return {"available": False, "games": 0, "predictions": 0, "source": "unknown"}
        counts = block.get("counts") or {}
        if counts:
            # Formato NBA (counts anidado)
            return {
                "available": bool(block.get("available", True)),
                "games": int(counts.get("games", block.get("games", 0))),
                "predictions": int(counts.get("predictions", 0)),
                "today_games": int(counts.get("today_games", 0)),
                "today_picks": int(counts.get("today_picks", 0)),
                "source": "nba_slim.db",
            }
        # Formato NHL / fútbol (claves en raíz)
        return {
            "available": bool(block.get("available", True)),
            "games": int(block.get("games", 0)),
            "predictions": int(block.get("predictions", 0)),
            "latest_date": block.get("latest_date"),
            "source": "nhl_slim.db" if sport_key == "nhl" else "football_slim.db",
        }

    sport_health = {
        "nba": _sport_health_block(nba_payload, "nba"),
        "nhl": _sport_health_block(nhl_summary, "nhl"),
        "football": _sport_health_block(football_summary, "football"),
    }

    payload: Dict[str, Any] = {
        "schema_version": "3.0-static",
        "mode": "static_slim",
        "generated_at": generated_at.isoformat().replace("+00:00", "Z"),
        **freshness,
        "date": nba_payload["date"],
        "nba": nba_payload,
        "nhl": nhl_summary,
        "football": football_summary,
        "sport_health": sport_health,
    }
    _validate_state_payload(payload)

    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    out_path = output_path or (root / "docs" / "data" / "state.json")
    if output_path is None and len(encoded) > MAX_STATE_BYTES:
        raise ValueError(f"{out_path} supera {MAX_STATE_BYTES} bytes ({len(encoded)} bytes)")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(encoded)

    if sync_assets:
        sync_static_assets(root / "web", root / "docs")

    # Chequeos de salud no destructivos (warnings en stdout, no rompen el JSON)
    health_warnings = _check_export_health(payload, generated_at, root=root)
    for w in health_warnings:
        print(w, file=sys.stderr)

    return out_path


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Exporta el estado estático de solo lectura (docs/data/state.json por defecto)."
    )
    parser.add_argument("--date", default=None, help="Fecha YYYY-MM-DD (default: hoy en America/Caracas)")
    parser.add_argument("--no-sync", action="store_true", help="No copiar manifest.json/sw.js/iconos a docs/")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Ruta alternativa de salida (sin el límite de tamaño de docs/data/state.json).",
    )
    args = parser.parse_args()

    out = export_static_state(
        ROOT,
        target_date=args.date,
        sync_assets=not args.no_sync,
        output_path=args.output,
    )
    print(f"Exportado: {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
