# -*- coding: utf-8 -*-
"""Conectores $0 de futbol: ESPN (scoreboard + summary odds, sin clave) como
fuente primaria y The Odds API como respaldo opcional solo si hay clave
configurada, con cache/throttle persistido en SQLite (rag_meta) para no
malgastar llamadas ni creditos.
"""
from __future__ import annotations

import json
import os
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

ESPN_SLUG = {
    "PL": "eng.1", "PD": "esp.1", "SA": "ita.1", "BL1": "ger.1", "FL1": "fra.1",
    "CL": "uefa.champions", "EL": "uefa.europa", "ECL": "uefa.europa.conf",
}
ODDSAPI_SPORT = {
    "PL": "soccer_epl", "PD": "soccer_spain_la_liga", "SA": "soccer_italy_serie_a",
    "BL1": "soccer_germany_bundesliga", "FL1": "soccer_france_ligue_1",
    "CL": "soccer_uefa_champions_league", "EL": "soccer_uefa_europa_league",
    "ECL": "soccer_uefa_europa_conference_league",
}
SCOREBOARD_TTL_S = 45        # relectura de marcadores en vivo
ODDS_TTL_S = 1800            # cuotas ESPN por partido (30 min)
ODDSAPI_TTL_S = 4 * 3600     # proteccion de creditos gratuitos
ODDSAPI_MIN_REMAINING = 40   # no llamar si quedan pocos creditos
MAX_ODDS_PER_SYNC = 60

