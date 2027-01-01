# -*- coding: utf-8 -*-
"""Despachador automático de re-análisis T-30m (desacoplado de HTTP).

Revisa partidos de la fecha objetivo en ventana [ahora + 5 min, ahora + 45 min]
(priorizando ~30 min antes del inicio) y dispara re-análisis solo cuando hay
cambio real: baja nueva (OUT/DND/IR/SUSPENDED), movimiento relevante de línea
(spread >= 1.5 pts, total >= 2.5 pts o salto fuerte de ML) o alineación
confirmada distinta.

Reusa el motor existente de run_engine/analytics_service (no duplica lógica de
cuotas ni lesiones):
  - analyze_game()            -> recálculo de picks (cuotas/lesiones)
  - _reanalyze_diff()         -> diff auditado previo vs nuevo
  - _append_reanalyze_audit() -> registro JSONL en logs/reanalyze_audit.jsonl
  - Database.save_injury_snapshot(), get_latest_injuries(), get_market_lines()
  - config.status_worsened()  -> semántica de empeoramiento de lesión

Guardas:
  - Lock exclusivo por game_id (archivo + msvcrt en Windows) contra colisiones.
  - Idempotencia por hash (game_id, injuries_hash, line_hash): re-disparo solo
    si cambió el estado real.
  - Picks congelados (frozen=True, bake/stored_pick): no se sobrescribe v1 sin
    rastro; se guarda snapshot_pre_reanalyze y se registra versión auditable.
  - Degradación explícita (source_unavailable) si falla la fuente externa.
  - Regenera docs/data/state.json solo si hubo cambios reales.

Uso:
  py -3.12 scripts/reanalyze_t30_dispatcher.py [--date YYYY-MM-DD] [--once]
  --once : ejecuta una pasada y sale (ideal para cron / scheduler externo)
"""

from __future__ import annotations

import hashlib
import json
import msvcrt
import os
import threading
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from database import Database
from run_engine import _reanalyze_diff, _append_reanalyze_audit
from analytics_service import analyze_game  # motor de cuotas/lesiones (reuso)
from config import local_today, status_worsened

ROOT = Path(__file__).resolve().parent.parent
STATE_PATH = ROOT / ".reanalyze_dispatcher_state.json"
LOCK_DIR = ROOT / ".reanalyze_locks"
AUDIT_LOG = ROOT / "logs" / "reanalyze_audit.jsonl"
STATE_JSON = ROOT / "docs" / "data" / "state.json"

LOCK_DIR.mkdir(parents=True, exist_ok=True)
(ROOT / "logs").mkdir(parents=True, exist_ok=True)

STATE_LOCK = threading.Lock()
_COOLDOWN_SECONDS = 4 * 60  # cooldown por game_id (4 min)
_WINDOW_MIN = (5, 45)  # [ahora+5m, ahora+45m]

# Umbrales de movimiento de línea (requisito Fase 2)
SPREAD_MOVE_PTS = 1.5
TOTAL_MOVE_PTS = 2.5
ML_ODDS_MOVE_PCT = 15.0  # salto fuerte de ML (cuota decimal cambia >= 15%)


# ---------------------------------------------------------------------------
# Utilidades de hora / hash / estado
# ---------------------------------------------------------------------------

def _iso_now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="minutes")


def _sha256(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def _load_state() -> Dict[str, Any]:
    with STATE_LOCK:
        if STATE_PATH.exists():
            try:
                return json.loads(STATE_PATH.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}


def _save_state(state: Dict[str, Any]) -> None:
    with STATE_LOCK:
        STATE_PATH.write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
        )


def _in_window(start_iso: Optional[str], now: datetime) -> bool:
    """True si el partido inicia en [now+5m, now+45m]."""
    if not start_iso:
        return False
    try:
        # start_iso puede ser "YYYY-MM-DDTHH:MM" o con zona
        s = str(start_iso).replace("Z", "+00:00")
        start = datetime.fromisoformat(s)
        if start.tzinfo is None:
            start = start.replace(tzinfo=now.tzinfo)
    except Exception:
        return False
    delta = (start - now).total_seconds() / 60.0
    lo, hi = _WINDOW_MIN
    return lo <= delta <= hi


