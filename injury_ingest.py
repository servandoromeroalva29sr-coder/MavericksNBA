"""MAVERICKS · Ingesta tolerante a fallos de lesiones y alineaciones (Paso 2).

Fuentes gratuitas:
  - PDFs oficiales de lesiones de la NBA (publicados ~cada 15 min) vía pdfplumber
    por coordenadas (opcional; si no está instalado, se degrada a texto plano).
  - Datos de alineaciones/partidos desde cdn.nba.com (scoreboard/liveData).

Deduplicación por hash SHA-256 para no reescribir datos idénticos. Maneja casos
borde: partidos omitidos sin jugadores, `NOT YET SUBMITTED`, mapeo seguro de
nombres. No altera picks FROZEN ni la producción (solo escribe `injuries_log`
cuando hay cambios reales).
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

try:  # opcional
    import pdfplumber  # type: ignore
except Exception:  # pragma: no cover
    pdfplumber = None

try:
    from urllib.request import Request, urlopen
except Exception:  # pragma: no cover
    Request = None  # type: ignore
    urlopen = None  # type: ignore

NBA_CDN = "https://cdn.nba.com/static/json/liveData/scoreboard/todaysScoreboard_00.json"

# Mapeo seguro de nombres (alias -> nombre canónico). Se amplía según necesidad.
NAME_ALIASES: Dict[str, str] = {
    "kyrie irving": "Kyrie Irving",
    "lebron james": "LeBron James",
    "stephen curry": "Stephen Curry",
    "giannis antetokounmpo": "Giannis Antetokounmpo",
    "g. antetokounmpo": "Giannis Antetokounmpo",
    "k. Durant": "Kevin Durant",
    "kevin durant": "Kevin Durant",
    "j. embiid": "Joel Embiid",
    "joel embiid": "Joel Embiid",
    "luka doncic": "Luka Doncic",
    "l. doncic": "Luka Doncic",
}

TEAM_ALIASES: Dict[str, str] = {
    "wash": "WAS", "wsh": "WAS", "washington": "WAS",
    "no": "NOP", "nop": "NOP", "new orleans": "NOP",
    "utah": "UTA", "uta": "UTA",
    "phoenix": "PHX", "phx": "PHX", "pho": "PHX",
    "brooklyn": "BKN", "bkn": "BKN",
}


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", str(text or ""))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", text).strip().lower()


def normalize_player_name(name: Optional[str]) -> Optional[str]:
    key = _norm(name)
    if not key:
        return None
    return NAME_ALIASES.get(key, str(name).strip())


def normalize_team(abbr: Optional[str]) -> Optional[str]:
    key = _norm(abbr)
    return TEAM_ALIASES.get(key, str(abbr).strip().upper() if abbr else None)


def sha256_text(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _status_from_text(raw: str) -> str:
    s = _norm(raw)
    if "not yet submitted" in s or "not submitted" in s:
        return "NOT YET SUBMITTED"
    if "out" in s:
        return "Out"
    if "questionable" in s or "doubt" in s:
        return "Questionable"
    if "probable" in s:
        return "Probable"
    if "available" in s or "active" in s:
        return "Available"
    return str(raw or "").strip()


def parse_injury_pdf(path: str) -> List[Dict[str, Any]]:
    """Parsea un PDF de lesiones por coordenadas (pdfplumber). Tolerante a fallos.

    Devuelve registros {team_abbr, player_name, status, raw, y}. Si pdfplumber no
    está disponible o el PDF falla, devuelve [] (no lanza).
    """
    if pdfplumber is None:
        return []
    records: List[Dict[str, Any]] = []
    try:
        with pdfplumber.open(path) as pdf:
            for page in pdf.pages:
                words = page.extract_words() or []
                # Agrupa por fila (coordenada y superior).
                rows: Dict[float, List[Dict[str, Any]]] = {}
                for w in words:
                    key = round(float(w.get("top", 0.0)) / 3.0) * 3.0
                    rows.setdefault(key, []).append(w)
                for _, ws in sorted(rows.items()):
                    ws.sort(key=lambda x: float(x.get("x0", 0.0)))
                    line = " ".join(str(w.get("text", "")) for w in ws).strip()
                    if not line:
                        continue
                    status = _status_from_text(line)
                    if status in ("NOT YET SUBMITTED",):
                        continue
                    # Formato típico: "TEAM Player Name ... STATUS"
                    parts = line.split()
                    if len(parts) < 3:
                        continue
                    team = normalize_team(parts[0])
                    # Heurística: el estado suele ir al final.
                    name = " ".join(parts[1:-1]) if len(parts) > 3 else parts[1]
                    player = normalize_player_name(name)
                    if not player or not team:
                        continue
                    records.append({
                        "team_abbr": team, "player_name": player,
                        "status": status, "raw": line,
                        "y": float(ws[0].get("top", 0.0)),
                    })
    except Exception:
        return []
    return records


def fetch_lineups_cdn(timeout: float = 8.0) -> List[Dict[str, Any]]:
    """Scoreboard gratuito de cdn.nba.com (alineaciones/partidos). Tolerante."""
    if urlopen is None:
        return []
    try:
        req = Request(NBA_CDN, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
        with urlopen(req, timeout=timeout) as resp:
            import json
            payload = json.loads(resp.read().decode("utf-8"))
        games = ((payload or {}).get("scoreboard") or {}).get("games") or []
        out: List[Dict[str, Any]] = []
        for g in games:
            out.append({
                "game_id": str(g.get("gameId") or ""),
                "home_abbr": normalize_team(g.get("homeTeam", {}).get("teamTricode")),
                "away_abbr": normalize_team(g.get("awayTeam", {}).get("teamTricode")),
                "status": str(g.get("gameStatusText") or ""),
            })
        return out
    except Exception:
        return []


def ingest_injury_records(
    db: Any,
    records: List[Dict[str, Any]],
    game_id: Optional[str] = None,
    source: str = "nba-pdf",
) -> Dict[str, Any]:
    """Ingiere registros de lesiones con deduplicación por SHA-256. Solo escribe
    `injuries_log` cuando el hash del conjunto cambia (evita reescrituras)."""
    if not records:
        return {"saved": 0, "skipped": "sin_registros", "hash": None}
    fingerprint = sha256_text(
        "|".join(
            f"{_norm(r.get('team_abbr'))}:{_norm(r.get('player_name'))}:{_status_from_text(r.get('status',''))}"
            for r in sorted(records, key=lambda x: (_norm(x.get('team_abbr')), _norm(x.get('player_name'))))
        )
    )
    meta_key = f"injury_hash:{game_id or 'all'}:{source}"
    prev = db.get_meta(meta_key) if hasattr(db, "get_meta") else None
    if prev == fingerprint:
        return {"saved": 0, "skipped": "hash_igual", "hash": fingerprint}
    saved = db.save_injury_snapshot(
        [
            {
                "game_id": game_id,
                "team_abbr": normalize_team(r.get("team_abbr")),
                "player_name": normalize_player_name(r.get("player_name")),
                "status": _status_from_text(r.get("status", "")),
                "impact_pts": r.get("impact_pts"),
                "off_impact_pts": r.get("off_impact_pts"),
                "def_impact_pts": r.get("def_impact_pts"),
                "player_context": r.get("player_context"),
                "source": source,
            }
            for r in records
        ],
        game_id=game_id,
        source=source,
    )
    if hasattr(db, "set_meta"):
        db.set_meta(meta_key, fingerprint)
    return {"saved": len(saved), "skipped": None, "hash": fingerprint}


def ingest_from_pdf(
    db: Any,
    path: str,
    game_id: Optional[str] = None,
    source: str = "nba-pdf",
) -> Dict[str, Any]:
    """Lee un PDF de lesiones y lo ingiere con deduplicación. Tolerante a fallos:
    si el PDF no existe o pdfplumber no está, devuelve saved=0 sin lanzar."""
    records = parse_injury_pdf(path)
    # Descarta ausencias de última hora no confirmadas y filas sin jugador.
    records = [
        r for r in records
        if r.get("player_name") and r.get("team_abbr")
        and _status_from_text(r.get("status", "")) != "NOT YET SUBMITTED"
    ]
    return ingest_injury_records(db, records, game_id=game_id, source=source)


def classify_absence(status: Optional[str], ruleset: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Clasifica una ausencia para el motor de sombra (participación esperada)."""
    s = _norm(status)
    if "not yet submitted" in s:
        return {"kind": "pending", "participation": None}
    if "out" in s:
        return {"kind": "out", "participation": 0.0}
    if "question" in s or "doubt" in s:
        q = 0.48
        if ruleset:
            q = float((ruleset.get("injury_participation") or {}).get("questionable", 0.48))
        return {"kind": "questionable", "participation": q}
    if "probable" in s:
        return {"kind": "probable", "participation": 0.85}
    return {"kind": "available", "participation": 1.0}