_HEADERS = {"User-Agent": "Mozilla/5.0 (MAVERICKS football connector)"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _meta_get(conn: sqlite3.Connection, key: str) -> Optional[str]:
    try:
        row = conn.execute("SELECT value FROM rag_meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None
    except Exception:
        return None


def _meta_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO rag_meta(key,value) VALUES (?,?)", (key, value))


def _fresh(conn: sqlite3.Connection, key: str, ttl_s: int) -> bool:
    raw = _meta_get(conn, key)
    if not raw:
        return False
    try:
        ts = datetime.fromisoformat(raw)
    except Exception:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return (_now() - ts).total_seconds() < ttl_s


def fetch_json(url: str, timeout: int = 25) -> Tuple[int, Any, Dict[str, str]]:
    req = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", "replace")
        return resp.status, json.loads(body), {k.lower(): v for k, v in resp.headers.items()}


def _score_value(v: Any) -> Optional[int]:
    if v is None or v == "":
        return None
    if isinstance(v, dict):
        v = v.get("value")
    try:
        return int(float(v))
    except Exception:
        return None


def parse_scoreboard(payload: Dict[str, Any], competition_code: str) -> List[Dict[str, Any]]:
    """Eventos ESPN -> dicts de partido listos para upsert."""
    out: List[Dict[str, Any]] = []
    for ev in payload.get("events") or []:
        comps = ((ev.get("competitions") or [{}])[0].get("competitors") or [])
        home = next((c for c in comps if c.get("homeAway") == "home"), None)
        away = next((c for c in comps if c.get("homeAway") == "away"), None)
        if not home or not away:
            continue
        status = (ev.get("status") or {}).get("type") or {}
        state = str(status.get("state") or "").lower()
        mapped_status = {"pre": "scheduled", "in": "in_progress", "post": "final"}.get(state, "scheduled")
        dt_raw = str(ev.get("date") or "")
        try:
            dt_utc = datetime.fromisoformat(dt_raw.replace("Z", "+00:00"))
        except Exception:
            continue
        local_dt = dt_utc.astimezone()
        h_team = home.get("team") or {}
        a_team = away.get("team") or {}
        period = (ev.get("status") or {}).get("period")
        out.append({
            "provider_match_id": str(ev.get("id")),
            "competition_code": competition_code,
            "match_dt_local": local_dt.strftime("%Y-%m-%d %H:%M"),
            "home_name": h_team.get("displayName") or h_team.get("name") or "Local",
            "away_name": a_team.get("displayName") or a_team.get("name") or "Visitante",
            "home_short": h_team.get("abbreviation") or "",
            "away_short": a_team.get("abbreviation") or "",
            "home_logo": h_team.get("logo") or "",
            "away_logo": a_team.get("logo") or "",
            "home_goals": _score_value(home.get("score")) if mapped_status != "scheduled" else None,
            "away_goals": _score_value(away.get("score")) if mapped_status != "scheduled" else None,
            "status": mapped_status,
            "period": str(period) if period is not None else "",
            "clock": str((ev.get("status") or {}).get("displayClock") or status.get("detail") or ""),
            "status_detail": str(status.get("detail") or ""),
        })
    return out


def _dec(node: Any) -> Optional[float]:
    if isinstance(node, dict):
        for k in ("decimal", "value"):
            if node.get(k) is not None:
                try:
                    return float(node[k])
                except Exception:
                    return None
    if isinstance(node, (int, float)):
        return float(node)
    return None


def _booksum_ok(decs: List[Optional[float]]) -> bool:
    """Higiene de mercado: todas las cuotas del grupo validas (>1.0) y suma
    implicita (booksum) entre 1.00 y 1.20. Fuera de rango = feed corrupto."""
    vals: List[float] = []
    for d in decs:
        if d is None:
            return False
        try:
            v = float(d)
        except Exception:
            return False
        if v <= 1.0:
            return False
        vals.append(v)
    if not vals:
        return False
    s = sum(1.0 / v for v in vals)
    return 1.00 <= s <= 1.20


def _extract_btts_ticks(item: Dict[str, Any], book: str) -> List[Dict[str, Any]]:
    """BTTS defensivo desde propBets si el proveedor lo expone con cuotas
    decimales explicitas (Yes/No). Sin formato claro -> sin ticks (nunca
    se inventa una cuota BTTS)."""
    out: List[Dict[str, Any]] = []
    for entry in item.get("propBets") or []:
        if not isinstance(entry, dict):
            continue
        tname = str(((entry.get("type") or {}).get("name")) or "").lower()
        if "both teams" not in tname and "btts" not in tname:
            continue
        decs: Dict[str, float] = {}
        pools = [entry] + [entry.get(k) for k in ("odds", "prices", "outcomes", "selections") if isinstance(entry.get(k), (dict, list))]
        flat: List[Any] = []

        def _walk(x):
            if isinstance(x, dict):
                flat.append(x)
                for v in x.values():
                    _walk(v)
            elif isinstance(x, list):
                for v in x:
                    _walk(v)

        for p in pools:
            _walk(p)
        for node in flat:
            nm = str(node.get("name") or node.get("displayName") or node.get("selection") or "").strip().lower()
            dec = _dec(node.get("decimal")) or _dec(node.get("odds")) or _dec(node.get("price")) or _dec(node.get("value"))
            if dec and nm in ("yes", "sí", "si"):
                decs["yes"] = dec
            elif dec and nm in ("no",):
                decs["no"] = dec
        if decs.get("yes") and decs.get("no") and _booksum_ok([decs["yes"], decs["no"]]):
            out.append({"market": "BTTS", "selection": "yes", "line": None,
                        "odds_decimal": decs["yes"], "odds_input": "", "bookmaker": book})
            out.append({"market": "BTTS", "selection": "no", "line": None,
                        "odds_decimal": decs["no"], "odds_input": "", "bookmaker": book})
        if out:
            break
    return out


def parse_summary_odds(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Cuotas ESPN summary -> ticks 1X2/AH/OU (+BTTS si el proveedor lo
    expone). Higiene estricta: cada grupo solo se emite completo y con
    booksum 1.00-1.20; sin cuota real valida el mercado queda fuera."""
    ticks: List[Dict[str, Any]] = []
    comp = ((payload.get("header") or {}).get("competitions") or [{}])[0]
    items = comp.get("odds") or []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        book = "espn"
        home_o = item.get("homeTeamOdds") or {}
        away_o = item.get("awayTeamOdds") or {}
        cur_h = (home_o.get("current") or {}) if isinstance(home_o, dict) else {}
        cur_a = (away_o.get("current") or {}) if isinstance(away_o, dict) else {}
        cur = item.get("current") or {}
        ml_home = _dec(cur_h.get("moneyLine"))
        ml_away = _dec(cur_a.get("moneyLine"))
        draw_node = cur.get("draw") if isinstance(cur, dict) else None
        ml_draw = _dec(draw_node)
        if ml_home is None and isinstance(home_o.get("odds"), dict):
            ml_home = _dec(home_o.get("odds"))
        if ml_away is None and isinstance(away_o.get("odds"), dict):
            ml_away = _dec(away_o.get("odds"))
        if _booksum_ok([ml_home, ml_draw, ml_away]):
            for sel, dec in (("home", ml_home), ("draw", ml_draw), ("away", ml_away)):
                ticks.append({"market": "1X2", "selection": sel, "line": None,
                              "odds_decimal": float(dec), "odds_input": "", "bookmaker": book})
        # Handicap asiatico desde pointSpread + spread decimal (grupo completo).
        ps_h = cur_h.get("pointSpread") or {}
        line_txt = str(ps_h.get("alternateDisplayValue") or ps_h.get("american") or "")
        try:
            line_home = float(line_txt)
        except Exception:
            line_home = None
        if line_home is not None:
            sp_home = _dec(cur_h.get("spread"))
            sp_away = _dec(cur_a.get("spread"))
            if _booksum_ok([sp_home, sp_away]):
                ticks.append({"market": "AH", "selection": "home", "line": line_home,
                              "odds_decimal": float(sp_home), "odds_input": "", "bookmaker": book})
                ticks.append({"market": "AH", "selection": "away", "line": -line_home,
                              "odds_decimal": float(sp_away), "odds_input": "", "bookmaker": book})
        # Over/Under (grupo completo + booksum).
        tot = cur.get("total") or {}
        try:
            total_line = float(str(tot.get("alternateDisplayValue") or tot.get("american")))
        except Exception:
            total_line = None
        if total_line is not None:
            dec_over = _dec(cur.get("over"))
            dec_under = _dec(cur.get("under"))
            if _booksum_ok([dec_over, dec_under]):
                for sel, dec in (("over", dec_over), ("under", dec_under)):
                    ticks.append({"market": "OU", "selection": sel, "line": total_line,
                                  "odds_decimal": float(dec), "odds_input": "", "bookmaker": book})
        # BTTS solo si el proveedor lo expone con cuotas reales validas.
        ticks.extend(_extract_btts_ticks(item, book))
        if ticks:
            break  # primer item util = libro principal
    return ticks


def _normalize_team_name(name: str) -> str:
    """Nombre canonico para emparejar equipos entre proveedores: sin acentos,
    minusculas, sin sufijos de club (FC/CF/SC/AFC, AC final ni digito inicial)
    y variantes cortas conocidas (Man City, Ath Madrid, M'gladbach, Paris SG,
    Dortmund, Alaves, Inter, Brighton, Milan, Muenchen -> Munich...)."""
    import unicodedata
    s = unicodedata.normalize("NFKD", str(name or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower().replace(".", " ").replace("&", " ").replace("'", "").replace("-", " ")
    toks = [t for t in s.split() if t and t not in ("fc", "cf", "sc", "afc")]
    while toks and toks[-1] == "ac":
        toks.pop()
    while toks and toks[0].isdigit():
        toks.pop(0)
    s = " ".join("atletico" if t == "athletico" else t for t in toks)
    s = s.replace("munchen", "munich")
    _full = {
        "inter": "internazionale", "brighton": "brighton hove albion", "milan": "ac milan",
        "man city": "manchester city", "man united": "manchester united",
        "tottenham": "tottenham hotspur", "leeds": "leeds united", "newcastle": "newcastle united",
        "betis": "real betis", "celta": "celta vigo", "celta de vigo": "celta vigo", "espanol": "espanyol",
        "sociedad": "real sociedad", "ath bilbao": "athletic club", "ath madrid": "atletico madrid",
        "dortmund": "borussia dortmund", "leverkusen": "bayer leverkusen",
        "hamburg": "hamburg sv", "hoffenheim": "tsg hoffenheim", "monaco": "as monaco",
        "koln": "cologne", "nottm forest": "nottingham forest",
        "la coruna": "deportivo", "deportivo la coruna": "deportivo",
        "paris sg": "paris saint germain", "rennes": "stade rennais",
        "coventry": "coventry city", "hull": "hull city", "ipswich": "ipswich town",
        "santander": "racing santander",
        "vallecano": "rayo vallecano", "ein frankfurt": "eintracht frankfurt",
        "mgladbach": "borussia monchengladbach", "auxerre": "aj auxerre",
        "paderborn": "paderborn 07", "elversberg": "sv elversberg", "stuttgart": "vfb stuttgart",
        "alaves": "deportivo alaves",
    }
    return _full.get(s, s)


def _find_team_id(conn: sqlite3.Connection, name: str) -> Optional[int]:
    """Resuelve un equipo existente por nombre exacto, alias o nombre
    normalizado/canonico (evita duplicados tipo Bayern Muenchen/Munich)."""
    row = conn.execute("SELECT id FROM teams WHERE name=?", (name,)).fetchone()
    if row:
        return int(row[0])
    row = conn.execute("SELECT team_id FROM team_aliases WHERE alias=?", (name,)).fetchone()
    if row:
        return int(row[0])
    target = _normalize_team_name(name)
    if not target:
        return None
    for tid, tname in conn.execute("SELECT id, name FROM teams ORDER BY id").fetchall():
        if _normalize_team_name(tname) == target:
            return int(tid)
    for tid, alias in conn.execute("SELECT team_id, alias FROM team_aliases ORDER BY team_id").fetchall():
        if _normalize_team_name(alias) == target:
            return int(tid)
    return None


def _team_id(conn: sqlite3.Connection, name: str, short: str, logo_url: str = "") -> int:
    tid = _find_team_id(conn, name)
    if tid is not None:
        if logo_url:
            try:
                conn.execute("UPDATE teams SET logo_url=? WHERE id=?", (logo_url, tid))
            except Exception:
                pass
        # Registrar la variante del proveedor como alias (sin duplicar equipo).
        conn.execute("INSERT OR IGNORE INTO team_aliases(team_id,alias,provider) VALUES (?,?,?)",
                     (tid, name, "espn"))
        if short:
            conn.execute("INSERT OR IGNORE INTO team_aliases(team_id,alias,provider) VALUES (?,?,?)",
                         (tid, short, "espn"))
        return tid
    cur = conn.execute("INSERT INTO teams(name,short_name,country,logo_url) VALUES (?,?,?,?)",
                       (name, short or "", "", logo_url or ""))
    tid = int(cur.lastrowid)
    if short:
        conn.execute("INSERT OR IGNORE INTO team_aliases(team_id,alias,provider) VALUES (?,?,?)",
                     (tid, short, "espn"))
    conn.execute("INSERT OR IGNORE INTO team_aliases(team_id,alias,provider) VALUES (?,?,?)",
                 (tid, name, "espn"))
    return tid


def _upsert_events(conn: sqlite3.Connection, events: List[Dict[str, Any]], code: str, slug: str,
                   pending_odds: Optional[List[Tuple[int, str, str]]] = None) -> int:
    """Upsert de eventos parseados (equipos con alias/logo + partido)."""
    n = 0
    for ev in events:
        home_id = _team_id(conn, ev["home_name"], ev["home_short"], ev.get("home_logo") or "")
        away_id = _team_id(conn, ev["away_name"], ev["away_short"], ev.get("away_logo") or "")
        row = conn.execute(
            "SELECT id FROM matches WHERE provider='espn' AND provider_match_id=?",
            (ev["provider_match_id"],)).fetchone()
        values = (code, ev["match_dt_local"], home_id, away_id,
                  ev["home_goals"], ev["away_goals"], ev["status"],
                  ev["period"], ev["clock"], ev["status_detail"])
        if row:
            conn.execute(
                "UPDATE matches SET competition_code=?, match_date=?, home_team_id=?, away_team_id=?,"
                " home_goals=?, away_goals=?, status=?, period=?, clock=?, status_detail=? WHERE id=?",
                values + (int(row[0]),))
            mid = int(row[0])
        else:
            cur = conn.execute(
                "INSERT INTO matches(competition_code,provider,provider_match_id,match_date,home_team_id,"
                "away_team_id,home_goals,away_goals,status,period,clock,status_detail)"
                " VALUES (?, 'espn', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (code, ev["provider_match_id"], ev["match_dt_local"], home_id, away_id,
                 ev["home_goals"], ev["away_goals"], ev["status"], ev["period"], ev["clock"], ev["status_detail"]))
            mid = int(cur.lastrowid)
        n += 1
        if pending_odds is not None and ev.get("status") == "scheduled":
            has_ticks = conn.execute("SELECT 1 FROM market_odds_ticks WHERE match_id=? LIMIT 1", (mid,)).fetchone()
            if not has_ticks:
                pending_odds.append((mid, slug, ev["provider_match_id"]))
    return n


_LIVE_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
LIVE_TTL_S = 10


def _overlay_from_payloads(payloads: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """provider_match_id -> marcador/estado en vivo o final desde scoreboards."""
    out: Dict[str, Dict[str, Any]] = {}
    for code, payload in (payloads or {}).items():
        try:
            events = parse_scoreboard(payload, code)
        except Exception:
            continue
        for ev in events:
            if ev.get("status") in ("in_progress", "final"):
                out[str(ev["provider_match_id"])] = {
                    "home_goals": ev["home_goals"], "away_goals": ev["away_goals"],
                    "status": ev["status"], "period": ev["period"],
                    "clock": ev["clock"], "status_detail": ev["status_detail"],
                }
    return out


def fetch_live_scores(date_iso: str) -> Dict[str, Dict[str, Any]]:
    """Marcadores en vivo/finales de ESPN para una fecha (cache 20 s).

    Solo lectura HTTP: no escribe BD, usable tambien con READ_ONLY=1.
    """
    key = str(date_iso or "")[:10]
    if not key:
        return {}
    hit = _LIVE_CACHE.get(key)
    now_ts = _now().timestamp()
    if hit and (now_ts - hit[0]) < LIVE_TTL_S:
        return hit[1]
    ymd = key.replace("-", "")
    payloads: Dict[str, Any] = {}

    def _one(code_slug):
        code, slug = code_slug
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard?dates={ymd}"
        try:
            _st, payload, _h = fetch_json(url)
            return code, payload
        except Exception:
            return code, None

    try:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=8) as ex:
            for code, payload in ex.map(_one, ESPN_SLUG.items()):
                if payload is not None:
                    payloads[code] = payload
    except Exception:
        for code, slug in ESPN_SLUG.items():
            c, payload = _one((code, slug))
            if payload is not None:
                payloads[c] = payload
    merged = _overlay_from_payloads(payloads)
    _LIVE_CACHE[key] = (now_ts, merged)
    return merged


FS_FEED_URL = "https://global.flashscore.ninja/2/x/feed/f_1_{offset}_3_en_1"
FS_GQL_URL = "https://global.ds.lsapp.eu/odds/pq_graphql"
# Hash de consulta Flashscore GraphQL (findOddsByEventId). Puede requerir
# actualizacion periodica si Flashscore cambia su endpoint publico.
FS_GQL_HASH = "oce"
FS_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "x-fsign": "SW9D1eZo", "Referer": "https://www.flashscore.com/",
    "Accept": "*/*", "Accept-Language": "en-GB,en;q=0.9", "Origin": "https://www.flashscore.com",
}
FS_BTTS_TTL_S = 1800
FS_MAX_PER_SYNC = 25


def _fs_fields(section: str) -> Dict[str, str]:
    fields: Dict[str, str] = {}
    for pair in section.split("¬"):
        if "÷" in pair:
            k, v = pair.split("÷", 1)
            fields[k] = v
    return fields


def parse_flashscore_feed(text: str) -> List[Dict[str, Any]]:
    """Eventos del feed f_1: AA id, AD kickoff epoch, AE local, AF visitante."""
    out: List[Dict[str, Any]] = []
    for section in (text or "").split("~"):
        f = _fs_fields(section)
        if "AA" in f and ("AE" in f or "AF" in f):
            try:
                ts = int(float(f.get("AD") or 0))
            except Exception:
                ts = 0
            out.append({"event_id": f["AA"], "home": f.get("AE", ""), "away": f.get("AF", ""),
                        "ts": ts, "status_code": f.get("AB", "")})
    return out


def parse_flashscore_odds(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Ticks BTTS (Yes/No) desde findOddsByEventId de Flashscore GraphQL.

    Solo grupos completos con booksum 1.00-1.20; sin formato reconocido -> [].
    """
    ticks: List[Dict[str, Any]] = []
    eo = ((payload or {}).get("data") or {}).get("findOddsByEventId") or {}
    if not isinstance(eo, dict):
        return ticks
    bk_map: Dict[str, str] = {}
    for bk_entry in (eo.get("settings") or {}).get("bookmakers") or []:
        inner = bk_entry.get("bookmaker") or {}
        if inner.get("id") is not None:
            bk_map[str(inner["id"])] = str(inner.get("name") or inner["id"])
    for item in eo.get("odds") or []:
        if not isinstance(item, dict):
            continue
        bt = str(item.get("bettingType") or "").upper()
        scope = str(item.get("bettingScope") or "")
        if "BOTH" not in bt or (scope and "FULL" not in scope.upper()):
            continue
        outs = item.get("odds") or []
        decs: Dict[str, float] = {}
        for o in outs:
            if not isinstance(o, dict):
                continue
            try:
                dec = float(o.get("value"))
            except Exception:
                continue
            nm = str(o.get("name") or o.get("label") or "").strip().lower()
            sel = "yes" if nm == "yes" else "no" if nm == "no" else None
            if sel:
                decs[sel] = dec
        if len(decs) < 2 and len(outs) >= 2:
            try:
                decs = {"yes": float(outs[0]["value"]), "no": float(outs[1]["value"])}
            except Exception:
                decs = {}
        if decs.get("yes") and decs.get("no") and _booksum_ok([decs["yes"], decs["no"]]):
            bname = bk_map.get(str(item.get("bookmakerId") or ""), "flashscore")
            for sel in ("yes", "no"):
                ticks.append({"market": "BTTS", "selection": sel, "line": None,
                              "odds_decimal": float(decs[sel]), "odds_input": "",
                              "bookmaker": f"flashscore:{bname}"})
            break
    return ticks


def _fs_get(url: str, timeout: int = 25) -> bytes:
    req = urllib.request.Request(url, headers=FS_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def sync_flashscore_btts(conn: sqlite3.Connection, date_iso: str, limit: int = FS_MAX_PER_SYNC) -> Dict[str, Any]:
    """Cuotas BTTS reales desde Flashscore (feed + GraphQL), sin navegador.

    Empareja eventos del feed con partidos programados de la BD por equipos
    normalizados y fecha; cualquier fallo por evento/liga se registra y el
    sync continua (nunca inventa cuotas).
    """
    from datetime import date as _date

    summary: Dict[str, Any] = {"date": date_iso, "feed_events": 0, "matched": 0, "inserted": 0, "errors": []}
    try:
        ref = _date.fromisoformat(str(date_iso)[:10])
    except Exception:
        return {**summary, "error": "fecha invalida"}
    try:
        from config import local_today as _ltoday
        offset = max(-1, min(2, (ref - _ltoday()).days))
    except Exception:
        offset = 0
    # Sesion con cookies: primero la home (algunas rutas exigen contexto).
    import http.cookiejar as _cj
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_cj.CookieJar()))
    try:
        req = urllib.request.Request("https://www.flashscore.com/", headers=FS_HEADERS)
        opener.open(req, timeout=20).read()
    except Exception:
        pass
    try:
        req = urllib.request.Request(FS_FEED_URL.format(offset=offset), headers=FS_HEADERS)
        with opener.open(req, timeout=30) as resp:
            feed_text = resp.read().decode("utf-8", "replace")
    except Exception as exc:
        return {**summary, "error": f"feed: {type(exc).__name__}: {exc}"}
    feed_events = parse_flashscore_feed(feed_text)
    summary["feed_events"] = len(feed_events)
    by_pair: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for ev in feed_events:
        by_pair[(_normalize_team_name(ev["home"]), _normalize_team_name(ev["away"]))] = ev
    rows = conn.execute(
        "SELECT m.id, ht.name AS hn, at.name AS an FROM matches m "
        "JOIN teams ht ON ht.id=m.home_team_id JOIN teams at ON at.id=m.away_team_id "
        "WHERE m.status='scheduled' AND substr(m.match_date,1,10)=?", (str(date_iso)[:10],)).fetchall()
    done = 0
    for r in rows:
        if done >= int(limit):
            break
        ev = by_pair.get((_normalize_team_name(r["hn"]), _normalize_team_name(r["an"])))
        if not ev:
            continue
        mid = int(r["id"])
        has_btts = conn.execute(
            "SELECT 1 FROM market_odds_ticks WHERE match_id=? AND market='BTTS' LIMIT 1", (mid,)).fetchone()
        if has_btts:
            continue
        mkey = f"fb_fs_btts_{mid}"
        if _fresh(conn, mkey, FS_BTTS_TTL_S):
            continue
        summary["matched"] += 1
        done += 1
        gurl = (f"{FS_GQL_URL}?_hash={FS_GQL_HASH}&eventId={ev['event_id']}&projectId=2&geoIpCode=GB")
        try:
            greq = urllib.request.Request(gurl, headers=FS_HEADERS)
            with opener.open(greq, timeout=25) as gresp:
                payload = json.loads(gresp.read().decode("utf-8", "replace"))
        except Exception as exc:
            summary["errors"].append(f"{ev['event_id']}: {type(exc).__name__}: {exc}")
            _meta_set(conn, mkey, _now().isoformat())
            continue
        _meta_set(conn, mkey, _now().isoformat())
        for t in parse_flashscore_odds(payload):
            conn.execute(
                "INSERT INTO market_odds_ticks(match_id,market,selection,line,bookmaker,odds_decimal,odds_input,ts)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (mid, t["market"], t["selection"], t["line"], t["bookmaker"],
                 float(t["odds_decimal"]), t["odds_input"], _now().isoformat()))
            summary["inserted"] += 1
    conn.commit()
    return summary


def sync_football_date(conn: sqlite3.Connection, date_iso: str, force: bool = False) -> Dict[str, Any]:
    """Sincroniza calendario/marcadores de `date_iso` (yyyy-mm-dd) en las 8
    competiciones + cuotas ESPN de los partidos de ese dia (con throttle).
    Solo escritura via conn (el caller decide readonly)."""
    summary: Dict[str, Any] = {"date": date_iso, "fetched": {}, "errors": [],
                               "matches_upserted": 0, "odds_inserted": 0, "oddsapi": "sin_clave"}
    ymd = str(date_iso).replace("-", "")
    pending_odds: List[Tuple[int, str, str]] = []  # (match_id, slug, provider_match_id)
    for code, slug in ESPN_SLUG.items():
        key = f"fb_score_{code}_{date_iso}"
        if not force and _fresh(conn, key, SCOREBOARD_TTL_S):
            summary["fetched"][code] = "cache"
            continue
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard?dates={ymd}"
        try:
            _st, payload, _h = fetch_json(url)
        except Exception as exc:
            summary["errors"].append(f"{code}: {type(exc).__name__}: {exc}")
            summary["fetched"][code] = "error"
            continue
        events = parse_scoreboard(payload, code)
        summary["fetched"][code] = len(events)
        summary["matches_upserted"] += _upsert_events(conn, events, code, slug, pending_odds)
        _meta_set(conn, key, _now().isoformat())
    conn.commit()

    # Cuotas ESPN por evento (solo si no hay ticks recientes), con tope.
    inserted = 0
    for mid, slug, pid in pending_odds[:MAX_ODDS_PER_SYNC]:
        okey = f"fb_odds_{mid}"
        if not force and _fresh(conn, okey, ODDS_TTL_S):
            continue
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/summary?event={pid}"
        try:
            _st, payload, _h = fetch_json(url)
        except Exception:
            continue
        for t in parse_summary_odds(payload):
            conn.execute(
                "INSERT INTO market_odds_ticks(match_id,market,selection,line,bookmaker,odds_decimal,odds_input,ts)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (mid, t["market"], t["selection"], t["line"], t["bookmaker"],
                 float(t["odds_decimal"]), t["odds_input"], _now().isoformat()))
            inserted += 1
        _meta_set(conn, okey, _now().isoformat())
    conn.commit()
    summary["odds_inserted"] = inserted

    # Cuotas BTTS desde Flashscore (gratis, sin clave API, sin gastar creditos de Odds API).
    try:
        _fs_summary = sync_flashscore_btts(conn, date_iso)
        summary["flashscore_btts"] = _fs_summary
    except Exception as _fsexc:
        summary["flashscore_btts"] = {"error": f"{type(_fsexc).__name__}: {_fsexc}"}

    summary["oddsapi"] = _oddsapi_fallback(conn, date_iso, pending_odds, summary)
    return summary