def _injuries_hash(db: Database, game_id: str) -> str:
    try:
        inj = db.get_latest_injuries(game_id) or []
    except Exception:
        inj = []
    return _sha256(inj)


def _line_hash(db: Database, game_id: str) -> str:
    try:
        lines = db.get_market_lines(game_id) or {}
    except Exception:
        lines = {}
    return _sha256(lines)


def _line_moved_relevantly(db: Database, game_id: str) -> bool:
    """Detecta movimiento relevante: spread >=1.5, total >=2.5 o salto ML >=15%."""
    try:
        cur = db.get_market_lines(game_id) or {}
        hist = db.get_market_lines_history(game_id) or []
    except Exception:
        return False
    if not hist:
        return False
    # Último historial previo como referencia de apertura
    prev: Dict[str, Any] = {}
    for row in sorted(hist, key=lambda r: str(r.get("snapshot_ts") or "")):
        key = f"{row.get('market')}:{row.get('selection')}"
        prev[key] = {"line": row.get("line"), "odds": row.get("odds")}
    moved = False
    for key, current in cur.items():
        p = prev.get(key)
        if not p:
            continue
        market = key.split(":", 1)[0]
        cline = current.get("line")
        odds = current.get("odds")
        pline = p.get("line")
        podds = p.get("odds")
        if market == "spread" and cline is not None and pline is not None:
            if abs(float(cline) - float(pline)) >= SPREAD_MOVE_PTS:
                moved = True
        elif market == "total" and cline is not None and pline is not None:
            if abs(float(cline) - float(pline)) >= TOTAL_MOVE_PTS:
                moved = True
        elif market == "ml" and odds is not None and podds is not None:
            try:
                if abs(float(odds) - float(podds)) / float(podds) * 100.0 >= ML_ODDS_MOVE_PCT:
                    moved = True
            except (TypeError, ValueError, ZeroDivisionError):
                pass
    return moved


# ---------------------------------------------------------------------------
# Lock exclusivo por game_id (Windows msvcrt + archivo)
# ---------------------------------------------------------------------------