def _season_year_for(today=None) -> int:
    """Anio de inicio de la temporada europea vigente (2026 en dic-2026)."""
    if today is None:
        from config import local_today
        today = local_today()
    return int(today.year) if int(today.month) >= 7 else int(today.year) - 1


SEASON_TTL_S = 6 * 3600
UNDERSTAT_TTL_S = 24 * 3600
UNDERSTAT_LEAGUE = {"PL": "EPL", "PD": "La_Liga", "SA": "Serie_A", "BL1": "Bundesliga", "FL1": "Ligue_1"}
ELO_HOME_ADVANTAGE = 65.0
ELO_K = 20.0
ELO_START = 1500.0


def sync_season_history(conn: sqlite3.Connection, season_year: Optional[int] = None,
                        force: bool = False) -> Dict[str, Any]:
    """Toda la temporada ESPN por liga en una llamada (?dates=<anio>):
    fixtures + resultados. Sin cuotas (esas van por el sync diario)."""
    season_year = int(season_year or _season_year_for())
    summary: Dict[str, Any] = {"season": season_year, "fetched": {}, "errors": [], "matches_upserted": 0}
    for code, slug in ESPN_SLUG.items():
        key = f"fb_season_{code}_{season_year}"
        if not force and _fresh(conn, key, SEASON_TTL_S):
            summary["fetched"][code] = "cache"
            continue
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard?dates={season_year}&limit=1000"
        try:
            _st, payload, _h = fetch_json(url)
        except Exception as exc:
            summary["errors"].append(f"{code}: {type(exc).__name__}: {exc}")
            summary["fetched"][code] = "error"
            continue
        events = parse_scoreboard(payload, code)
        summary["fetched"][code] = len(events)
        summary["matches_upserted"] += _upsert_events(conn, events, code, slug, None)
        _meta_set(conn, key, _now().isoformat())
    conn.commit()
    return summary