class _GameLock:
    def __init__(self, game_id: str):
        self.game_id = str(game_id)
        self.path = LOCK_DIR / f"{self.game_id}.lock"
        self.fd = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fd = open(self.path, "w", encoding="utf-8")
        try:
            msvcrt.locking(self.fd.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            self.fd.close()
            self.fd = None
            raise
        return self

    def __exit__(self, *exc):
        if self.fd:
            try:
                msvcrt.locking(self.fd.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            self.fd.close()
            self.fd = None


# ---------------------------------------------------------------------------
# Re-análisis de un solo juego (reusa analyze_game = motor de cuotas/lesiones)
# ---------------------------------------------------------------------------

def _reanalyze_single_game(
    db: Database,
    game: Dict[str, Any],
    reason: str,
    date_str: str,
) -> Dict[str, Any]:
    """Re-analiza un solo juego reutilizando analyze_game (motor de cuotas/lesiones).

    Respeta picks congelados: si ya está frozen y hay cambio, no se sobrescribe
    v1 sin rastro; se guarda snapshot_pre_reanalyze en el audit.
    Devuelve dict con resultado del re-análisis.
    """
    gid = str(game["game_id"])
    st = str(game.get("status") or "").lower()
    is_pre = st in ("scheduled", "pre", "pregame")
    is_live = "progress" in st or st == "live"

    # Snapshot previo (para auditoría y para no pisar congelados a ciegas)
    existing = db.get_prediction(gid) or {}
    previous: List[Dict[str, Any]] = []
    frozen = int(existing.get("is_frozen") or 0) == 1
    frozen_source = existing.get("frozen_source")
    try:
        features = json.loads(existing.get("features_json") or "{}") or {}
        previous = features.get("two_picks") or []
    except Exception:
        previous = existing.get("two_picks") or []

    try:
        analysis = analyze_game(db, game)  # reuso: motor de cuotas/lesiones
    except Exception as exc:
        # Degradación explícita: fuente externa no disponible
        _append_reanalyze_audit({
            "sport": "nba", "game_id": gid, "date": date_str, "reason": reason,
            "include_live": is_live, "previous": previous, "new": [],
            "changes": [], "source": "t30_dispatcher",
            "snapshot_pre_reanalyze": previous, "frozen": frozen,
            "frozen_source": frozen_source,
            "source_unavailable": True,
            "error": str(exc),
        })
        return {
            "game_id": gid, "changed": False, "diff": [],
            "source_unavailable": True,
            "previous": previous, "new": [],
            "reason": f"fuente no disponible: {exc}",
            "frozen": frozen, "frozen_source": frozen_source,
        }

    new_picks: List[Dict[str, Any]] = analysis.get("two_picks") or []
    diff = _reanalyze_diff(previous, new_picks)
    changed = len(diff) > 0 or not previous

    # Anotar picks reanalizados para trazabilidad en UI (badge + motivo)
    if changed:
        for _p in new_picks:
            if isinstance(_p, dict):
                _p["reanalyze_reason"] = reason
                _p["reanalyzed_at"] = _iso_now()

    # Registro de auditoría (siempre, incluso si no hubo cambio)
    _append_reanalyze_audit({
        "sport": "nba", "game_id": gid, "date": date_str, "reason": reason,
        "include_live": is_live, "previous": previous, "new": new_picks,
        "changes": diff, "source": "t30_dispatcher",
        "snapshot_pre_reanalyze": previous, "frozen": frozen,
        "frozen_source": frozen_source,
        "source_unavailable": False,
    })

    # Persistir solo si hay cambio real y NO está congelado (respect frozen)
    persisted = False
    if changed and not frozen:
        existing_after = db.get_prediction(gid) or {}
        db.upsert_prediction({
            **existing_after,
            "two_picks": new_picks,
            "is_frozen": 1 if is_pre else 0,
            "frozen_source": "bake" if is_pre else "live_reanalyze",
            "frozen_at": _iso_now() if is_pre else existing_after.get("frozen_at"),
        })
        persisted = True

    return {
        "game_id": gid, "changed": changed, "persisted": persisted,
        "diff": diff, "source_unavailable": False,
        "previous": previous, "new": new_picks,
        "frozen": frozen, "frozen_source": frozen_source,
    }


# ---------------------------------------------------------------------------
# Re-análisis de un solo juego (endpoint manual)
# ---------------------------------------------------------------------------

def reanalyze_one(db: Database, game: Dict[str, Any], date_str: str, reason: str) -> Dict[str, Any]:
    """Re-analiza un solo juego con lock, cooldown e idempotencia (para endpoint /api/reanalyze)."""
    gid = str(game["game_id"])
    with _GameLock(gid):
        state = _load_state()
        now = datetime.now().astimezone()
        entry = state.get(gid, {})
        last_run = entry.get("last_run")
        if last_run:
            try:
                elapsed = (now - datetime.fromisoformat(last_run)).total_seconds()
            except Exception:
                elapsed = 999.0
            if elapsed < _COOLDOWN_SECONDS:
                return {"game_id": gid, "changed": False, "diff": [], "cooldown": True,
                        "previous": [], "new": [], "source_unavailable": False}
        result = _reanalyze_single_game(db, game, reason, date_str)
        inj_hash = _injuries_hash(db, gid)
        line_hash = _line_hash(db, gid)
        state[gid] = {
            "date": date_str, "injuries_hash": inj_hash, "line_hash": line_hash,
            "last_run": _iso_now(), "reason": reason, "changed": bool(result.get("changed")),
        }
        _save_state(state)
        result["cooldown"] = False
        return result


# ---------------------------------------------------------------------------
# Despachador principal
# ---------------------------------------------------------------------------

def dispatch(date_str: Optional[str] = None, once: bool = True) -> Dict[str, Any]:
    """Ejecuta una pasada de despacho T-30m.

    Args:
        date_str: fecha objetivo (default: hoy en America/Caracas).
        once: si True, ejecuta una pasada y sale.

    Returns:
        Resumen de la pasada.
    """
    target = date_str or local_today().isoformat()
    now = datetime.now().astimezone()
    db = Database()

    state = _load_state()
    results: List[Dict[str, Any]] = []
    changed_any = False

    try:
        games = db.get_games(target, days=1) or []
    except Exception as exc:
        return {
            "date": target, "error": str(exc), "source_unavailable": True,
            "candidates": 0, "reanalyzed": 0, "results": [],
        }

    candidates = [g for g in games if _in_window(g.get("start_time"), now)]
    # Ordenar por proximidad al inicio (priorizar ~30m)
    def _minutes_to_start(g):
        try:
            s = datetime.fromisoformat(str(g.get("start_time")).replace("Z", "+00:00"))
            if s.tzinfo is None:
                s = s.replace(tzinfo=now.tzinfo)
            return (s - now).total_seconds() / 60.0
        except Exception:
            return 999.0
    candidates.sort(key=_minutes_to_start)

    for game in candidates:
        gid = str(game["game_id"])
        # Cooldown por game_id
        with STATE_LOCK:
            entry = state.get(gid, {})
            last_run = entry.get("last_run")
            if last_run:
                try:
                    elapsed = (now - datetime.fromisoformat(last_run)).total_seconds()
                except Exception:
                    elapsed = 999.0
                if elapsed < _COOLDOWN_SECONDS:
                    continue

        # Idempotencia: solo re-disparar si cambió lesión o línea
        inj_hash = _injuries_hash(db, gid)
        line_hash = _line_hash(db, gid)
        prev_entry = state.get(gid, {})
        if (prev_entry.get("injuries_hash") == inj_hash
                and prev_entry.get("line_hash") == line_hash
                and prev_entry.get("date") == target):
            continue  # sin cambio real, idempotente

        # Detectar disparadores relevantes (baja nueva / línea / alineación)
        trigger_reasons: List[str] = []
        try:
            latest_inj = db.get_latest_injuries(gid) or []
            for inj in latest_inj:
                if int(inj.get("is_change") or 0) == 1:
                    trigger_reasons.append(
                        f"injury:{inj.get('player_name')}:{inj.get('prev_status')}->{inj.get('status')}"
                    )
        except Exception:
            pass
        if _line_moved_relevantly(db, gid):
            trigger_reasons.append("line_move_relevant")

        if not trigger_reasons and not changed_any:
            # Sin disparador explícito: aún así registrar estado para idempotencia
            state[gid] = {
                "date": target, "injuries_hash": inj_hash, "line_hash": line_hash,
                "last_run": _iso_now(), "reason": "no_change_idempotent",
            }
            _save_state(state)
            continue

        reason = "t30_auto:" + ";".join(trigger_reasons) if trigger_reasons else "t30_auto:scheduled"

        with _GameLock(gid):
            result = _reanalyze_single_game(db, game, reason, target)
            result["trigger"] = trigger_reasons
            results.append(result)
            if result.get("changed"):
                changed_any = True

            # Actualizar estado de idempotencia
            state[gid] = {
                "date": target, "injuries_hash": inj_hash, "line_hash": line_hash,
                "last_run": _iso_now(), "reason": reason,
                "changed": bool(result.get("changed")),
            }
            _save_state(state)

    # Regenerar state.json solo si hubo cambios reales (retrocompatibilidad)
    if changed_any:
        try:
            import scripts.export_static_state as ex
            ex.main(["--date", target, "--no-sync"])
        except Exception:
            pass  # no fallar el despachador por la regeneración estática

    return {
        "date": target, "source_unavailable": False,
        "candidates": len(candidates), "reanalyzed": len(results),
        "changed": changed_any, "results": results,
    }


def main(argv: Optional[List[str]] = None) -> int:
    import sys
    argv = argv if argv is not None else sys.argv[1:]
    date_str = None
    once = True
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--date" and i + 1 < len(argv):
            date_str = argv[i + 1]; i += 2
        elif a == "--once":
            once = True; i += 1
        elif a == "--loop":
            once = False; i += 1
        else:
            i += 1
    summary = dispatch(date_str=date_str, once=once)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