def recompute_elo(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Elo dinamico desde resultados finales en BD (cronologico, con ventaja
    de localia +65 y multiplicador por margen de gol). Idempotente: recalcula
    elo_daily desde cero con el historial guardado."""
    import math as _math
    rows = conn.execute(
        "SELECT id, match_date, home_team_id, away_team_id, home_goals, away_goals FROM matches "
        "WHERE status='final' AND home_goals IS NOT NULL AND away_goals IS NOT NULL "
        "ORDER BY substr(match_date,1,10), match_date, id").fetchall()
    conn.execute("DELETE FROM elo_daily")
    ratings: Dict[int, float] = {}
    played = 0
    for r in rows:
        hid, aid = int(r["home_team_id"]), int(r["away_team_id"])
        rh = ratings.get(hid, ELO_START)
        ra = ratings.get(aid, ELO_START)
        exp_h = 1.0 / (1.0 + 10.0 ** (-((rh + ELO_HOME_ADVANTAGE) - ra) / 400.0))
        hg, ag = int(r["home_goals"]), int(r["away_goals"])
        actual = 1.0 if hg > ag else 0.5 if hg == ag else 0.0
        gd = abs(hg - ag)
        mov = 1.0 if gd <= 1 else min(2.5, 1.0 + _math.log(gd))
        delta = ELO_K * mov * (actual - exp_h)
        rh_new, ra_new = rh + delta, ra - delta
        ratings[hid], ratings[aid] = rh_new, ra_new
        day = str(r["match_date"])[:10]
        conn.execute("INSERT OR REPLACE INTO elo_daily(team_id,day,elo) VALUES (?,?,?)", (hid, day, round(rh_new, 1)))
        conn.execute("INSERT OR REPLACE INTO elo_daily(team_id,day,elo) VALUES (?,?,?)", (aid, day, round(ra_new, 1)))
        played += 1
    conn.commit()
    top = sorted(ratings.items(), key=lambda kv: kv[1], reverse=True)[:10]
    names = {}
    if top:
        ids = ",".join(str(i) for i, _ in top)
        for tid, nm in conn.execute(f"SELECT id,name FROM teams WHERE id IN ({ids})").fetchall():
            names[int(tid)] = nm
    return {"matches": played, "teams": len(ratings),
            "top10": [{"team": names.get(tid, str(tid)), "elo": round(v, 1)} for tid, v in top]}


def parse_understat_league(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Promedios por equipo desde el payload getLeagueData: xG por partido
    desde `dates` (incl. penaltis) y npxG desde `teams[].history` si viene."""
    agg: Dict[str, Dict[str, float]] = {}
    for e in payload.get("dates") or []:
        if not e.get("isResult"):
            continue
        xg = e.get("xG") or {}
        h_title = str(((e.get("h") or {}).get("title") or "")).strip()
        a_title = str(((e.get("a") or {}).get("title") or "")).strip()
        try:
            hx, ax = float(xg.get("h")), float(xg.get("a"))
        except Exception:
            continue
        for title, gf, ga in ((h_title, hx, ax), (a_title, ax, hx)):
            if not title:
                continue
            row = agg.setdefault(title, {"n": 0.0, "xgf": 0.0, "xga": 0.0})
            row["n"] += 1
            row["xgf"] += gf
            row["xga"] += ga
    npx: Dict[str, Tuple[float, float]] = {}
    teams = payload.get("teams") or {}
    values = teams.values() if isinstance(teams, dict) else teams
    for t in values:
        if not isinstance(t, dict):
            continue
        title = str(t.get("title") or "").strip()
        hf: List[float] = []
        ha: List[float] = []
        for h in t.get("history") or []:
            if not isinstance(h, dict):
                continue
            hv = h.get("h_npxg") if h.get("h_npxg") is not None else h.get("npxg_h")
            av = h.get("a_npxg") if h.get("a_npxg") is not None else h.get("npxg_a")
            try:
                if hv is not None:
                    hf.append(float(hv))
                if av is not None:
                    ha.append(float(av))
            except Exception:
                continue
        if title and hf and len(hf) == len(ha):
            npx[title] = (sum(hf) / len(hf), sum(ha) / len(ha))
    out: List[Dict[str, Any]] = []
    for title, row in agg.items():
        n = int(row["n"])
        if n <= 0:
            continue
        nf, na = npx.get(title, (None, None))
        out.append({"team_title": title, "sample_matches": n,
                    "xg_for_avg": round(row["xgf"] / n, 3), "xg_against_avg": round(row["xga"] / n, 3),
                    "npxg_for_avg": (round(nf, 3) if nf is not None else None),
                    "npxg_against_avg": (round(na, 3) if na is not None else None)})
    return out


def _fetch_understat_league(league_name: str, season_year: int) -> Dict[str, Any]:
    """GET AJAX de Understat con sesion/cookies y cabeceras XHR. Si el sitio
    responde su pagina anti-bot (HTML), lanza RuntimeError claro."""
    import http.cookiejar as _cj
    cj = _cj.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
               "Accept-Language": "en-US,en;q=0.9"}
    try:
        req = urllib.request.Request(f"https://understat.com/league/{league_name}/{season_year}", headers=headers)
        opener.open(req, timeout=40).read()
    except Exception:
        pass
    h2 = dict(headers)
    h2.update({"Accept": "application/json, text/javascript, */*; q=0.01",
               "X-Requested-With": "XMLHttpRequest",
               "Referer": f"https://understat.com/league/{league_name}/{season_year}"})
    req = urllib.request.Request(f"https://understat.com/getLeagueData/{league_name}/{season_year}", headers=h2)
    with opener.open(req, timeout=40) as resp:
        body = resp.read().decode("utf-8", "replace")
    if body.lstrip().startswith("<"):
        raise RuntimeError("understat_bloqueado_html_sin_json")
    data = json.loads(body)
    if not isinstance(data, dict) or "teams" not in data:
        raise RuntimeError("understat_respuesta_inesperada")
    return data


def parse_understat_matches(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Eventos jugados con xG por equipo desde `dates` (para match_metrics)."""
    out: List[Dict[str, Any]] = []
    for e in payload.get("dates") or []:
        if not e.get("isResult"):
            continue
        h_title = str(((e.get("h") or {}).get("title") or "")).strip()
        a_title = str(((e.get("a") or {}).get("title") or "")).strip()
        try:
            hx = float((e.get("xG") or {}).get("h"))
            ax = float((e.get("xG") or {}).get("a"))
        except Exception:
            continue
        if h_title and a_title:
            out.append({"date": str(e.get("datetime") or "")[:10], "home_title": h_title,
                        "away_title": a_title, "xg_h": hx, "xg_a": ax})
    return out


def sync_understat_big5(conn: sqlite3.Connection, season_year: Optional[int] = None,
                        force: bool = False) -> Dict[str, Any]:
    """xG/npxG por equipo (Big-5) con source='understat', cache 24h en
    rag_meta. Si Understat bloquea (anti-bot), queda registrado el error y
    no se inventan datos."""
    season_year = int(season_year or _season_year_for())
    summary: Dict[str, Any] = {"season": season_year, "leagues": {}, "teams_upserted": 0, "errors": []}
    for code, league_name in UNDERSTAT_LEAGUE.items():
        key = f"fb_understat_{code}_{season_year}"
        if not force and _fresh(conn, key, UNDERSTAT_TTL_S):
            summary["leagues"][code] = "cache"
            continue
        try:
            payload = _fetch_understat_league(league_name, season_year)
            teams = parse_understat_league(payload)
        except Exception as exc:
            summary["leagues"][code] = f"error: {type(exc).__name__}: {exc}"
            summary["errors"].append(f"{code}: {type(exc).__name__}: {exc}")
            continue
        for t in teams:
            tid = _team_id(conn, t["team_title"], "")
            conn.execute(
                "INSERT OR REPLACE INTO team_season_metrics"
                "(team_id,provider,season,sample_matches,xg_for_avg,xg_against_avg,npxg_for_avg,npxg_against_avg,updated_at)"
                " VALUES (?, 'understat', ?, ?, ?, ?, ?, ?, ?)",
                (tid, str(season_year), int(t["sample_matches"]), t["xg_for_avg"], t["xg_against_avg"],
                 t["npxg_for_avg"], t["npxg_against_avg"], _now().isoformat()))
            summary["teams_upserted"] += 1
        # Filas por partido (xG) para splits casa/fuera y forma reciente.
        for mm in parse_understat_matches(payload):
            try:
                _hid = _team_id(conn, mm["home_title"], "")
                _aid = _team_id(conn, mm["away_title"], "")
                _mrow = conn.execute(
                    "SELECT m.id FROM matches m WHERE m.competition_code=? AND m.home_team_id=? AND m.away_team_id=? "
                    "AND abs(julianday(substr(m.match_date,1,10)) - julianday(?)) <= 1.5 LIMIT 1",
                    (code, _hid, _aid, mm["date"])).fetchone()
                if not _mrow:
                    continue
                conn.execute(
                    "INSERT OR IGNORE INTO match_metrics(match_id,team_id,provider,xg,npxg,shots_on_target,shots)"
                    " VALUES (?,?,'understat',?,NULL,NULL,NULL)", (int(_mrow[0]), _hid, mm["xg_h"]))
                conn.execute(
                    "INSERT OR IGNORE INTO match_metrics(match_id,team_id,provider,xg,npxg,shots_on_target,shots)"
                    " VALUES (?,?,'understat',?,NULL,NULL,NULL)", (int(_mrow[0]), _aid, mm["xg_a"]))
            except Exception:
                continue
        _meta_set(conn, key, _now().isoformat())
        summary["leagues"][code] = len(teams)
    conn.commit()
    return summary


def _compute_rhos(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Rho MLE walk-forward por competicion -> rag_meta fb_rho_<CODE>."""
    from football_engine import estimate_rho_walk_forward

    out: Dict[str, Any] = {}
    for code in ESPN_SLUG:
        rows = conn.execute(
            "SELECT substr(m.match_date,1,10) AS date, ht.name AS home, at.name AS away, "
            "m.home_goals AS hg, m.away_goals AS ag FROM matches m "
            "JOIN teams ht ON ht.id=m.home_team_id JOIN teams at ON at.id=m.away_team_id "
            "WHERE m.competition_code=? AND m.status='final' AND m.home_goals IS NOT NULL "
            "ORDER BY m.match_date, m.id", (code,)).fetchall()
        matches = [{"date": r["date"], "home": r["home"], "away": r["away"], "hg": r["hg"], "ag": r["ag"]} for r in rows]
        est = estimate_rho_walk_forward(matches)
        _meta_set(conn, f"fb_rho_{code}", json.dumps(est))
        out[code] = est
    conn.commit()
    return out


def _pearson(xs: List[float], ys: List[float]) -> float:
    n = len(xs)
    if n < 3:
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = (sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys)) ** 0.5
    return round(num / den, 3) if den > 0 else 0.0


def _compute_correlations(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Correlaciones empiricas entre indicadores de mercado por liga
    (solo con >=200 finales) -> rag_meta fb_corr_<CODE>."""
    out: Dict[str, Any] = {}
    keys = ["1X2:home", "1X2:draw", "1X2:away", "BTTS:yes", "BTTS:no", "OU:over", "OU:under"]
    for code in ESPN_SLUG:
        rows = conn.execute(
            "SELECT home_goals, away_goals FROM matches WHERE competition_code=? "
            "AND status='final' AND home_goals IS NOT NULL AND away_goals IS NOT NULL",
            (code,)).fetchall()
        if len(rows) < 200:
            out[code] = {"n": len(rows), "status": "muestra_insuficiente"}
            continue
        ind: Dict[str, List[float]] = {k: [] for k in keys}
        for r in rows:
            hg, ag = int(r[0]), int(r[1])
            ind["1X2:home"].append(1.0 if hg > ag else 0.0)
            ind["1X2:draw"].append(1.0 if hg == ag else 0.0)
            ind["1X2:away"].append(1.0 if ag > hg else 0.0)
            ind["BTTS:yes"].append(1.0 if hg >= 1 and ag >= 1 else 0.0)
            ind["BTTS:no"].append(0.0 if hg >= 1 and ag >= 1 else 1.0)
            ind["OU:over"].append(1.0 if hg + ag > 2.5 else 0.0)
            ind["OU:under"].append(0.0 if hg + ag > 2.5 else 1.0)
        corr: Dict[str, float] = {}
        for i, a in enumerate(keys):
            for b in keys[i + 1:]:
                corr[f"{a}|{b}"] = _pearson(ind[a], ind[b])
        _meta_set(conn, f"fb_corr_{code}", json.dumps(corr))
        out[code] = {"n": len(rows), "status": "ok", "pairs": len(corr)}
    conn.commit()
    return out


def parse_boxscore_sot(payload: Dict[str, Any]) -> Tuple[Tuple[Optional[float], Optional[float]], Tuple[Optional[float], Optional[float]]]:
    """((sot_home, shots_home), (sot_away, shots_away)) desde boxscore ESPN."""
    comp = ((payload.get("header") or {}).get("competitions") or [{}])[0]
    id2ha: Dict[str, str] = {}
    for c in comp.get("competitors") or []:
        tid = str(((c.get("team") or {}).get("id")) or "")
        if tid and c.get("homeAway"):
            id2ha[tid] = str(c["homeAway"])
    out: Dict[str, Tuple[Optional[float], Optional[float]]] = {}
    for t in (payload.get("boxscore") or {}).get("teams") or []:
        ha = t.get("homeAway") or id2ha.get(str(((t.get("team") or {}).get("id")) or ""))
        if ha not in ("home", "away"):
            continue
        stats = {s.get("name"): s.get("displayValue") for s in (t.get("statistics") or []) if isinstance(s, dict)}

        def _f(v):
            try:
                return float(v)
            except Exception:
                return None

        out[ha] = (_f(stats.get("shotsOnTarget")), _f(stats.get("shots")))
    return out.get("home", (None, None)), out.get("away", (None, None))


def sync_shot_metrics(conn: sqlite3.Connection, per_league_limit: int = 40) -> Dict[str, Any]:
    """Tiros a puerta reales (boxscore ESPN) para finales sin metricas espn.
    Solo lectura de las API publicas; sin datos -> sin filas (nada inventado)."""
    summary: Dict[str, Any] = {"leagues": {}, "inserted": 0, "errors": []}
    for code, slug in ESPN_SLUG.items():
        rows = conn.execute(
            "SELECT m.id, m.provider_match_id, m.home_team_id, m.away_team_id FROM matches m "
            "WHERE m.competition_code=? AND m.provider='espn' AND m.status='final' "
            "AND NOT EXISTS (SELECT 1 FROM match_metrics mm WHERE mm.match_id=m.id AND mm.provider='espn') "
            "ORDER BY m.match_date DESC LIMIT ?", (code, int(per_league_limit))).fetchall()
        n_ins = 0
        for r in rows:
            url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/summary?event={r['provider_match_id']}"
            try:
                _st, payload, _h = fetch_json(url)
            except Exception as exc:
                summary["errors"].append(f"{code} {r['provider_match_id']}: {type(exc).__name__}: {exc}")
                continue
            (sot_h, shots_h), (sot_a, shots_a) = parse_boxscore_sot(payload)
            if sot_h is None and sot_a is None:
                continue
            conn.execute(
                "INSERT OR REPLACE INTO match_metrics(match_id,team_id,provider,xg,npxg,shots_on_target,shots)"
                " VALUES (?,?,'espn',NULL,NULL,?,?)", (int(r["id"]), int(r["home_team_id"]), sot_h, shots_h))
            conn.execute(
                "INSERT OR REPLACE INTO match_metrics(match_id,team_id,provider,xg,npxg,shots_on_target,shots)"
                " VALUES (?,?,'espn',NULL,NULL,?,?)", (int(r["id"]), int(r["away_team_id"]), sot_a, shots_a))
            n_ins += 1
        _meta_set(conn, f"fb_shots_{code}", _now().isoformat())
        summary["leagues"][code] = n_ins
        summary["inserted"] += n_ins
        conn.commit()
    return summary


def _fit_league_models(conn: sqlite3.Connection) -> Dict[str, Any]:
    """alpha (fusion SoT), w (pooling) y calibrador L2 por liga, walk-forward."""
    from football_engine import (
        calibrate_pooling_weight,
        devig_shin,
        dixon_coles_matrix,
        estimate_alpha_walk_forward,
        fit_l2_calibrator,
        market_probabilities,
        walk_forward_lambdas,
    )

    out: Dict[str, Any] = {}
    for code in ESPN_SLUG:
        rows = conn.execute(
            "SELECT m.id AS mid, substr(m.match_date,1,10) AS date, ht.name AS home, at.name AS away, "
            "m.home_goals AS hg, m.away_goals AS ag, "
            "(SELECT mm.shots_on_target FROM match_metrics mm WHERE mm.match_id=m.id AND mm.team_id=m.home_team_id AND mm.provider='espn') AS sot_h, "
            "(SELECT mm.shots_on_target FROM match_metrics mm WHERE mm.match_id=m.id AND mm.team_id=m.away_team_id AND mm.provider='espn') AS sot_a "
            "FROM matches m JOIN teams ht ON ht.id=m.home_team_id JOIN teams at ON at.id=m.away_team_id "
            "WHERE m.competition_code=? AND m.status='final' AND m.home_goals IS NOT NULL ORDER BY m.match_date, m.id",
            (code,)).fetchall()
        if len(rows) < 60:
            out[code] = {"reason": "muestra insuficiente", "n": len(rows)}
            continue
        matches = [{"date": r["date"], "home": r["home"], "away": r["away"], "hg": r["hg"], "ag": r["ag"],
                    "sot_h": r["sot_h"], "sot_a": r["sot_a"]} for r in rows]
        match_id_by_key = {(m["date"], m["home"], m["away"]): int(r["mid"]) for m, r in zip(matches, rows)}
        prepped = walk_forward_lambdas(matches)
        alpha_est = estimate_alpha_walk_forward(prepped)
        _meta_set(conn, f"fb_alpha_{code}", json.dumps(alpha_est))
        last = prepped[-1] if prepped else {}
        kappa_meta = {"kappa_home": last.get("kappa_h", 0.30), "kappa_away": last.get("kappa_a", 0.30),
                      "n_sot_matches": sum(1 for m in matches if m.get("sot_h") is not None)}
        _meta_set(conn, f"fb_kappa_{code}", json.dumps(kappa_meta))
        # Rho vigente de la liga para probabilidades de referencia.
        rho_val = 0.0
        try:
            _rr = conn.execute("SELECT value FROM rag_meta WHERE key=?", (f"fb_rho_{code}",)).fetchone()
            if _rr:
                _rm = json.loads(_rr[0])
                if _rm.get("activated"):
                    rho_val = float(_rm.get("rho") or 0.0)
        except Exception:
            pass
        # Ultima cuota 1X2 por partido (tick mas reciente) para fair Shin.
        ticks: Dict[int, Dict[str, float]] = {}
        for tr in conn.execute(
                "SELECT match_id, selection, odds_decimal FROM market_odds_ticks WHERE market='1X2' "
                "ORDER BY ts DESC, id DESC").fetchall():
            slot = ticks.setdefault(int(tr[0]), {})
            if tr[1] not in slot and tr[2]:
                slot[str(tr[1])] = float(tr[2])
        pool_rows: List[Dict[str, Any]] = []
        l2_rows: List[Dict[str, Any]] = []
        for p in prepped:
            mat = dixon_coles_matrix(p["lam_h"], p["lam_a"], rho=rho_val, max_goals=8)
            pm = market_probabilities(mat)["1X2"]
            outcome = "home" if p["hg"] > p["ag"] else "draw" if p["hg"] == p["ag"] else "away"
            l2_rows.append({
                "p_home": pm["home"], "p_draw": pm["draw"], "p_away": pm["away"], "outcome": outcome,
                "elo_diff": ((p.get("elo_h") or 1500.0) - (p.get("elo_a") or 1500.0)) / 400.0,
                "rest_diff": max(-1.0, min(1.0, (((p.get("rest_a") if p.get("rest_a") is not None else 7)
                                                    - (p.get("rest_h") if p.get("rest_h") is not None else 7))) / 7.0)),
                "sot_diff": ((p.get("sot_rate_h") or 0.0) - (p.get("sot_rate_a") or 0.0))
                if (p.get("sot_rate_h") is not None and p.get("sot_rate_a") is not None) else 0.0,
            })
            mid = match_id_by_key.get((p["date"], p["home"], p["away"]))
            od = ticks.get(mid) if mid else None
            if od and all(od.get(k) for k in ("home", "draw", "away")):
                fair = devig_shin([od["home"], od["draw"], od["away"]])
                if fair:
                    pool_rows.append({
                        "p_model": {"home": pm["home"], "draw": pm["draw"], "away": pm["away"]},
                        "p_fair": {"home": fair[0], "draw": fair[1], "away": fair[2]},
                        "outcome": outcome,
                    })
        pool_est = calibrate_pooling_weight(pool_rows)
        _meta_set(conn, f"fb_pool_w_{code}", json.dumps(pool_est))
        split = int(len(l2_rows) * 0.7)
        l2_est = fit_l2_calibrator(l2_rows[:split], l2_rows[split:]) if split >= 60 and len(l2_rows) - split >= 20 else \
            {"activated": False, "coef": None, "intercept": None, "reason": "muestra insuficiente",
             "n_train": split, "n_test": len(l2_rows) - split}
        _meta_set(conn, f"fb_l2_{code}", json.dumps(l2_est))
        out[code] = {"alpha": alpha_est.get("alpha"), "alpha_activated": alpha_est.get("activated"),
                     "pool_w": pool_est.get("w"), "pool_activated": pool_est.get("activated"),
                     "l2_activated": l2_est.get("activated"), "kappa": kappa_meta}
    conn.commit()
    return out


def _compute_fatigue_gate(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Valida el ajuste por carga en walk-forward (Brier) -> meta fb_fatigue_gate."""
    from football_engine import validate_fatigue_walk_forward, walk_forward_lambdas

    rows = conn.execute(
        "SELECT substr(m.match_date,1,10) AS date, ht.name AS home, at.name AS away, "
        "m.home_goals AS hg, m.away_goals AS ag, m.competition_code AS comp "
        "FROM matches m JOIN teams ht ON ht.id=m.home_team_id JOIN teams at ON at.id=m.away_team_id "
        "WHERE m.status='final' AND m.home_goals IS NOT NULL ORDER BY m.match_date, m.id").fetchall()
    matches = [{"date": r["date"], "home": r["home"], "away": r["away"], "hg": r["hg"], "ag": r["ag"],
                "competition": r["comp"]} for r in rows]
    if len(matches) < 60:
        est = {"activated": False, "reason": "muestra insuficiente", "n": len(matches)}
    else:
        prepped = walk_forward_lambdas(matches)
        est = validate_fatigue_walk_forward(matches, prepped)
    _meta_set(conn, "fb_fatigue_gate", json.dumps(est))
    conn.commit()
    return est


def _compute_script_gate(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Valida el ajuste por guion en walk-forward (pool global) -> meta."""
    from football_engine import validate_script_walk_forward, walk_forward_lambdas

    rows = conn.execute(
        "SELECT substr(m.match_date,1,10) AS date, ht.name AS home, at.name AS away, "
        "m.home_goals AS hg, m.away_goals AS ag, m.competition_code AS comp, "
        "(SELECT mm.shots_on_target FROM match_metrics mm WHERE mm.match_id=m.id AND mm.team_id=m.home_team_id AND mm.provider='espn') AS sot_h, "
        "(SELECT mm.shots_on_target FROM match_metrics mm WHERE mm.match_id=m.id AND mm.team_id=m.away_team_id AND mm.provider='espn') AS sot_a "
        "FROM matches m JOIN teams ht ON ht.id=m.home_team_id JOIN teams at ON at.id=m.away_team_id "
        "WHERE m.status='final' AND m.home_goals IS NOT NULL ORDER BY m.match_date, m.id").fetchall()
    matches = [{"date": r["date"], "home": r["home"], "away": r["away"], "hg": r["hg"], "ag": r["ag"],
                "sot_h": r["sot_h"], "sot_a": r["sot_a"], "competition": r["comp"]} for r in rows]
    if len(matches) < 60:
        est: Dict[str, Any] = {"activated": {}, "reason": "muestra insuficiente", "n": len(matches)}
    else:
        prepped = walk_forward_lambdas(matches)
        est = validate_script_walk_forward(matches, prepped)
    _meta_set(conn, "fb_script_global", json.dumps(est))
    conn.commit()
    return est


FDATA_DIV = {"PL": "E0", "PD": "SP1", "SA": "I1", "BL1": "D1", "FL1": "F1"}
FDATA_TTL_S = 3 * 24 * 3600
FDATA_API_BASE = "https://api.football-data.org/v4"


def _footballdata_api_key() -> Optional[str]:
    """Clave opcional de api.football-data.org (gratis con registro, con rate limits).
    Lee .env/excedente luego settings.json. Sin clave -> None (solo CSV gratuito)."""
    _load_dotenv_file()
    env_key = (os.environ.get("FOOTBALL_DATA_API_KEY") or "").strip()
    if env_key:
        return env_key
    try:
        from config import SETTINGS
        key = (getattr(SETTINGS, "football_data_api_key", None) or "").strip()
        return key or None
    except Exception:
        return None


def _fetch_text(url: str, timeout: int = 40) -> str:
    req = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8-sig", "replace")


def parse_footballdata_csv(text: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """CSV de football-data.co.uk -> (agregados por equipo, partidos con xG).

    Solo filas con HxG/AxG numericos; sin xG en el CSV no se inventa nada.
    """
    import csv as _csv
    import io as _io

    teams: Dict[str, Dict[str, float]] = {}
    matches: List[Dict[str, Any]] = []
    reader = _csv.DictReader(_io.StringIO(text.lstrip("\ufeff")))
    for row in reader:
        try:
            hx = float(row.get("HxG") or "")
            ax = float(row.get("AxG") or "")
        except Exception:
            continue
        h = str(row.get("HomeTeam") or "").strip()
        a = str(row.get("AwayTeam") or "").strip()
        if not h or not a:
            continue
        raw_date = str(row.get("Date") or "").strip()
        iso = raw_date[:10]
        try:
            _p = raw_date.split("/")
            if len(_p) == 3:
                _yr = int(_p[2])
                _yr = _yr if _yr >= 100 else 2000 + _yr
                iso = f"{_yr:04d}-{int(_p[1]):02d}-{int(_p[0]):02d}"
        except Exception:
            pass
        matches.append({"date": iso, "home_title": h, "away_title": a, "xg_h": hx, "xg_a": ax})
        for title, gf, ga in ((h, hx, ax), (a, ax, hx)):
            agg = teams.setdefault(title, {"n": 0.0, "gf": 0.0, "ga": 0.0})
            agg["n"] += 1
            agg["gf"] += gf
            agg["ga"] += ga
    team_rows = [{"team_title": t, "sample_matches": int(v["n"]),
                  "xg_for_avg": round(v["gf"] / v["n"], 3), "xg_against_avg": round(v["ga"] / v["n"], 3),
                  "npxg_for_avg": None, "npxg_against_avg": None}
                 for t, v in teams.items() if v["n"] > 0]
    return team_rows, matches


def sync_footballdata(conn: sqlite3.Connection, season_year: Optional[int] = None,
                      force: bool = False) -> Dict[str, Any]:
    """xG real Big-5 desde football-data.co.uk (gratis, sin clave), cache 3d.
    Fuente etiquetada 'footballdata' (nunca mezclada con understat/espn)."""
    season_year = int(season_year or _season_year_for())
    season_code = f"{season_year % 100:02d}{(season_year + 1) % 100:02d}"
    summary: Dict[str, Any] = {"season": season_year, "leagues": {}, "teams_upserted": 0,
                               "matches_inserted": 0, "errors": []}
    for code, div in FDATA_DIV.items():
        key = f"fb_fdata_{code}_{season_year}"
        if not force and _fresh(conn, key, FDATA_TTL_S):
            summary["leagues"][code] = "cache"
            continue
        url = f"https://www.football-data.co.uk/mmz4281/{season_code}/{div}.csv"
        try:
            text = _fetch_text(url)
            team_rows, match_rows = parse_footballdata_csv(text)
        except Exception as exc:
            summary["leagues"][code] = f"error: {type(exc).__name__}: {exc}"
            summary["errors"].append(f"{code}: {type(exc).__name__}: {exc}")
            continue
        for t in team_rows:
            tid = _team_id(conn, t["team_title"], "")
            conn.execute(
                "INSERT OR REPLACE INTO team_season_metrics"
                "(team_id,provider,season,sample_matches,xg_for_avg,xg_against_avg,npxg_for_avg,npxg_against_avg,updated_at)"
                " VALUES (?, 'footballdata', ?, ?, ?, ?, NULL, NULL, ?)",
                (tid, str(season_year), int(t["sample_matches"]), t["xg_for_avg"], t["xg_against_avg"], _now().isoformat()))
            summary["teams_upserted"] += 1
        for mm in match_rows:
            try:
                hid = _team_id(conn, mm["home_title"], "")
                aid = _team_id(conn, mm["away_title"], "")
                mrow = conn.execute(
                    "SELECT m.id FROM matches m WHERE m.competition_code=? AND m.home_team_id=? AND m.away_team_id=? "
                    "AND abs(julianday(substr(m.match_date,1,10)) - julianday(?)) <= 1.5 LIMIT 1",
                    (code, hid, aid, mm["date"])).fetchone()
                if not mrow:
                    continue
                conn.execute(
                    "INSERT OR IGNORE INTO match_metrics(match_id,team_id,provider,xg,npxg,shots_on_target,shots)"
                    " VALUES (?,?,'footballdata',?,NULL,NULL,NULL)", (int(mrow[0]), hid, mm["xg_h"]))
                conn.execute(
                    "INSERT OR IGNORE INTO match_metrics(match_id,team_id,provider,xg,npxg,shots_on_target,shots)"
                    " VALUES (?,?,'footballdata',?,NULL,NULL,NULL)", (int(mrow[0]), aid, mm["xg_a"]))
                summary["matches_inserted"] += 1
            except Exception:
                continue
        _meta_set(conn, key, _now().isoformat())
        summary["leagues"][code] = len(team_rows)
    conn.commit()
    return summary


def sync_footballdata_api(conn: sqlite3.Connection, force: bool = False) -> Dict[str, Any]:
    """api.football-data.org v4: competiciones y partidos (opcional, requiere FOOTBALL_DATA_API_KEY).
    
    Solo se llama si hay clave configurada. Respeta rate limits de la API gratuita
    (10 peticiones/minuto, 10000/dia). Nunca rompe si no hay clave.
    """
    key = _footballdata_api_key()
    if not key:
        return {"enabled": False, "reason": "sin_clave", "competitions": {}, "matches": 0, "errors": []}

    summary: Dict[str, Any] = {"enabled": True, "competitions": {}, "matches": 0, "errors": []}
    headers = {"X-Auth-Token": key, "User-Agent": "MAVERICKS football connector"}

    # Competiciones disponibles (solo las 8 que seguimos).
    comp_key = "fb_fdata_api_competitions"
    if not force and _fresh(conn, comp_key, FDATA_TTL_S):
        comps_cached = True
    else:
        try:
            req = urllib.request.Request(f"{FDATA_API_BASE}/competitions", headers=headers)
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = json.loads(resp.read().decode("utf-8", "replace"))
            _meta_set(conn, comp_key, _now().isoformat())
            comps_cached = False
        except Exception as exc:
            summary["errors"].append(f"competitions: {type(exc).__name__}: {exc}")
            return summary

    # Mapear codigo MAVERICKS -> id de football-data.org
    fd_code_map = {"PL": "PL", "PD": "PD", "SA": "SA", "BL1": "BL1", "FL1": "FL1",
                   "CL": "CL", "EL": "EL", "ECL": "ECL"}

    if not comps_cached:
        for comp in payload.get("competitions", []):
            code = comp.get("code")
            if code in fd_code_map:
                summary["competitions"][code] = {
                    "id": comp.get("id"), "name": comp.get("name"), "area": comp.get("area", {}).get("name")
                }

    # Partidos de hoy y mañana para cada competicion mapeada.
    from datetime import timedelta as _td
    from config import local_today as _ltoday
    today = _ltoday()
    for delta in (0, 1):
        target = (today + _td(days=delta)).strftime("%Y-%m-%d")
        for code, comp_info in summary["competitions"].items():
            comp_id = comp_info.get("id")
            if not comp_id:
                continue
            mkey = f"fb_fdata_api_matches_{code}_{target}"
            if not force and _fresh(conn, mkey, FDATA_TTL_S):
                continue
            try:
                req = urllib.request.Request(
                    f"{FDATA_API_BASE}/competitions/{comp_id}/matches?dateFrom={target}&dateTo={target}",
                    headers=headers)
                with urllib.request.urlopen(req, timeout=30) as resp:
                    mpayload = json.loads(resp.read().decode("utf-8", "replace"))
                _meta_set(conn, mkey, _now().isoformat())
            except Exception as exc:
                summary["errors"].append(f"matches {code} {target}: {type(exc).__name__}: {exc}")
                continue

            for ev in mpayload.get("matches", []):
                home = (ev.get("homeTeam") or {}).get("name", "")
                away = (ev.get("awayTeam") or {}).get("name", "")
                utc_date = ev.get("utcDate", "")
                if not home or not away or not utc_date:
                    continue
                try:
                    iso = utc_date[:10]
                except Exception:
                    continue
                # Upsert partido si no existe.
                hid = _team_id(conn, home, "")
                aid = _team_id(conn, away, "")
                existing = conn.execute(
                    "SELECT id FROM matches WHERE competition_code=? AND home_team_id=? AND away_team_id=? "
                    "AND substr(match_date,1,10)=?", (code, hid, aid, iso)).fetchone()
                if not existing:
                    try:
                        conn.execute(
                            "INSERT INTO matches(competition_code,provider,provider_match_id,match_date,"
                            "home_team_id,away_team_id,status) VALUES (?,?,?,?,?,?,'scheduled')",
                            (code, "footballdata", str(ev.get("id")), iso, hid, aid))
                        summary["matches"] += 1
                    except Exception:
                        continue

    conn.commit()
    return summary


def _parse_oddsapi_btts(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Ticks BTTS/DNB/DC desde el endpoint por-evento de The Odds API.

    Solo emite grupos completos con booksum sano (1.00-1.20); sin formato
    reconocido no devuelve nada (nunca interpola)."""
    ticks: List[Dict[str, Any]] = []
    if not isinstance(payload, dict):
        return ticks
    home = str(payload.get("home_team") or "")
    away = str(payload.get("away_team") or "")
    for book in payload.get("bookmakers") or []:
        bname = str(book.get("title") or book.get("key") or "oddsapi")
        got: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for mk in book.get("markets") or []:
            mkkey = str(mk.get("key") or "")
            if mkkey not in ("btts", "draw_no_bet", "double_chance"):
                continue
            decs: Dict[str, float] = {}
            meta: Dict[str, Any] = {}
            for oc in mk.get("outcomes") or []:
                try:
                    dec = float(oc.get("price"))
                except Exception:
                    continue
                if dec <= 1.0:
                    continue
                nm = str(oc.get("name") or "")
                low = nm.lower()
                if mkkey == "btts":
                    sel = "yes" if low == "yes" else "no" if low == "no" else None
                    market = "BTTS"
                elif mkkey == "draw_no_bet":
                    sel = "home" if nm == home else "away" if nm == away else None
                    market = "DNB"
                else:
                    market = "DC"
                    if home and home.lower() in low and "draw" in low:
                        sel = "1X"
                    elif away and away.lower() in low and "draw" in low:
                        sel = "X2"
                    elif home and away and home.lower() in low and away.lower() in low:
                        sel = "12"
                    else:
                        sel = None
                if sel:
                    decs[sel] = dec
                    meta[sel] = {"market": market, "selection": sel, "line": None,
                                 "odds_decimal": dec, "odds_input": "", "bookmaker": bname}
            need = {"btts": ("yes", "no"), "draw_no_bet": ("home", "away"),
                    "double_chance": ("1X", "12", "X2")}[mkkey]
            if all(s in decs for s in need) and _booksum_ok([decs[s] for s in need]):
                for s in need:
                    got[(meta[s]["market"], s)] = meta[s]
        if got:
            ticks.extend(got.values())
            break
    return ticks


def sync_metrics(conn: sqlite3.Connection, season_year: Optional[int] = None, force: bool = False) -> Dict[str, Any]:
    """Historial de temporada (8) + Understat Big-5 + recalc Elo + rho/corr."""
    season_year = int(season_year or _season_year_for())
    return {
        "season_history": sync_season_history(conn, season_year, force=force),
        "understat": sync_understat_big5(conn, season_year, force=force),
        "footballdata": sync_footballdata(conn, season_year, force=force),
        "shots": sync_shot_metrics(conn),
        "elo": recompute_elo(conn),
        "fatigue_gate": _compute_fatigue_gate(conn),
        "rho": _compute_rhos(conn),
        "correlations": _compute_correlations(conn),
        "script_gate": _compute_script_gate(conn),
        "league_models": _fit_league_models(conn),
    }


def _load_dotenv_file() -> None:
    """Carga .env de la raíz del proyecto en os.environ si python-dotenv
    no está disponible o no se ejecutó ya en config.py. Nunca sobrescribe
    variables ya definidas en el entorno (el entorno manda sobre .env)."""
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.exists(env_path):
        return
    try:
        from dotenv import load_dotenv  # type: ignore
        load_dotenv(env_path, override=False)
        return
    except Exception:
        pass
    # Fallback manual: parser simple de KEY=VALUE (comentarios y vacíos ignorados).
    try:
        with open(env_path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" not in line:
                    continue
                k, _, v = line.partition("=")
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
    except Exception:
        pass


def _oddsapi_key() -> Optional[str]:
    """Clave Odds API segura: carga .env explícitamente, luego env
    (THE_ODDS_API_KEY/ODDS_API_KEY), luego SETTINGS.odds_key (settings.json).
    Sin clave en ninguna fuente -> None (el fallback no gasta creditos)."""
    _load_dotenv_file()
    env_key = (os.environ.get("THE_ODDS_API_KEY") or os.environ.get("ODDS_API_KEY") or "").strip()
    if env_key:
        return env_key
    try:
        from config import SETTINGS
        key = (SETTINGS.odds_key or "").strip()
        return key or None
    except Exception:
        return None


def _normalize_team(name: str) -> str:
    return " ".join(str(name or "").lower().replace(".", "").split())


def _oddsapi_fallback(conn: sqlite3.Connection, date_iso: str,
                      pending_odds: List[Tuple[int, str, str]], summary: Dict[str, Any]) -> str:
    """Respaldo con The Odds API solo si hay clave, throttle 4h por deporte
    y creditos restantes suficientes. Sin clave: no gasta nada.

    Solo consulta ligas de las 8 competiciones que tengan partidos programados
    para date_iso, evitando llamadas innecesarias en ligas vacias.
    """
    key = _oddsapi_key()
    if not key:
        return "sin_clave"
    inserted_total = 0
    ev_matches: List[Tuple[str, str, str, int]] = []
    for code, sport in ODDSAPI_SPORT.items():
        # Solo llamar a la API si hay partidos de esta competicion hoy/mañana.
        rows_check = conn.execute(
            "SELECT COUNT(*) FROM matches m "
            "WHERE m.competition_code=? AND substr(m.match_date,1,10)=?", (code, date_iso)).fetchone()
        if not rows_check or int(rows_check[0]) == 0:
            continue
        fkey = f"fb_oddsapi_{sport}"
        if _fresh(conn, fkey, ODDSAPI_TTL_S):
            continue
        remaining = _meta_get(conn, "fb_oddsapi_remaining")
        if remaining is not None:
            try:
                if int(float(remaining)) < ODDSAPI_MIN_REMAINING:
                    return "creditos_bajos"
            except Exception:
                pass
        params = {
            "apiKey": key, "regions": "eu", "markets": "h2h,spreads,totals",
            "oddsFormat": "decimal", "dateFormat": "iso",
        }
        url = f"https://api.the-odds-api.com/v4/sports/{sport}/odds/?{urlencode(params)}"
        try:
            _st, payload, headers = fetch_json(url)
        except Exception as exc:
            summary["errors"].append(f"oddsapi {sport}: {type(exc).__name__}: {exc}")
            continue
        if headers.get("x-requests-remaining"):
            _meta_set(conn, "fb_oddsapi_remaining", str(headers["x-requests-remaining"]))
        _meta_set(conn, fkey, _now().isoformat())
        # Mapa (home,away) normalizados -> match_id de esa competicion/fecha.
        rows = conn.execute(
            "SELECT m.id, ht.name AS hn, at.name AS an FROM matches m "
            "JOIN teams ht ON ht.id=m.home_team_id JOIN teams at ON at.id=m.away_team_id "
            "WHERE m.competition_code=? AND substr(m.match_date,1,10)=?", (code, date_iso)).fetchall()
        by_pair = {(_normalize_team_name(r["hn"]), _normalize_team_name(r["an"])): int(r["id"]) for r in rows}
        if isinstance(payload, dict) or not isinstance(payload, list):
            continue
        for event in payload:
            pair = (_normalize_team_name(event.get("home_team")), _normalize_team_name(event.get("away_team")))
            mid = by_pair.get(pair)
            if not mid:
                continue
            if event.get("id"):
                ev_matches.append((code, sport, str(event["id"]), int(mid)))
            for book in event.get("bookmakers") or []:
                bname = str(book.get("title") or book.get("key") or "oddsapi")
                n0 = inserted_total
                for mk in book.get("markets") or []:
                    mkey = str(mk.get("key") or "")
                    for oc in mk.get("outcomes") or []:
                        dec = oc.get("price")
                        if dec is None:
                            continue
                        try:
                            dec = float(dec)
                        except Exception:
                            continue
                        if mkey == "h2h":
                            nm = _normalize_team_name(oc.get("name"))
                            sel = "home" if nm == pair[0] else "away" if nm == pair[1] else "draw"
                            conn.execute(
                                "INSERT INTO market_odds_ticks(match_id,market,selection,line,bookmaker,odds_decimal,odds_input,ts)"
                                " VALUES (?,?,?,?,?,?,?,?)",
                                (mid, "1X2", sel, None, bname, dec, "", _now().isoformat()))
                            inserted_total += 1
                        elif mkey == "totals":
                            sel = "over" if str(oc.get("name")).lower().startswith("over") else "under"
                            conn.execute(
                                "INSERT INTO market_odds_ticks(match_id,market,selection,line,bookmaker,odds_decimal,odds_input,ts)"
                                " VALUES (?,?,?,?,?,?,?,?)",
                                (mid, "OU", sel, oc.get("point"), bname, dec, "", _now().isoformat()))
                            inserted_total += 1
                        elif mkey == "spreads":
                            nm = _normalize_team_name(oc.get("name"))
                            sel = "home" if nm == pair[0] else "away"
                            conn.execute(
                                "INSERT INTO market_odds_ticks(match_id,market,selection,line,bookmaker,odds_decimal,odds_input,ts)"
                                " VALUES (?,?,?,?,?,?,?,?)",
                                (mid, "AH", sel, oc.get("point"), bname, dec, "", _now().isoformat()))
                            inserted_total += 1
                if inserted_total > n0:
                    break  # un libro por partido es suficiente
    # Mercados adicionales por evento (BTTS/DNB/DC): 3 creditos/evento (eu),
    # tope 10 eventos por sync, throttle 4h por deporte y guarda de creditos.
    # El throttle se evalúa una vez por deporte y se sella al terminar ese
    # deporte (no tras el primer evento, que bloqueaba el resto de la liga).
    # Si BTTS ya tiene par real completo (p.ej. Flashscore), no se gasta.
    btts_inserted = 0
    _btts_attempted = 0
    _by_sport: Dict[str, List[Tuple[str, str, str, int]]] = {}
    for _ev in ev_matches:
        _by_sport.setdefault(_ev[1], []).append(_ev)
    _stop_btts = False
    for sport, _sport_events in _by_sport.items():
        if _stop_btts:
            break
        bkey = f"fb_oddsapi_btts_{sport}"
        if _fresh(conn, bkey, ODDSAPI_TTL_S):
            continue
        _sport_called = False
        for code, _sport, eid, mid in _sport_events:
            if _btts_attempted >= 10:
                _stop_btts = True
                break
            _has_btts = {
                str(r[0]) for r in conn.execute(
                    "SELECT DISTINCT selection FROM market_odds_ticks WHERE match_id=? AND market='BTTS'",
                    (mid,)).fetchall()
            }
            if {"yes", "no"} <= _has_btts:
                continue
            remaining = _meta_get(conn, "fb_oddsapi_remaining")
            if remaining is not None:
                try:
                    if int(float(remaining)) < ODDSAPI_MIN_REMAINING:
                        _stop_btts = True
                        break
                except Exception:
                    pass
            params2 = {"apiKey": key, "regions": "eu", "markets": "btts,double_chance,draw_no_bet",
                       "oddsFormat": "decimal"}
            url2 = f"https://api.the-odds-api.com/v4/sports/{sport}/events/{eid}/odds?{urlencode(params2)}"
            try:
                _st2, payload2, headers2 = fetch_json(url2)
            except Exception as exc:
                summary["errors"].append(f"oddsapi-btts {sport} {eid}: {type(exc).__name__}: {exc}")
                continue
            _btts_attempted += 1
            _sport_called = True
            if headers2.get("x-requests-remaining"):
                _meta_set(conn, "fb_oddsapi_remaining", str(headers2["x-requests-remaining"]))
            for t in _parse_oddsapi_btts(payload2):
                conn.execute(
                    "INSERT INTO market_odds_ticks(match_id,market,selection,line,bookmaker,odds_decimal,odds_input,ts)"
                    " VALUES (?,?,?,?,?,?,?,?)",
                    (mid, t["market"], t["selection"], t["line"], t["bookmaker"],
                     float(t["odds_decimal"]), t["odds_input"], _now().isoformat()))
                btts_inserted += 1
        if _sport_called:
            _meta_set(conn, bkey, _now().isoformat())
    conn.commit()
    base_msg = f"ok_insertadas={inserted_total}" if inserted_total else "sin_datos"
    return f"{base_msg} extra_pairs={btts_inserted}" if ev_matches else base_msg
