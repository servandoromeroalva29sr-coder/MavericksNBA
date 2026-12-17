# -*- coding: utf-8 -*-
"""Public, no-key NBA schedule, score, injury and market-line connectors."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from config import TEAMS, normalize_abbr, now_iso, SETTINGS, nba_season_str, local_today
from tzutil import get_tz, local_date_of, local_naive_iso, local_today as tz_local_today, parse_instant_utc

LOG = logging.getLogger("volcker.data")
ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
ESPN_CORE = "https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba"
ESPN_CORE_ALT = "https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba"
STATS_NBA = "https://stats.nba.com/stats"
NBA_SCOREBOARD = "https://cdn.nba.com/static/json/liveData/scoreboard/todaysScoreboard_00.json"
ODDS_API = "https://api.the-odds-api.com/v4/sports/basketball_nba/odds"
NHL_ESPN = "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl"
_NHL_PACE_LOCK = threading.Lock()
_nhl_last_request = 0.0
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
DEFAULT_HTTP_HEADERS = {
    "User-Agent": BROWSER_USER_AGENT,
    "Accept": "application/json",
}


def _as_dict(payload: Any) -> Dict[str, Any]:
    """Normaliza una respuesta JSON a dict; None/listas/errores -> {}."""
    return payload if isinstance(payload, dict) else {}

# ============================================================================
# Circuit Breaker y reintentos con backoff exponencial
# ============================================================================
class CircuitBreaker:
    """Circuit breaker ligero para fuentes de datos externas."""
    
    def __init__(self, failure_threshold: int = 3, cooldown_sec: int = 120):
        self.failure_threshold = failure_threshold
        self.cooldown_sec = cooldown_sec
        self.failures: Dict[str, int] = {}
        self.open_until: Dict[str, float] = {}
        self._lock = threading.Lock()
    
    def allow(self, source: str) -> bool:
        with self._lock:
            if source in self.open_until:
                if time.monotonic() >= self.open_until[source]:
                    self.failures[source] = 0
                    del self.open_until[source]
                    return True
                return False
            return True
    
    def record_success(self, source: str) -> None:
        with self._lock:
            self.failures[source] = 0
            if source in self.open_until:
                del self.open_until[source]
    
    def record_failure(self, source: str) -> None:
        with self._lock:
            n = self.failures.get(source, 0) + 1
            self.failures[source] = n
            if n >= self.failure_threshold:
                self.open_until[source] = time.monotonic() + self.cooldown_sec
                LOG.warning("Circuit breaker abierto para %s (%d fallos, cooldown %ds)", 
                           source, n, self.cooldown_sec)


_circuit_breaker = CircuitBreaker()


def fetch_json_backoff(url: str, headers: Optional[Dict[str, str]] = None, 
                       timeout: float = 8.0, max_attempts: int = 3,
                       source: str = "unknown") -> Optional[Dict[str, Any]]:
    """
    Fetch JSON con reintentos exponenciales y circuit breaker.
    
    Args:
        url: URL a consultar
        headers: Headers HTTP opcionales
        timeout: Timeout por intento en segundos
        max_attempts: Máximo número de intentos
        source: Identificador de la fuente para circuit breaker
    
    Returns:
        Dict con respuesta JSON o None si falla
    """
    if not _circuit_breaker.allow(source):
        LOG.debug("Circuit breaker bloquea %s", source)
        return None
    
    default_headers = dict(DEFAULT_HTTP_HEADERS)
    if headers:
        default_headers.update(headers)
    
    for attempt in range(max_attempts):
        try:
            request = Request(url, headers=default_headers)
            with urlopen(request, timeout=timeout) as response:
                if response.status != 200:
                    raise RuntimeError(f"HTTP {response.status} al consultar {url}")
                data = json.loads(response.read().decode("utf-8"))
                _circuit_breaker.record_success(source)
                return data
        except Exception as exc:
            # 401/403 (ESPN bloquea por ráfaga): reintentar solo suma peticiones
            # y abre el circuit breaker; fallar controlado devolviendo None.
            if isinstance(exc, HTTPError) and exc.code in (401, 403):
                _circuit_breaker.record_failure(source)
                LOG.warning("Acceso denegado HTTP %s para %s; sin reintentos: %s", exc.code, source, exc)
                return None
            if attempt < max_attempts - 1:
                backoff = 0.4 * (2 ** attempt)  # 0.4s, 0.8s, 1.6s...
                LOG.debug("Reintento %d/%d para %s tras %.1fs: %s", 
                         attempt + 1, max_attempts, source, backoff, exc)
                time.sleep(backoff)
            else:
                _circuit_breaker.record_failure(source)
                LOG.warning("Falló %s tras %d intentos: %s", source, max_attempts, exc)
    
    return None


def _fetch_json(url: str, timeout: float = 6.0) -> Any:
    request = Request(
        url,
        headers=dict(DEFAULT_HTTP_HEADERS),
    )
    with urlopen(request, timeout=timeout) as response:
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status} al consultar {url}")
        return json.loads(response.read().decode("utf-8"))


def _as_int(value: Any) -> Optional[int]:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _iso_local_datetime(value: Optional[str]) -> Optional[str]:
    """ISO local completo 'YYYY-MM-DDTHH:MM:SS' desde un timestamp fuente.

    Fase 7: antes solo se guardaba HH:MM (perdia la fecha y rompia
    ventanas temporales que comparan datetime(start_time)). Ahora se
    conserva fecha+hora local naive, consistente con game_date local
    de los parsers. Registros viejos solo-hora siguen siendo legibles
    por los consumidores (capture_closing combina game_date+hora).
    """
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(get_tz()).replace(tzinfo=None)
    return parsed.strftime("%Y-%m-%dT%H:%M:%S")


def _iso_local_time(value: Optional[str]) -> Optional[str]:
    """Compatibilidad: solo HH:MM desde _iso_local_datetime."""
    iso = _iso_local_datetime(value)
    return iso[11:16] if iso else None


def _state(status: Dict[str, Any]) -> str:
    state = str(status.get("state") or "").lower()
    name = str(status.get("name") or "").lower()
    if state == "post" or "final" in name:
        return "Final"
    if state == "in" or "progress" in name or "halftime" in name:
        return "In Progress"
    return "Scheduled"


def _team_abbr(team: Dict[str, Any]) -> str:
    abbr = team.get("abbreviation") or team.get("shortDisplayName") or ""
    result = normalize_abbr(str(abbr))
    aliases = {"WSH": "WAS", "PHO": "PHX", "GS": "GSW", "NO": "NOP"}
    return aliases.get(result, result)


def _parse_espn_odds(event: Dict[str, Any], home_abbr: str, away_abbr: str) -> List[Dict[str, Any]]:
    competition = (event.get("competitions") or [{}])[0]
    offers = competition.get("odds") or event.get("odds") or []
    if isinstance(offers, dict):
        offers = [offers]
    odds_value = competition.get("odds")
    if not offers and isinstance(odds_value, dict) and odds_value.get("$ref"):
        try:
            offers = [_fetch_json(odds_value["$ref"])]
        except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError) as exc:
            LOG.debug("No se pudo consultar la cuota ESPN del evento: %s", exc)
    if not isinstance(offers, list):
        return []
    parsed: List[Dict[str, Any]] = []
    for offer in offers:
        if not isinstance(offer, dict):
            continue
        provider = offer.get("provider") or {}
        book = provider.get("name") or offer.get("providerName") or "ESPN"
        spread = offer.get("spread")
        total = offer.get("overUnder")
        point_spread = offer.get("pointSpread") or {}
        ml_block = offer.get("moneyline") or {}
        total_block = offer.get("total") or {}

        home_odds = offer.get("homeTeamOdds") or {}
        away_odds = offer.get("awayTeamOdds") or {}
        home_ml = (
            ((ml_block.get("home") or {}).get("close") or {}).get("odds")
            or home_odds.get("moneyLine")
        )
        away_ml = (
            ((ml_block.get("away") or {}).get("close") or {}).get("odds")
            or away_odds.get("moneyLine")
        )
        home_spread_block = (point_spread.get("home") or {}).get("close") or {}
        away_spread_block = (point_spread.get("away") or {}).get("close") or {}
        home_spread = _number(home_spread_block.get("line"))
        away_spread = _number(away_spread_block.get("line"))
        if home_spread is None:
            home_spread = _number(spread)
        if away_spread is None:
            away_spread = -home_spread if home_spread is not None else None

        over_block = (total_block.get("over") or {}).get("close") or {}
        under_block = (total_block.get("under") or {}).get("close") or {}
        if total is None:
            total = _number(over_block.get("line"))
        if total is None:
            total = _number(under_block.get("line"))
        over_odds = over_block.get("odds") or offer.get("overOdds")
        under_odds = under_block.get("odds") or offer.get("underOdds")
        for key, selection, line, odds in (
            ("ml", "home", None, home_ml),
            ("ml", "away", None, away_ml),
            ("spread", "home", home_spread,
             home_spread_block.get("odds") or home_odds.get("spreadOdds")),
            ("spread", "away", away_spread,
             away_spread_block.get("odds") or away_odds.get("spreadOdds")),
            ("total", "over", float(total) if total is not None else None, over_odds),
            ("total", "under", float(total) if total is not None else None, under_odds),
        ):
            if line is None and odds is None:
                continue
            decimal = _american_to_decimal(odds)
            parsed.append({
                "market": key, "selection": selection, "line": line,
                "odds": decimal, "odds_input": str(odds or ""),
                "source": "espn", "bookmaker": str(book),
            })
    return parsed


def _number(value: Any) -> Optional[float]:
    try:
        if value is None or value == "":
            return None
        return float(str(value).replace("+", ""))
    except (TypeError, ValueError):
        return None


def _american_to_decimal(value: Any) -> Optional[float]:
    number = _number(value)
    if number is None or number == 0:
        return None
    if abs(number) < 100:
        return number if number > 1 else None
    return 1 + (number / 100 if number > 0 else 100 / abs(number))


def _parse_espn_event(event: Dict[str, Any], scheduled_date: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    competition = (event.get("competitions") or [{}])[0]
    competitors = competition.get("competitors") or []
    by_home = {str(c.get("homeAway")): c for c in competitors}
    home = by_home.get("home", {})
    away = by_home.get("away", {})
    home_team = home.get("team") or {}
    away_team = away.get("team") or {}
    home_abbr = _team_abbr(home_team)
    away_abbr = _team_abbr(away_team)
    status_obj = ((event.get("status") or {}).get("type") or {})
    status = _state(status_obj)
    period = _as_int((event.get("status") or {}).get("period"))
    clock = (event.get("status") or {}).get("displayClock")
    event_id = str(event.get("id") or "")
    plays: List[Dict[str, Any]] = []
    summary = str(status_obj.get("shortDetail") or status_obj.get("detail") or status)
    instant_utc = parse_instant_utc(event.get("date"))
    local_date = local_date_of(instant_utc)
    game = {
        "game_id": event_id,
        "source_game_id": event_id,
        "game_date": local_date.isoformat() if local_date else scheduled_date,
        "start_time": local_naive_iso(instant_utc) or _iso_local_datetime(event.get("date")),
        "start_time_utc": instant_utc.strftime("%Y-%m-%dT%H:%M:%SZ") if instant_utc else None,
        "season": str((event.get("season") or {}).get("year") or ""),
        "home_abbr": home_abbr,
        "away_abbr": away_abbr,
        "home_team_id": home_team.get("id"),
        "away_team_id": away_team.get("id"),
        "status": status,
        "status_detail": str(status_obj.get("shortDetail") or summary),
        "home_score": _as_int(home.get("score")),
        "away_score": _as_int(away.get("score")),
        "period": period,
        "clock": str(clock) if clock is not None else None,
        "venue": (competition.get("venue") or {}).get("fullName"),
        "live_summary": summary,
        "live_plays": plays,
        "source": "espn",
    }
    return game, _parse_espn_odds(event, home_abbr, away_abbr)


def _parse_oddsapi_event(event: Dict[str, Any], scheduled_date: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Parse event from The Odds API format."""
    home_team = event.get("home_team") or ""
    away_team = event.get("away_team") or ""
    home_abbr = _normalize_oddsapi_team(home_team)
    away_abbr = _normalize_oddsapi_team(away_team)
    commence_time = event.get("commence_time")
    event_id = f"oddsapi_{event.get('id')}"
    
    # Build game dict
    game = {
        "game_id": event_id,
        "source_game_id": str(event.get("id") or ""),
        "game_date": scheduled_date,
        "start_time": _iso_local_datetime(commence_time),
        "season": nba_season_str(date.fromisoformat(scheduled_date)),
        "home_abbr": home_abbr,
        "away_abbr": away_abbr,
        "home_team_id": None,
        "away_team_id": None,
        "status": "Scheduled",
        "status_detail": "",
        "home_score": None,
        "away_score": None,
        "period": None,
        "clock": None,
        "venue": None,
        "live_summary": "",
        "live_plays": [],
        "source": "oddsapi",
    }
    
    # Parse bookmakers
    parsed: List[Dict[str, Any]] = []
    for bookmaker in event.get("bookmakers", []):
        book = bookmaker.get("title") or "Unknown"
        for market in bookmaker.get("markets", []):
            key = market.get("key")
            outcomes = market.get("outcomes", [])
            if key == "h2h":
                for outcome in outcomes:
                    name = outcome.get("name") or ""
                    selection = "home" if name == home_team else "away" if name == away_team else None
                    if selection:
                        decimal = _american_to_decimal(outcome.get("price"))
                        parsed.append({
                            "market": "ml", "selection": selection, "line": None,
                            "odds": decimal, "odds_input": str(outcome.get("price") or ""),
                            "source": "oddsapi", "bookmaker": book,
                        })
            elif key == "spreads":
                for outcome in outcomes:
                    name = outcome.get("name") or ""
                    selection = "home" if name == home_team else "away" if name == away_team else None
                    if selection:
                        line = _number(outcome.get("point"))
                        decimal = _american_to_decimal(outcome.get("price"))
                        parsed.append({
                            "market": "spread", "selection": selection, "line": line,
                            "odds": decimal, "odds_input": str(outcome.get("price") or ""),
                            "source": "oddsapi", "bookmaker": book,
                        })
            elif key == "totals":
                for outcome in outcomes:
                    name = outcome.get("name") or ""
                    selection = "over" if name == "Over" else "under" if name == "Under" else None
                    if selection:
                        line = _number(outcome.get("point"))
                        decimal = _american_to_decimal(outcome.get("price"))
                        parsed.append({
                            "market": "total", "selection": selection, "line": line,
                            "odds": decimal, "odds_input": str(outcome.get("price") or ""),
                            "source": "oddsapi", "bookmaker": book,
                        })
    return game, parsed


def _normalize_oddsapi_team(name: str) -> str:
    """Normalize team names from The Odds API to our abbreviations."""
    name_map = {
        "Atlanta Hawks": "ATL", "Boston Celtics": "BOS", "Brooklyn Nets": "BKN",
        "Charlotte Hornets": "CHA", "Chicago Bulls": "CHI", "Cleveland Cavaliers": "CLE",
        "Dallas Mavericks": "DAL", "Denver Nuggets": "DEN", "Detroit Pistons": "DET",
        "Golden State Warriors": "GSW", "Houston Rockets": "HOU", "Indiana Pacers": "IND",
        "LA Clippers": "LAC", "Los Angeles Clippers": "LAC", "Los Angeles Lakers": "LAL",
        "Memphis Grizzlies": "MEM", "Miami Heat": "MIA", "Milwaukee Bucks": "MIL",
        "Minnesota Timberwolves": "MIN", "New Orleans Pelicans": "NOP",
        "New York Knicks": "NYK", "Oklahoma City Thunder": "OKC", "Orlando Magic": "ORL",
        "Philadelphia 76ers": "PHI", "Phoenix Suns": "PHX", "Portland Trail Blazers": "POR",
        "Sacramento Kings": "SAC", "San Antonio Spurs": "SAS", "Toronto Raptors": "TOR",
        "Utah Jazz": "UTA", "Washington Wizards": "WAS",
    }
    return name_map.get(name, normalize_abbr(name))


def _parse_nba_scoreboard(payload: Dict[str, Any], scheduled_date: str) -> List[Dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    scoreboard = payload.get("scoreboard") or {}
    if not isinstance(scoreboard, dict):
        return []
    output: List[Dict[str, Any]] = []
    for event in scoreboard.get("games") or []:
        if not isinstance(event, dict):
            continue
        home = event.get("homeTeam") or {}
        away = event.get("awayTeam") or {}
        if not isinstance(home, dict):
            home = {}
        if not isinstance(away, dict):
            away = {}
        game_status = _as_int(event.get("gameStatus"))
        status = "Scheduled" if game_status == 1 else "In Progress" if game_status == 2 else "Final"
        output.append({
            "game_id": str(event.get("gameId") or ""),
            "source_game_id": str(event.get("gameId") or ""),
            "game_date": scheduled_date,
            "start_time": _iso_local_datetime(event.get("gameTimeUTC")),
            "season": str(event.get("seasonYear") or ""),
            "home_abbr": _team_abbr(home),
            "away_abbr": _team_abbr(away),
            "home_team_id": home.get("teamId"),
            "away_team_id": away.get("teamId"),
            "status": status,
            "status_detail": str(event.get("gameStatusText") or status),
            "home_score": _as_int(home.get("score")),
            "away_score": _as_int(away.get("score")),
            "period": _as_int(event.get("period")),
            "clock": event.get("gameClock"),
            "venue": event.get("arenaName"),
            "source": "nba-cdn",
        })
    return output


def _period_clock(game: Dict[str, Any]) -> Tuple[int, int]:
    period = int(game.get("period") or 0)
    clock = str(game.get("clock") or "")
    try:
        if clock.startswith("PT") and "M" in clock:
            minute_text, rest = clock[2:].split("M", 1)
            second_text = rest.rstrip("S")
            seconds_left = int(float(minute_text) * 60 + float(second_text))
        else:
            minute, second = clock.split(":")[-2:]
            seconds_left = int(minute) * 60 + int(float(second))
    except (ValueError, TypeError):
        seconds_left = 99_999
    return period, -seconds_left


def _merge_live(old: Optional[Dict[str, Any]], new: Dict[str, Any]) -> Dict[str, Any]:
    if not old:
        return new
    old_status = str(old.get("status") or "").lower()
    new_status = str(new.get("status") or "").lower()
    rank = {"scheduled": 0, "pre": 0, "in progress": 1, "final": 2}
    if rank.get(new_status, 0) < rank.get(old_status, 0):
        return {**new, **old, "source": old.get("source")}
    if old_status == "in progress" and new_status == "in progress":
        if _period_clock(new) < _period_clock(old):
            merged = dict(new)
            for key in ("period", "clock", "home_score", "away_score", "status_detail",
                        "live_summary", "live_plays", "period_scores"):
                if old.get(key) is not None:
                    merged[key] = old[key]
            merged["source"] = old.get("source") or new.get("source")
            return merged
    return new


class DataConnector:
    """Fetches public ESPN/NBA data and writes normalized snapshots to SQLite."""

    def __init__(self, db: Any):
        self.db = db
        self._lock = threading.Lock()
        self._last_request = 0.0
        self.last_sync: Optional[str] = None
        self.last_error: Optional[str] = None
        self.last_sources: List[str] = []
        # Cache simple en memoria con TTL
        self._cache: Dict[str, Tuple[Any, float]] = {}
        self._cache_ttl: Dict[str, int] = {
            "schedule_far": 20 * 60,      # 20 min para juegos lejanos
            "schedule_near": 3 * 60,      # 3 min dentro de la última hora
            "live_scores": 6,             # 6 seg para live (marcadores casi en vivo)
            "injuries": 10 * 60,          # 10 min para lesiones
            "odds": 5 * 60,               # 5 min para cuotas
        }

    def _get_cache(self, key: str) -> Optional[Any]:
        if key in self._cache:
            value, expires = self._cache[key]
            if time.monotonic() < expires:
                return value
            else:
                del self._cache[key]
        return None

    def _set_cache(self, key: str, value: Any, ttl_key: str = "schedule_far") -> None:
        ttl = self._cache_ttl.get(ttl_key, 60)
        self._cache[key] = (value, time.monotonic() + ttl)

    def _paced_json(
        self, url: str, source: str = "espn", ttl_key: str = "schedule_far",
        bypass_cache: bool = False,
    ) -> Any:
        # Verificar cache
        if not bypass_cache:
            cached = self._get_cache(url)
            if cached is not None:
                LOG.debug("Cache hit para %s", source)
                return cached
        
        with self._lock:
            delay = 0.35 - (time.monotonic() - self._last_request)
            if delay > 0:
                time.sleep(delay)
            self._last_request = time.monotonic()

        # cdn.nba.com exige/agradece Referer de nba.com (no afecta a stats.nba.com).
        req_headers = {"Referer": "https://www.nba.com/"} if "cdn.nba.com" in url else None
        data = fetch_json_backoff(url, headers=req_headers, source=source)
        if data is not None:
            self._set_cache(url, data, ttl_key)
        return data

    def _espn_date(
        self, day: str, fresh: bool = False,
    ) -> List[Tuple[Dict[str, Any], List[Dict[str, Any]]]]:
        url = f"{ESPN}/scoreboard?{urlencode({'dates': day.replace('-', '')})}"
        # TTL dinámico: hoy = live_scores (15 s) para marcadores en vivo casi
        # en tiempo real; mañana = 60 s; lejano = 20 min.
        today = local_today().isoformat()
        tomorrow = (local_today() + timedelta(days=1)).isoformat()
        if day == today:
            ttl_key = "live_scores"
        elif day == tomorrow:
            ttl_key = "schedule_near"
        else:
            ttl_key = "schedule_far"
        payload = self._paced_json(
            url, source="espn", ttl_key=ttl_key, bypass_cache=fresh,
        )
        if not isinstance(payload, dict):
            return []
        return [
            _parse_espn_event(event, day)
            for event in payload.get("events", [])
            if isinstance(event, dict)
        ]

    def _oddsapi_date(self, day: str) -> List[Tuple[Dict[str, Any], List[Dict[str, Any]]]]:
        """Fetch odds from The Odds API for a specific date."""
        odds_key = SETTINGS.odds_key
        if not odds_key:
            return []
        params = {
            "apiKey": odds_key,
            "regions": SETTINGS.get("odds_regions", "us"),
            "markets": "h2h,spreads,totals",
            "dateFormat": "iso",
            "oddsFormat": "american",
        }
        # The Odds API doesn't support date filtering directly, so we fetch all and filter
        try:
            payload = self._paced_json(f"{ODDS_API}?{urlencode(params)}")
        except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError) as exc:
            LOG.debug("Odds API error: %s", exc)
            return []
        if not isinstance(payload, list):
            return []
        results = []
        for event in payload:
            if not isinstance(event, dict):
                continue
            commence = event.get("commence_time") or ""
            if not commence.startswith(day):
                continue
            try:
                game, lines = _parse_oddsapi_event(event, day)
                if game.get("home_abbr") and game.get("away_abbr"):
                    results.append((game, lines))
            except Exception as exc:
                LOG.debug("Error parsing Odds API event: %s", exc)
        return results

    # ------------------------------------------------------------------
    # Fuentes gratuitas adicionales (stats.nba.com, ESPN core) con as-of
    # ------------------------------------------------------------------
    def _disk_cache_path(self, key: str) -> str:
        import hashlib
        cache_dir = os.path.join(os.path.dirname(str(self.db.path)), ".cache")
        os.makedirs(cache_dir, exist_ok=True)
        h = hashlib.md5(key.encode("utf-8")).hexdigest()
        return os.path.join(cache_dir, h + ".json")

    def _disk_cache_get(self, key: str, ttl_sec: int) -> Optional[Any]:
        path = self._disk_cache_path(key)
        try:
            if os.path.exists(path) and (time.time() - os.path.getmtime(path)) < ttl_sec:
                with open(path, "r", encoding="utf-8") as fh:
                    return json.load(fh)
        except Exception:
            pass
        return None

    def _disk_cache_set(self, key: str, data: Any) -> None:
        try:
            with open(self._disk_cache_path(key), "w", encoding="utf-8") as fh:
                json.dump(data, fh)
        except Exception:
            pass

    def _statsnba_get(self, endpoint: str, params: Dict[str, Any],
                      ttl_sec: int = 6 * 3600) -> Optional[Dict[str, Any]]:
        """GET a stats.nba.com con pausa aleatoria 2-4s, timeout amplio y caché.
        No cachea respuestas con resultSet vacío."""
        import random
        key = "statsnba:" + endpoint + ":" + urlencode(sorted(params.items()))
        cached = self._disk_cache_get(key, ttl_sec)
        if cached is not None:
            return cached
        if not _circuit_breaker.allow("stats_nba"):
            return None
        time.sleep(random.uniform(2.0, 4.0))  # pausa aleatoria obligatoria
        url = "%s/%s?%s" % (STATS_NBA, endpoint, urlencode(params))
        data = fetch_json_backoff(
            url,
            headers={
                "Referer": "https://www.nba.com/",
                "Origin": "https://www.nba.com",
                "Accept": "application/json, text/plain, */*",
            },
            timeout=20.0,
            max_attempts=2,
            source="stats_nba",
        )
        if not isinstance(data, dict):
            return None
        # Evitar cachear/propagar resultSet vacío.
        rs = data.get("resultSets") or data.get("resultSet")
        if isinstance(rs, list):
            if len(rs) == 0 or all((not r.get("rowSet")) for r in rs if isinstance(r, dict)):
                LOG.debug("stats.nba.com resultSet vacío para %s; no se cachea", endpoint)
                return None
        elif rs is not None and not rs:
            return None
        self._disk_cache_set(key, data)
        return data

    def fetch_team_gamelogs(self, team_id: str, season: str) -> List[Dict[str, Any]]:
        """teamgamelogs de stats.nba.com (free). Devuelve lista de juegos (as-of)."""
        data = self._statsnba_get(
            "teamgamelogs",
            {
                "TeamID": team_id,
                "Season": season,
                "SeasonType": "Regular Season",
                "PerMode": "Totals",
            },
        )
        if not data:
            return []
        out: List[Dict[str, Any]] = []
        for rs in (data.get("resultSets") or []):
            headers = rs.get("headers") or []
            for row in (rs.get("rowSet") or []):
                rec = {headers[i]: row[i] for i in range(min(len(headers), len(row)))}
                out.append(rec)
        return out

    def espn_core_odds(self, limit: int = 300) -> List[Dict[str, Any]]:
        """Historial/movimiento de cuotas desde ESPN core (free). Alterna host ante 403."""
        cached = self._disk_cache_get("espn_core_odds", 10 * 60)
        if cached is not None:
            return cached
        events: List[Dict[str, Any]] = []
        for host in (ESPN_CORE, ESPN_CORE_ALT):
            url = "%s/events?limit=%d" % (host, max(1, min(int(limit), 300)))
            data = fetch_json_backoff(url, timeout=12.0, max_attempts=2, source="espn_core")
            if isinstance(data, dict):
                items = data.get("items") or data.get("events") or []
                if items:
                    events = items
                    break
            # 403 u host caído: probar el alterno.
        if events:
            self._disk_cache_set("espn_core_odds", events)
        return events

    def fetch_espn_core_odds_for_game(self, event_id: str, fresh: bool = False) -> List[Dict[str, Any]]:
        """
        Fetch detailed odds (opening, closing, current) from ESPN Core for a specific event.
        Uses the competition odds endpoint: /v2/sports/basketball/leagues/nba/events/{id}/competitions/{id}/odds
        Filters out 'Live Odds' and non-bookmaker sources like numberfire/teamrankings.
        Prioritizes DraftKings (provider_id=100).
        """
        cache_key = f"espn_core_odds:{event_id}"
        cached = self._disk_cache_get(cache_key, 5 * 60) if not fresh else None
        if cached is not None:
            return cached
        
        # Get the competition ID (usually same as event ID)
        url = f"{ESPN_CORE}/events/{event_id}/competitions/{event_id}/odds"
        data = fetch_json_backoff(url, timeout=10.0, max_attempts=2, source="espn_core_odds")
        
        if not isinstance(data, dict):
            return []
        
        items = data.get("items") or data.get("odds") or []
        if not isinstance(items, list):
            return []
        
        parsed_odds = []
        for offer in items:
            if not isinstance(offer, dict):
                continue
            
            provider = offer.get("provider") or {}
            provider_id = str(provider.get("id") or offer.get("providerId") or "")
            book = provider.get("name") or offer.get("providerName") or "ESPN"
            
            # Filter: exclude "Live Odds" and non-bookmaker sources
            book_lower = str(book).lower()
            if "live odds" in book_lower or "numberfire" in book_lower or "teamrankings" in book_lower:
                continue
            
            # Parse odds data - ESPN Core structure has:
            # - Root level 'open' and 'current' for total lines
            # - homeTeamOdds.open/current for home spread/moneyline
            # - awayTeamOdds.open/current for away spread/moneyline
            home_odds = offer.get("homeTeamOdds") or {}
            away_odds = offer.get("awayTeamOdds") or {}
            open_block = offer.get("open") or {}
            current_block = offer.get("current") or {}
            
            def get_line(block, key):
                if not isinstance(block, dict):
                    return None
                val = block.get(key)
                if val is not None:
                    try:
                        return float(str(val).replace("+", ""))
                    except (TypeError, ValueError):
                        return None
                return None
            
            def get_odds(block, key):
                if not isinstance(block, dict):
                    return None
                val = block.get(key)
                if val is not None:
                    try:
                        return float(val)
                    except (TypeError, ValueError):
                        return None
                return None
            
            # Opening lines
            # Total opening from root 'open' block
            total_open = get_line(open_block.get("total"), "alternateDisplayValue") or get_line(open_block.get("total"), "american")
            if total_open is None:
                total_open = get_line(open_block.get("over"), "alternateDisplayValue") or get_line(open_block.get("over"), "american")
            
            # Home spread/moneyline opening
            home_spread_open = get_line(home_odds.get("open", {}).get("pointSpread"), "alternateDisplayValue") or get_line(home_odds.get("open", {}).get("pointSpread"), "american")
            if home_spread_open is None:
                home_spread_open = get_line(home_odds.get("open", {}).get("spread"), "alternateDisplayValue") or get_line(home_odds.get("open", {}).get("spread"), "american")
            home_ml_open = get_odds(home_odds.get("open", {}).get("moneyLine"), "value") or get_odds(home_odds.get("open", {}).get("moneyLine"), "decimal")
            
            # Away spread/moneyline opening
            away_spread_open = get_line(away_odds.get("open", {}).get("pointSpread"), "alternateDisplayValue") or get_line(away_odds.get("open", {}).get("pointSpread"), "american")
            if away_spread_open is None:
                away_spread_open = get_line(away_odds.get("open", {}).get("spread"), "alternateDisplayValue") or get_line(away_odds.get("open", {}).get("spread"), "american")
            away_ml_open = get_odds(away_odds.get("open", {}).get("moneyLine"), "value") or get_odds(away_odds.get("open", {}).get("moneyLine"), "decimal")
            
            # Current/Closing lines
            # Total current from root 'current' block
            total_current = get_line(current_block.get("total"), "alternateDisplayValue") or get_line(current_block.get("total"), "american")
            if total_current is None:
                total_current = get_line(current_block.get("over"), "alternateDisplayValue") or get_line(current_block.get("over"), "american")
            
            # Home spread/moneyline current
            home_spread_current = get_line(home_odds.get("current", {}).get("pointSpread"), "alternateDisplayValue") or get_line(home_odds.get("current", {}).get("pointSpread"), "american")
            if home_spread_current is None:
                home_spread_current = get_line(home_odds.get("current", {}).get("spread"), "alternateDisplayValue") or get_line(home_odds.get("current", {}).get("spread"), "american")
            home_ml_current = get_odds(home_odds.get("current", {}).get("moneyLine"), "value") or get_odds(home_odds.get("current", {}).get("moneyLine"), "decimal")
            
            # Away spread/moneyline current
            away_spread_current = get_line(away_odds.get("current", {}).get("pointSpread"), "alternateDisplayValue") or get_line(away_odds.get("current", {}).get("pointSpread"), "american")
            if away_spread_current is None:
                away_spread_current = get_line(away_odds.get("current", {}).get("spread"), "alternateDisplayValue") or get_line(away_odds.get("current", {}).get("spread"), "american")
            away_ml_current = get_odds(away_odds.get("current", {}).get("moneyLine"), "value") or get_odds(away_odds.get("current", {}).get("moneyLine"), "decimal")
            
            # Cierre: verificado SOLO si el payload trae bloque closing
            # explicito (raiz o por equipo); si no, current como aproximado
            # y queda marcado closing_verified=False para no fingir cierre.
            _close_root = offer.get("closing") or {}
            _close_home = home_odds.get("closing") or {}
            _close_away = away_odds.get("closing") or {}
            _exp_total = get_line(_close_root.get("total"), "alternateDisplayValue") or get_line(_close_root.get("over"), "alternateDisplayValue")
            _exp_h_spread = get_line(_close_home.get("pointSpread"), "alternateDisplayValue") or get_line(_close_home.get("pointSpread"), "american") or get_line(_close_home.get("spread"), "alternateDisplayValue")
            _exp_a_spread = get_line(_close_away.get("pointSpread"), "alternateDisplayValue") or get_line(_close_away.get("pointSpread"), "american") or get_line(_close_away.get("spread"), "alternateDisplayValue")
            _exp_h_ml = get_odds(_close_home.get("moneyLine"), "value") or get_odds(_close_home.get("moneyLine"), "decimal")
            _exp_a_ml = get_odds(_close_away.get("moneyLine"), "value") or get_odds(_close_away.get("moneyLine"), "decimal")
            closing_verified = any(
                v is not None for v in (_exp_total, _exp_h_spread, _exp_a_spread, _exp_h_ml, _exp_a_ml)
            )
            home_spread_close = _exp_h_spread if _exp_h_spread is not None else home_spread_current
            away_spread_close = _exp_a_spread if _exp_a_spread is not None else away_spread_current
            total_close = _exp_total if _exp_total is not None else total_current
            home_ml_close = _exp_h_ml if _exp_h_ml is not None else home_ml_current
            away_ml_close = _exp_a_ml if _exp_a_ml is not None else away_ml_current
            
            # Prioritize DraftKings (provider_id=100)
            priority = 0 if provider_id == "100" else 1
            
            parsed_odds.append({
                "bookmaker": book,
                "provider_id": provider_id,
                "priority": priority,
                "closing_verified": bool(closing_verified),
                "opening": {
                    "spread_home": home_spread_open,
                    "spread_away": away_spread_open,
                    "total": total_open,
                    "ml_home": home_ml_open,
                    "ml_away": away_ml_open,
                },
                "closing": {
                    "spread_home": home_spread_close,
                    "spread_away": away_spread_close,
                    "total": total_close,
                    "ml_home": home_ml_close,
                    "ml_away": away_ml_close,
                },
                "current": {
                    "spread_home": home_spread_current,
                    "spread_away": away_spread_current,
                    "total": total_current,
                    "ml_home": home_ml_current,
                    "ml_away": away_ml_current,
                },
            })
        
        # Sort by priority (DraftKings first)
        parsed_odds.sort(key=lambda x: x["priority"])
        
        if parsed_odds:
            self._disk_cache_set(cache_key, parsed_odds)
        
        return parsed_odds

    def refresh_scores(
        self, start_date: Optional[str] = None, days: int = 7, *,
        fresh: bool = False, espn_only: bool = False,
        replace_frozen_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        start = date.fromisoformat(start_date) if start_date else local_today()
        days = max(1, min(int(days), 14))
        games: Dict[str, Dict[str, Any]] = {}
        lines: List[Tuple[str, Dict[str, Any]]] = []
        errors: List[str] = []
        sources: List[str] = []
        
        def fetch_day(current: str) -> Tuple[List[Tuple[Dict, List]], List[Tuple[Dict, List]], Optional[Dict]]:
            """Fetch all sources for a single day (secuencial, sin ráfagas)."""
            espn_result = []
            oddsapi_result = []
            nba_cdn_result = None
            
            # ESPN
            try:
                espn_result = self._espn_date(current, fresh=True) if fresh else self._espn_date(current)
            except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError) as exc:
                errors.append(f"ESPN {current}: {type(exc).__name__}: {exc}")
            
            # OddsAPI
            if not espn_only:
                try:
                    oddsapi_result = self._oddsapi_date(current)
                except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError) as exc:
                    errors.append(f"OddsAPI {current}: {type(exc).__name__}: {exc}")
            
            # NBA CDN (solo para hoy)
            today = local_today().isoformat()
            if current == today:
                try:
                    payload = self._paced_json(
                        NBA_SCOREBOARD, source="nba_cdn", ttl_key="live_scores",
                        bypass_cache=fresh,
                    )
                    nba_cdn_result = _parse_nba_scoreboard(payload, today)
                except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError) as exc:
                    LOG.debug("NBA CDN fallback no disponible para %s: %s", current, exc)
            
            return espn_result, oddsapi_result, nba_cdn_result
        
        # Procesar días secuencialmente: ESPN devuelve 401 ante ráfagas
        # paralelas; _paced_json ya espacia >=0.35s entre peticiones y aquí
        # se suma una pausa corta entre días.
        day_results = {}
        for offset in range(days):
            try:
                day_results[offset] = fetch_day((start + timedelta(days=offset)).isoformat())
            except Exception as exc:
                errors.append(f"Day {offset}: {type(exc).__name__}: {exc}")
            time.sleep(0.35)
        
        # Procesar resultados por día
        for offset in range(days):
            current = (start + timedelta(days=offset)).isoformat()
            espn_parsed, oddsapi_parsed, nba_cdn_parsed = day_results.get(offset, ([], [], None))
            
            # ESPN
            if espn_parsed:
                sources.append("ESPN")
                for game, game_lines in espn_parsed:
                    if game["game_id"] and game["home_abbr"] and game["away_abbr"]:
                        old = self.db.get_game(game["game_id"])
                        games[game["game_id"]] = _merge_live(old, game)
                        lines.extend((game["game_id"], line) for line in game_lines)
            
            # OddsAPI
            if oddsapi_parsed:
                sources.append("OddsAPI")
                for game, game_lines in oddsapi_parsed:
                    game_id = game.get("game_id") or f"oddsapi_{game['home_abbr']}{game['away_abbr']}{current}"
                    if game_id and game["home_abbr"] and game["away_abbr"]:
                        old = self.db.get_game(game_id)
                        merged = _merge_live(old, game)
                        games[merged["game_id"]] = merged
                        lines.extend((merged["game_id"], line) for line in game_lines)
            
            # NBA CDN (solo hoy)
            if nba_cdn_parsed:
                sources.append("NBA CDN")
                for fallback in nba_cdn_parsed:
                    if not fallback.get("game_id") or not fallback.get("home_abbr"):
                        continue
                    matching = next((
                        candidate for candidate in games.values()
                        if candidate.get("game_date") == current
                        and candidate.get("home_abbr") == fallback.get("home_abbr")
                        and candidate.get("away_abbr") == fallback.get("away_abbr")
                    ), None)
                    if matching:
                        fallback["game_id"] = matching["game_id"]
                    old = games.get(fallback["game_id"]) or self.db.get_game(fallback["game_id"])
                    merged = _merge_live(old, fallback)
                    games[merged["game_id"]] = merged
        
        # ESPN Core Odds (opening/closing lines) - fetch for games without FROZEN lines
        # Only for pre-game games to avoid rate limiting
        if games:
            sources.append("ESPN Core")
            for game in games.values():
                game_id = game.get("game_id")
                if not game_id or str(game.get("status") or "").lower() not in ("scheduled", "pre", "pregame"):
                    continue
                # Check if lines are already frozen
                frozen_lines = self.db.get_market_lines(game_id)
                has_frozen = any(line.get("frozen") for line in frozen_lines.values())
                replace_frozen = (
                    bool(replace_frozen_date)
                    and str(game.get("game_date") or "") == str(replace_frozen_date)
                )
                if has_frozen and not replace_frozen:
                    continue  # Don't overwrite FROZEN lines
                
                # Fetch ESPN Core odds for this game
                try:
                    core_odds = (
                        self.fetch_espn_core_odds_for_game(game_id, fresh=True)
                        if fresh else self.fetch_espn_core_odds_for_game(game_id)
                    )
                    if core_odds:
                        # Use the best (highest priority) bookmaker's lines
                        best = core_odds[0]
                        opening = best.get("opening", {})
                        closing = best.get("closing", {})
                        current = best.get("current", {})
                        
                        # Check if opening lines already exist
                        existing_lines = self.db.get_market_lines(game_id)
                        has_opening = any(line.get("is_opening") for line in existing_lines.values())
                        
                        # Save opening lines if not already captured (use _opening suffix for selection)
                        if not has_opening:
                            if opening.get("spread_home") is not None:
                                self.db.save_market_line(
                                    game_id, "spread", "home_opening", opening["spread_home"], None, None,
                                    source="espn_core", respect_frozen=True, bookmaker=best["bookmaker"],
                                    is_opening=True
                                )
                            if opening.get("spread_away") is not None:
                                self.db.save_market_line(
                                    game_id, "spread", "away_opening", opening["spread_away"], None, None,
                                    source="espn_core", respect_frozen=True, bookmaker=best["bookmaker"],
                                    is_opening=True
                                )
                            if opening.get("total") is not None:
                                self.db.save_market_line(
                                    game_id, "total", "over_opening", opening["total"], None, None,
                                    source="espn_core", respect_frozen=True, bookmaker=best["bookmaker"],
                                    is_opening=True
                                )
                            if opening.get("total") is not None:
                                self.db.save_market_line(
                                    game_id, "total", "under_opening", opening["total"], None, None,
                                    source="espn_core", respect_frozen=True, bookmaker=best["bookmaker"],
                                    is_opening=True
                                )
                            if opening.get("ml_home") is not None:
                                self.db.save_market_line(
                                    game_id, "ml", "home_opening", None, opening["ml_home"], None,
                                    source="espn_core", respect_frozen=True, bookmaker=best["bookmaker"],
                                    is_opening=True
                                )
                            if opening.get("ml_away") is not None:
                                self.db.save_market_line(
                                    game_id, "ml", "away_opening", None, opening["ml_away"], None,
                                    source="espn_core", respect_frozen=True, bookmaker=best["bookmaker"],
                                    is_opening=True
                                )
                        
                        # Save closing lines for final evaluation (use _closing suffix for selection)
                        # Fuente marcada: verificado solo con bloque closing explicito del payload.
                        _closing_source = "espn_core_verified" if best.get("closing_verified") else "espn_core_approx"
                        if closing.get("spread_home") is not None:
                            self.db.save_market_line(
                                game_id, "spread", "home_closing", closing["spread_home"], None, None,
source=_closing_source, respect_frozen=True, bookmaker=best["bookmaker"],
                                    is_closing=True
                            )
                        if closing.get("spread_away") is not None:
                            self.db.save_market_line(
                                game_id, "spread", "away_closing", closing["spread_away"], None, None,
source=_closing_source, respect_frozen=True, bookmaker=best["bookmaker"],
                                    is_closing=True
                            )
                        if closing.get("total") is not None:
                            self.db.save_market_line(
                                game_id, "total", "over_closing", closing["total"], None, None,
source=_closing_source, respect_frozen=True, bookmaker=best["bookmaker"],
                                    is_closing=True
                            )
                        if closing.get("total") is not None:
                            self.db.save_market_line(
                                game_id, "total", "under_closing", closing["total"], None, None,
source=_closing_source, respect_frozen=True, bookmaker=best["bookmaker"],
                                    is_closing=True
                            )
                        if closing.get("ml_home") is not None:
                            self.db.save_market_line(
                                game_id, "ml", "home_closing", None, closing["ml_home"], None,
source=_closing_source, respect_frozen=True, bookmaker=best["bookmaker"],
                                    is_closing=True
                            )
                        if closing.get("ml_away") is not None:
                            self.db.save_market_line(
                                game_id, "ml", "away_closing", None, closing["ml_away"], None,
source=_closing_source, respect_frozen=True, bookmaker=best["bookmaker"],
                                    is_closing=True
                            )
                except Exception as exc:
                    LOG.debug("ESPN Core odds fetch failed for %s: %s", game_id, exc)
        if games:
            self.db.upsert_games(games.values())
            refreshed_line_keys = {
                (str(game_id), str(line.get("market") or ""), str(line.get("selection") or ""))
                for game_id, line in lines
            }
            for game_id, line in lines:
                game = games.get(str(game_id)) or {}
                replace_frozen = (
                    bool(replace_frozen_date)
                    and str(game.get("game_date") or "") == str(replace_frozen_date)
                    and str(game.get("status") or "").lower() in ("scheduled", "pre", "pregame")
                )
                self.db.save_market_line(
                    game_id, line["market"], line["selection"], line.get("line"),
                    line.get("odds"), line.get("odds_input"), source=line["source"],
                    respect_manual=True, respect_frozen=not replace_frozen,
                    bookmaker=line.get("bookmaker"), is_frozen=replace_frozen,
                )
            if replace_frozen_date:
                for game in games.values():
                    if (str(game.get("game_date") or "") != str(replace_frozen_date)
                            or str(game.get("status") or "").lower() not in ("scheduled", "pre", "pregame")):
                        continue
                    gid = str(game["game_id"])
                    for market, selections in (
                        ("ml", ("home", "away")),
                        ("spread", ("home", "away")),
                        ("total", ("over", "under")),
                    ):
                        existing = self.db.get_market_lines(gid)
                        for selection in selections:
                            if (gid, market, selection) in refreshed_line_keys:
                                continue
                            row = existing.get(f"{market}:{selection}")
                            if row and row.get("odds") is not None:
                                self.db.save_market_line(
                                    gid, market, selection, row.get("line"), None, None,
                                    source="reanalyze_no_fresh_quote", respect_manual=True,
                                    respect_frozen=False, is_frozen=True,
                                )
            # Freeze lines for games that are about to start (next 2 hours)
            self._freeze_upcoming_games(games.values())
            
            # Datos complementarios en secuencial (sin ráfagas a ESPN)
            self._refresh_complementary(list(games.values()))
            
            self.last_sync = now_iso()
            self.last_sources = sorted(set(sources))
            self.last_error = "; ".join(errors) if errors else None
            self.db.set_meta("last_live_sync", self.last_sync)
            self.db.set_meta("last_live_sources", self.last_sources)
            self.db.set_meta("last_live_error", self.last_error)
        elif errors:
            self.last_error = "; ".join(errors)
        return {
            "games": len(games), "sources": self.last_sources,
            "last_sync": self.last_sync, "error": self.last_error,
        }

    def _freeze_upcoming_games(self, games: Iterable[Dict[str, Any]]) -> None:
        """Freeze market lines for games starting within the next 2 hours."""
        now = datetime.now()
        freeze_window = timedelta(hours=2)
        for game in games:
            if str(game.get("status") or "").lower() in ("in progress", "final", "post"):
                continue
            start_time = game.get("start_time")
            game_date = game.get("game_date")
            if not start_time or not game_date:
                continue
            try:
                raw_start = str(start_time)
                if "T" in raw_start:  # formato nuevo ISO completo (Fase 7)
                    start_dt = datetime.fromisoformat(raw_start.replace("Z", "+00:00"))
                    if start_dt.tzinfo is not None:
                        start_dt = start_dt.astimezone().replace(tzinfo=None)
                else:  # formato viejo solo-hora: combinar con game_date
                    start_dt = datetime.fromisoformat(f"{game_date}T{raw_start}")
                time_until_start = (start_dt - now).total_seconds() / 3600
                if 0 <= time_until_start <= 2.0:
                    self.db.freeze_market_lines(game["game_id"])
                    LOG.info("Líneas congeladas para %s (%s @ %s) - falta <2h",
                             game["game_id"], game.get("away_abbr"), game.get("home_abbr"))
            except (ValueError, TypeError):
                pass

    def _refresh_complementary(self, games: Iterable[Dict[str, Any]]) -> None:
        """Refresh complementario secuencial con pausa corta entre tareas.

        Antes corría en paralelo (4 workers) y ESPN respondía 401 por
        ráfaga. Cada tarea falla aislada: su error se loguea y no impide
        a las siguientes ni rompe el sync principal."""
        game_list = list(games)
        for refresh in (
            self._refresh_injuries,
            self._refresh_lineups,
            self._refresh_team_stats,
            self._capture_final_boxscores,
        ):
            try:
                refresh(game_list)
            except Exception as exc:
                LOG.warning("Error en refresh complementario: %s", exc)
            time.sleep(0.35)

    def _refresh_injuries(self, games: Iterable[Dict[str, Any]]) -> None:
        # Cadena de fuentes: web.api (funciona) -> site.api -> summary por partido
        payload: Dict[str, Any] = {}
        for inj_url in (
            "https://site.web.api.espn.com/apis/site/v2/sports/basketball/nba/injuries",
            f"{ESPN}/injuries",
        ):
            try:
                payload = self._paced_json(inj_url)
            except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError) as exc:
                LOG.warning("No se pudieron actualizar las bajas ESPN (%s): %s", inj_url, exc)
                payload = {}
            if payload:
                break
        payload = _as_dict(payload)
        records = _parse_injuries(payload)
        by_team: Dict[str, List[Dict[str, Any]]] = {}
        for item in records:
            by_team.setdefault(item["team_abbr"], []).append(item)
        for game in games:
            today_local = local_today()
            if game.get("game_date") not in (today_local.isoformat(),
                                              (today_local + timedelta(days=1)).isoformat()):
                continue
            selected = (
                by_team.get(game["home_abbr"], []) + by_team.get(game["away_abbr"], [])
            )
            # Fallback: summary endpoint per game (has root-level injuries)
            if not selected and str(game.get("game_id") or "").isdigit():
                try:
                    summary_inj = fetch_game_injuries_espn(str(game["game_id"]))
                    selected = summary_inj
                except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError) as exc:
                    LOG.debug("No se pudo consultar summary de lesiones: %s", exc)
            if selected:
                self.db.save_injury_snapshot(
                    [dict(item, game_id=game["game_id"]) for item in selected],
                    game_id=game["game_id"], source="espn",
                )

    def _refresh_lineups(self, games: Iterable[Dict[str, Any]]) -> None:
        today_local = local_today()
        for game in games:
            if str(game.get("game_date") or "") not in (
                today_local.isoformat(),
                (today_local + timedelta(days=1)).isoformat(),
            ):
                continue
            lineups: Dict[str, Any] = {"confirmed": False, "home": [], "away": [], "source": "espn"}
            confirmed = False
            if str(game.get("game_id") or "").isdigit():
                try:
                    summary = self._paced_json(
                        f"{ESPN}/summary?event={game['game_id']}"
                    )
                    summary = _as_dict(summary)
                    for team_key in ("home", "away"):
                        abbr = game[f"{team_key}_abbr"]
                        team_players = _parse_confirmed_lineup(summary, abbr)
                        lineups[team_key] = team_players
                        if team_players:
                            confirmed = True
                except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError) as exc:
                    LOG.debug("No se pudo consultar alineación confirmada: %s", exc)
            for team_key in ("home", "away"):
                abbr = game[f"{team_key}_abbr"]
                if lineups[team_key]:
                    continue
                team = TEAMS.get(abbr) or {}
                espn_id = team.get("espn_id")
                if not espn_id:
                    continue
                try:
                    roster = self._paced_json(f"{ESPN}/teams/{espn_id}/roster")
                    lineups[team_key] = _parse_roster_preview(_as_dict(roster))
                except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError) as exc:
                    LOG.debug("No se pudo consultar plantilla de %s: %s", abbr, exc)
            lineups["confirmed"] = confirmed
            lineups["updated_at"] = now_iso()
            self.db.save_game_lineups(str(game["game_id"]), lineups)

    def _refresh_team_stats(self, games: Iterable[Dict[str, Any]]) -> None:
        teams = {abbr for game in games for abbr in
                 (game.get("home_abbr"), game.get("away_abbr")) if abbr}
        today = local_today().isoformat()
        for abbr in sorted(teams):
            cached = self.db.get_team_stats(abbr, today)
            if cached and cached.get("as_of_date") == today and cached.get("source") == "espn-public":
                continue
            team = TEAMS.get(abbr) or {}
            espn_id = team.get("espn_id")
            if not espn_id:
                continue
            try:
                payload = self._paced_json(f"{ESPN}/teams/{espn_id}/statistics")
                row = _parse_espn_team_stats(_as_dict(payload), abbr)
                if row:
                    self.db.save_team_stats([row])
            except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError) as exc:
                LOG.warning("No se pudieron actualizar estadísticas de %s: %s", abbr, exc)

    def _capture_final_boxscores(self, games: Iterable[Dict[str, Any]], limit: int = 20) -> int:
        """Guarda boxscore de equipo de partidos finalizados sin el.

        Reutiliza el summary ESPN ya existente (LiveConnector): solo se
        persiste ``team_totals`` en la forma cruda teams/statistics que
        consume model_engine.team_totals_from_boxscore. Tope por sync y
        errores aislados por partido (nunca rompe el refresh)."""
        saved = 0
        for game in games:
            if saved >= int(limit):
                break
            if str(game.get("status") or "").strip().lower() != "final":
                continue
            espn_id = str(game.get("source_game_id") or "")
            game_id = str(game.get("game_id") or "")
            if not espn_id or not game_id or game.get("boxscore"):
                continue
            try:
                summary = _as_dict(LiveConnector().summary(espn_id))
                totals = summary.get("team_totals") or []
                players_raw = summary.get("players_raw") or []
                if totals or players_raw:
                    payload: Dict[str, Any] = {}
                    if totals:
                        payload["teams"] = totals
                    if players_raw:
                        payload["players"] = players_raw
                    self.db.save_game_boxscore(game_id, payload)
                    saved += 1
            except Exception as exc:  # un partido malo no tumba el sync
                LOG.debug("boxscore final %s: %s", game_id, exc)
        return saved

    def backfill_final_boxscores(self, limit: int = 20) -> Dict[str, Any]:
        """Backfill ACOTADO de boxscores de finalizados sin bloque completo.

        Selecciona como maximo ``limit`` partidos finalizados cuyo
        boxscore_json este vacio o sin clave players (registros antiguos
        solo-teams incluidos), descarga su summary ESPN ($0, endpoint ya
        existente) y persiste teams+players. Errores aislados por partido;
        nunca barrido total. Devuelve contadores para auditoria."""
        limit_n = max(1, int(limit or 20))
        query_fn = getattr(self.db, "query", None)
        if not callable(query_fn):
            return {"attempted": 0, "saved": 0, "errors": ["bd sin query()"]}
        # Elegibilidad: source_game_id presente, o game_id numerico ESPN
        # (los finalizados historicos ESPN tienen game_id=event_id aunque
        # source_game_id quedo NULL en merges antiguos; verificado en BD).
        base_where = (
            "lower(status)='final' AND ("
            "(source_game_id IS NOT NULL AND source_game_id != '') "
            "OR (game_id NOT GLOB '*[^0-9]*' AND length(game_id) >= 5))"
        )
        rows: List[Dict[str, Any]] = []
        try:
            rows = query_fn(
                f"SELECT game_id, COALESCE(NULLIF(source_game_id,''), game_id) AS espn_id "
                f"FROM games WHERE {base_where} "
                "AND (boxscore_json IS NULL OR length(boxscore_json) <= 2 "
                "OR json_extract(boxscore_json, '$.players') IS NULL) "
                "ORDER BY game_date DESC LIMIT ?",
                (limit_n,),
            )
        except Exception:
            rows = query_fn(
                f"SELECT game_id, COALESCE(NULLIF(source_game_id,''), game_id) AS espn_id "
                f"FROM games WHERE {base_where} "
                "AND (boxscore_json IS NULL OR length(boxscore_json) <= 2) "
                "ORDER BY game_date DESC LIMIT ?",
                (limit_n,),
            )
        saved = 0
        errors: List[str] = []
        for row in rows:
            game_id = str(row.get("game_id") or "")
            espn_id = str(row.get("espn_id") or row.get("source_game_id") or "")
            if not game_id or not espn_id:
                continue
            try:
                summary = _as_dict(LiveConnector().summary(espn_id))
                totals = summary.get("team_totals") or []
                players_raw = summary.get("players_raw") or []
                if totals or players_raw:
                    payload = {}
                    if totals:
                        payload["teams"] = totals
                    if players_raw:
                        payload["players"] = players_raw
                    self.db.save_game_boxscore(game_id, payload)
                    saved += 1
                else:
                    errors.append(f"{game_id}: summary sin boxscore")
            except Exception as exc:
                errors.append(f"{game_id}: {type(exc).__name__}: {exc}")
        return {"attempted": len(rows), "saved": saved, "errors": errors[:20]}


def _parse_injuries(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    payload = _as_dict(payload)
    records: List[Dict[str, Any]] = []
    cutoff = local_today() - timedelta(days=7)
    raw = payload.get("injuries") or payload.get("teams") or []
    if isinstance(raw, dict):
        raw = list(raw.values())
    for item in raw:
        if not isinstance(item, dict):
            continue
        team = item.get("team") or {}
        team_name = str(item.get("displayName") or item.get("name") or "").lower()
        if not team.get("abbreviation") and team_name:
            for abbreviation, metadata in TEAMS.items():
                if str(metadata.get("name") or "").lower() == team_name:
                    team = {"abbreviation": abbreviation}
                    break
        injuries = item.get("injuries") or item.get("athletes") or [item]
        for report in injuries:
            if not isinstance(report, dict):
                continue
            athlete = report.get("athlete") or report.get("player") or {}
            name = athlete.get("displayName") or athlete.get("fullName") or report.get("name")
            status_obj = report.get("status") or report.get("type") or {}
            status = (
                status_obj.get("name") or status_obj.get("description")
                if isinstance(status_obj, dict) else str(status_obj)
            )
            status_lower = str(status or "").lower()
            if not name or not any(token in status_lower for token in
                                   ("out", "doubt", "question", "day-to-day")):
                continue
            # Impact por defecto segun estado (ESPN no aporta estadisticas del jugador)
            _default_impact = {
                "out": 3.0, "suspended": 3.0, "injured reserve": 3.0,
                "doubtful": 2.0, "questionable": 1.0, "day-to-day": 0.5,
            }.get(status_lower, 0.0)
            report_date = str(report.get("date") or "")
            if report_date:
                try:
                    parsed_date = datetime.fromisoformat(report_date.replace("Z", "+00:00")).date()
                    if parsed_date < cutoff:
                        continue
                except (TypeError, ValueError):
                    pass
            team_abbr = _team_abbr(team)
            if not team_abbr:
                team_abbr = normalize_abbr(str(report.get("teamAbbreviation") or ""))
            if not team_abbr:
                continue
            records.append({
                "team_abbr": team_abbr,
                "player_name": str(name),
                "status": status_lower,
                "reason": str(report.get("shortComment") or report.get("longComment")
                              or report.get("comment") or ""),
                "impact_pts": _default_impact,
                "off_impact_pts": round(_default_impact * 0.72, 2),
                "def_impact_pts": round(_default_impact * 0.28, 2),
                "is_key_player": status_lower == "out",
                "player_context": {},
                "source": "espn",
            })
    return records


def fetch_game_injuries_espn(game_id: str) -> List[Dict[str, Any]]:
    """
    Fetch injuries for a specific game from ESPN summary endpoint.
    Endpoint: https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event={game_id}
    """
    url = f"{ESPN}/summary?event={game_id}"
    payload = fetch_json_backoff(url, timeout=10.0, source="espn-summary")
    if not payload:
        return []
    
    # The summary endpoint has injuries in a different structure
    records: List[Dict[str, Any]] = []
    header = payload.get("header") or {}
    competitions = header.get("competitions") or []
    for comp in competitions:
        competitors = comp.get("competitors") or []
        for team_data in competitors:
            team = team_data.get("team") or {}
            team_abbr = team.get("abbreviation")
            if not team_abbr:
                continue
            # Injuries are in the team data under "injuries"
            injuries = team_data.get("injuries") or []
            for report in injuries:
                if not isinstance(report, dict):
                    continue
                athlete = report.get("athlete") or {}
                name = athlete.get("displayName") or athlete.get("fullName") or report.get("name")
                status_obj = report.get("status") or report.get("type") or {}
                status = (
                    status_obj.get("name") or status_obj.get("description")
                    if isinstance(status_obj, dict) else str(status_obj)
                )
                status_lower = str(status or "").lower()
                if not name or not any(token in status_lower for token in
                                       ("out", "doubt", "question", "day-to-day")):
                    continue
                _default_impact = {
                    "out": 3.0, "suspended": 3.0, "injured reserve": 3.0,
                    "doubtful": 2.0, "questionable": 1.0, "day-to-day": 0.5,
                }.get(status_lower, 0.0)
                records.append({
                    "team_abbr": team_abbr,
                    "player_name": str(name),
                    "status": status_lower,
                    "reason": str(report.get("shortComment") or report.get("longComment")
                                  or report.get("comment") or ""),
                    "impact_pts": _default_impact,
                    "off_impact_pts": round(_default_impact * 0.48, 2),
                    "def_impact_pts": round(_default_impact * 0.52, 2),
                    "is_key_player": status_lower == "out",
                    "player_context": {},
                    "source": "espn-summary",
                })

    # Root-level injuries: payload["injuries"] = [{team: {abbreviation}, injuries: [...]}]
    # (ESPN often puts injuries here instead of under competitors)
    root_injuries = payload.get("injuries") or []
    for team_block in root_injuries:
        if not isinstance(team_block, dict):
            continue
        team = team_block.get("team") or {}
        team_abbr = team.get("abbreviation")
        if not team_abbr:
            continue
        for report in team_block.get("injuries") or []:
            if not isinstance(report, dict):
                continue
            athlete = report.get("athlete") or {}
            name = athlete.get("displayName") or athlete.get("fullName") or report.get("name")
            status_obj = report.get("status") or report.get("type") or {}
            status = (
                status_obj.get("name") or status_obj.get("description")
                if isinstance(status_obj, dict) else str(status_obj)
            )
            status_lower = str(status or "").lower()
            if not name or not any(token in status_lower for token in
                                   ("out", "doubt", "question", "day-to-day")):
                continue
            _default_impact = {
                "out": 3.0, "suspended": 3.0, "injured reserve": 3.0,
                "doubtful": 2.0, "questionable": 1.0, "day-to-day": 0.5,
            }.get(status_lower, 0.0)
            records.append({
                "team_abbr": team_abbr,
                "player_name": str(name),
                "status": status_lower,
                "reason": str(report.get("shortComment") or report.get("longComment")
                              or report.get("comment") or ""),
                "impact_pts": _default_impact,
                "off_impact_pts": round(_default_impact * 0.48, 2),
                "def_impact_pts": round(_default_impact * 0.52, 2),
                "is_key_player": status_lower == "out",
                "player_context": {},
                "source": "espn-summary-root",
            })
    return records


def _parse_confirmed_lineup(payload: Dict[str, Any], abbr: str) -> List[Dict[str, Any]]:
    payload = _as_dict(payload)
    boxscore = payload.get("boxscore") or {}
    players_blocks = boxscore.get("players") or []
    if isinstance(players_blocks, dict):
        players_blocks = list(players_blocks.values())
    result: List[Dict[str, Any]] = []
    for block in players_blocks:
        if not isinstance(block, dict):
            continue
        team = block.get("team") or {}
        block_abbr = _team_abbr(team)
        if block_abbr and block_abbr != abbr:
            continue
        for stats in block.get("statistics") or []:
            for athlete_row in stats.get("athletes") or []:
                athlete = athlete_row.get("athlete") or athlete_row
                name = athlete.get("displayName") or athlete.get("name")
                if not name:
                    continue
                result.append({
                    "name": str(name),
                    "jersey": str(athlete.get("jersey") or athlete_row.get("jersey") or ""),
                    "position": str(
                        (athlete.get("position") or {}).get("abbreviation")
                        if isinstance(athlete.get("position"), dict)
                        else athlete.get("positionAbbreviation")
                        or ""
                    ),
                    "starter": bool(athlete_row.get("starter")),
                    "status": "Confirmed",
                    "source": "espn",
                })
    return result


def _parse_roster_preview(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    payload = _as_dict(payload)
    players: List[Dict[str, Any]] = []
    athletes = payload.get("athletes") or []
    if isinstance(athletes, dict):
        athletes = list(athletes.values())
    for athlete in athletes:
        if not isinstance(athlete, dict):
            continue
        status_obj = athlete.get("status") or {}
        status_name = (
            status_obj.get("name") or status_obj.get("description")
            if isinstance(status_obj, dict) else str(status_obj)
        )
        if status_name and str(status_name).lower() not in ("active", "available", ""):
            continue
        position_obj = athlete.get("position") or {}
        position = (
            position_obj.get("abbreviation") or position_obj.get("name")
            if isinstance(position_obj, dict) else str(position_obj)
        )
        players.append({
            "name": str(athlete.get("displayName") or athlete.get("fullName") or ""),
            "jersey": str(athlete.get("jersey") or ""),
            "position": str(position or ""),
            "starter": False,
            "status": "Plantilla",
            "source": "espn-roster",
        })
    return [p for p in players if p["name"]][:16]


def _parse_espn_team_stats(payload: Dict[str, Any], abbr: str) -> Optional[Dict[str, Any]]:
    payload = _as_dict(payload)
    categories = (
        (payload.get("results") or {}).get("stats") or {}
    ).get("categories") or []
    values: Dict[str, float] = {}
    for category in categories:
        for item in category.get("stats") or []:
            name = str(item.get("name") or "")
            value = _number(item.get("value"))
            if value is not None:
                values[name] = value
    points = values.get("avgPoints")
    fga = values.get("avgFieldGoalsAttempted")
    fta = values.get("avgFreeThrowsAttempted")
    offensive_rebounds = values.get("avgOffensiveRebounds")
    turnovers = values.get("avgTurnovers")
    if points is None or fga is None or fta is None or offensive_rebounds is None or turnovers is None:
        return None
    possessions = fga + 0.44 * fta - offensive_rebounds + turnovers
    if possessions <= 0:
        return None
    
    # Calculate DRtg properly: opponent points per 100 possessions
    opp_points = values.get("avgPointsAllowed")
    opp_fga = values.get("avgOppFieldGoalsAttempted")
    opp_fta = values.get("avgOppFreeThrowsAttempted")
    opp_off_reb = values.get("avgOppOffensiveRebounds")
    opp_turnovers = values.get("avgOppTurnovers")
    
    # Calculate opponent possessions if we have the data
    opp_possessions = None
    if opp_fga is not None and opp_fta is not None and opp_off_reb is not None and opp_turnovers is not None:
        opp_possessions = opp_fga + 0.44 * opp_fta - opp_off_reb + opp_turnovers
    
    row: Dict[str, Any] = {
        "team_abbr": abbr,
        "as_of_date": local_today().isoformat(),
        "season": str((payload.get("season") or {}).get("displayName") or ""),
        "gp": _as_int(values.get("gamesPlayed")) or 0,
        "pts_pg": points,
        "pace": possessions,
        "ortg": points * 100.0 / possessions,
        "source": "espn-public",
        "ff_opp_estimated": 1,
    }
    team_payload = payload.get("team") or {}
    record_summary = str(team_payload.get("recordSummary") or "")
    if "-" in record_summary:
        wins_text, losses_text = record_summary.split("-", 1)
        wins = _as_int(wins_text)
        losses = _as_int(losses_text)
        if wins is not None:
            row["wins"] = wins
        if losses is not None:
            row["losses"] = losses
    made = values.get("avgFieldGoalsMade")
    three_made = values.get("avgThreePointFieldGoalsMade")
    if made is not None and three_made is not None and fga:
        row["efg_pct"] = 100.0 * (made + 0.5 * three_made) / fga
    if fga:
        row["ft_rate"] = 100.0 * fta / fga
        # 3PAr propio: clave real del payload (avgThreePointFieldGoalsAttempted).
        # OJO: este endpoint NO trae stats rivales (sin avgOpp* ni
        # avgPointsAllowed en el payload): opp_* quedan a None -> fallback
        # de liga en el modelo, marcado con ff_opp_estimated=1.
        fg3a_avg = values.get("avgThreePointFieldGoalsAttempted")
        if fg3a_avg is not None:
            row["threep_ar"] = 100.0 * fg3a_avg / fga
    if possessions:
        row["tov_pct"] = 100.0 * turnovers / possessions
    
    # Calculate DRtg properly
    if opp_points is not None and opp_possessions is not None and opp_possessions > 0:
        row["drtg"] = opp_points * 100.0 / opp_possessions
    elif opp_points is not None:
        # Fallback: use our calculated possessions as approximation
        row["drtg"] = opp_points * 100.0 / possessions
    else:
        # Last resort: estimate from net rating if available
        # Use league average DRtg as fallback
        pass  # Let model_engine defaults handle it
    
    return row


# Normalización de siglas NBA CDN -> abreviatura estándar
_NBA_ABBR = {"GS": "GSW", "NO": "NOP", "SA": "SAS", "UTAH": "UTA", "PHO": "PHX", "WSH": "WAS"}


def _norm_abbr(a: str) -> str:
    a = str(a or "").strip().upper()
    return _NBA_ABBR.get(a, a)


class LiveConnector:
    """Detalles en vivo (ESPN summary, con Referer/headers limpios y fallback).
    Devuelve solo contexto (cuarto/reloj, líderes, última jugada, box) — NO mercados."""

    def __init__(self, timeout: float = 8.0):
        self.timeout = timeout

    def _get(self, url: str) -> Optional[Dict[str, Any]]:
        return fetch_json_backoff(
            url,
            headers={"Referer": "https://www.espn.com/", "Accept": "application/json"},
            timeout=self.timeout, max_attempts=2, source="espn_summary",
        )

    def summary(self, espn_id: str) -> Dict[str, Any]:
        """Resumen en vivo desde ESPN (box/líderes/jugadas/estado)."""
        data = self._get(
            "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/"
            "summary?event=%s" % espn_id
        )
        if not isinstance(data, dict):
            return {}
        out: Dict[str, Any] = {"leaders": [], "plays": [], "box": [], "status": {}, "teams": [], "linescores": {}, "team_totals": [], "players_raw": []}
        header = data.get("header", {}) if isinstance(data.get("header"), dict) else {}
        comps = (header.get("competitions") or [{}])[0] if header else {}
        st = comps.get("status", {}) if isinstance(comps, dict) else {}
        out["status"] = {
            "period": st.get("period"), "clock": st.get("displayClock"),
            "type": (st.get("type") or {}).get("description"),
        }
        # Competidores: siglas, marcador y parciales por cuarto
        for comp in (comps.get("competitors") or []):
            if not isinstance(comp, dict):
                continue
            team = comp.get("team") or {}
            out["teams"].append({
                "abbr": team.get("abbreviation") or team.get("shortDisplayName"),
                "name": team.get("displayName"),
                "score": comp.get("score"),
                "homeAway": comp.get("homeAway"),
            })
            ls = comp.get("linescores") or []
            out["linescores"].setdefault(comp.get("homeAway") or "", [])
            out["linescores"][comp.get("homeAway") or ""] = [
                (x.get("value") if isinstance(x, dict) and x.get("value") is not None
                 else (x.get("displayValue") if isinstance(x, dict) else x)) for x in ls
            ]
        # Líderes por equipo (display, no apuestas)
        for team in (data.get("boxscore", {}) or {}).get("players", []) or []:
            stats = (team.get("statistics") or [{}])[0]
            names = stats.get("names") or []
            keys = stats.get("keys") or []
            rows = stats.get("athletes") or []
            leaders = {}
            for i, k in enumerate(keys):
                if k in ("points", "rebounds", "assists"):
                    best = None
                    for a in rows:
                        vals = a.get("stats") or []
                        if i < len(vals):
                            try:
                                v = float(vals[i])
                            except (TypeError, ValueError):
                                continue
                            if best is None or v > best[0]:
                                best = (v, a.get("athlete", {}).get("displayName"))
                    if best:
                        leaders[k] = {"player": best[1], "value": best[0]}
            out["leaders"].append({"team": team.get("team", {}).get("abbreviation"), "leaders": leaders})
        # Box score en vivo (display, no apuestas)
        for team in (data.get("boxscore", {}) or {}).get("players", []) or []:
            stats = (team.get("statistics") or [{}])[0]
            keys = stats.get("keys") or []
            idx = {k: i for i, k in enumerate(keys)}
            players = []
            for a in (stats.get("athletes") or []):
                vals = a.get("stats") or []
                def gv(k):
                    i = idx.get(k)
                    if i is None or i >= len(vals):
                        return None
                    try:
                        return float(vals[i])
                    except (TypeError, ValueError):
                        return vals[i]
                ath = a.get("athlete") or {}
                players.append({
                    "name": ath.get("displayName"), "onCourt": bool(ath.get("onCourt")),
                    "min": gv("minutes"), "pts": gv("points"), "reb": gv("rebounds"),
                    "ast": gv("assists"), "fg": gv("fieldGoalsMadeFieldGoalAttempts"),
                    "pf": gv("foulsPersonal"), "pm": gv("plusMinusPoints"),
                })
            out["box"].append({"team": team.get("team", {}).get("abbreviation"), "players": players})
        # Totales de equipo (misma forma que se guarda en boxscore_json):
        # boxscore.teams[].statistics[] con name/displayValue reales de ESPN.
        for block in (data.get("boxscore", {}) or {}).get("teams", []) or []:
            if not isinstance(block, dict):
                continue
            team_obj = block.get("team") or {}
            stats_list = []
            for item in block.get("statistics") or []:
                if isinstance(item, dict) and item.get("name") is not None:
                    stats_list.append({"name": item.get("name"), "displayValue": item.get("displayValue")})
            if stats_list:
                out["team_totals"].append({
                    "team": {"abbreviation": team_obj.get("abbreviation")},
                    "statistics": stats_list,
                })
        # Bloque players CRUDO tal cual viene en el summary (misma forma que
        # ya existe en boxscore_json historicos): lo consume el parser de
        # uso por jugador de Fase 3 sin rehacer el fetch.
        _raw_players = (data.get("boxscore", {}) or {}).get("players") or []
        if _raw_players:
            out["players_raw"] = _raw_players
        # Jugadas recientes
        for p in (data.get("plays") or [])[:12]:
            out["plays"].append({
                "text": p.get("text"), "clock": p.get("clock", {}).get("displayValue")
                if isinstance(p.get("clock"), dict) else p.get("clock"),
                "period": p.get("period", {}).get("number") if isinstance(p.get("period"), dict) else p.get("period"),
                "score": p.get("score"),
            })
        return out


# ============================================================================
# NHL (hockey) — conector ESPN secuencial, mismo patrón que NBA:
# headers estándar, circuit breaker ante 401/403 sin reintentos abusivos
# (fetch_json_backoff), pausa mínima entre peticiones y normalización
# segura de respuestas nulas/malformadas (_as_dict en cada parser).
# ============================================================================

def _nhl_paced_json(url: str, source: str = "nhl", ttl_key: str = "schedule_near") -> Any:
    """GET JSON secuencial con pausa mínima 0.35s entre peticiones.

    Devuelve None ante cualquier fallo (401/403 controlado por
    fetch_json_backoff); nunca lanza por red."""
    global _nhl_last_request
    with _NHL_PACE_LOCK:
        delay = 0.35 - (time.monotonic() - _nhl_last_request)
        if delay > 0:
            time.sleep(delay)
        _nhl_last_request = time.monotonic()
    return fetch_json_backoff(url, source=source)


def _nhl_abbr(team: Dict[str, Any]) -> str:
    """Sigla NHL tal cual la publica ESPN (TB, SJ, LA, UTA...), sin alias NBA.

    El endpoint de equipos lista a Utah como "UTAH"; se canonicaliza a
    la sigla usada en scoreboard ("UTA")."""
    if not isinstance(team, dict):
        return ""
    raw = team.get("abbreviation") or team.get("shortDisplayName") or ""
    abbr = str(raw).strip().upper()
    return {"UTAH": "UTA", "UTH": "UTA"}.get(abbr, abbr)


def _parse_nhl_event(event: Dict[str, Any], scheduled_date: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Evento ESPN hockey -> (game, market_lines). Odds con el parser común
    (mismo shape de ofertas); el spread ESPN es la Puck Line (-1.5/+1.5)."""
    event = _as_dict(event)
    competition = (event.get("competitions") or [{}])[0] if event.get("competitions") else {}
    competition = _as_dict(competition)
    competitors = competition.get("competitors") or []
    by_home = {str(c.get("homeAway")): c for c in competitors if isinstance(c, dict)}
    home = by_home.get("home", {})
    away = by_home.get("away", {})
    home_team = (home.get("team") or {}) if isinstance(home, dict) else {}
    away_team = (away.get("team") or {}) if isinstance(away, dict) else {}
    home_abbr = _nhl_abbr(home_team)
    away_abbr = _nhl_abbr(away_team)
    status_obj = ((event.get("status") or {}).get("type") or {})

    def _score_value(comp: Dict[str, Any]) -> Optional[int]:
        raw = comp.get("score") if isinstance(comp, dict) else None
        if isinstance(raw, dict):
            return _as_int(raw.get("value")) if raw.get("value") is not None else _as_int(raw.get("displayValue"))
        return _as_int(raw)

    _home_score_pre = _score_value(home)
    _away_score_pre = _score_value(away)
    status = _state(_as_dict(status_obj))
    if not (isinstance(status_obj, dict) and status_obj.get("state")):
        # Schedule ESPN: sin status; inferir por marcador + hora del juego.
        _inst_pre = parse_instant_utc(event.get("date"))
        if _home_score_pre is not None and _away_score_pre is not None and _inst_pre is not None:
            from datetime import datetime as _dt, timezone as _tz

            _now = _dt.now(_tz.utc)
            if _inst_pre < _now - timedelta(hours=3):
                status = "Final"
                status_obj = {"state": "post", "shortDetail": "Final"}
            elif _inst_pre <= _now:
                status = "In Progress"
                status_obj = {"state": "in", "shortDetail": "En juego"}
            else:
                status = "Scheduled"
                status_obj = {"state": "pre", "shortDetail": "Programado"}
    event_id = str(event.get("id") or "")
    _instant_utc = parse_instant_utc(event.get("date"))
    _local_date = local_date_of(_instant_utc)
    _game_date_local = _local_date.isoformat() if _local_date else scheduled_date
    game = {
        "game_id": event_id,
        "source_game_id": event_id,
        "sport": "NHL",
        "game_date": _game_date_local,
        "game_date_local": _game_date_local,
        "start_time": local_naive_iso(_instant_utc) or _iso_local_datetime(event.get("date")),
        "start_time_utc": _instant_utc.strftime("%Y-%m-%dT%H:%M:%SZ") if _instant_utc else None,
        "season": str((event.get("season") or {}).get("year") or "") if isinstance(event.get("season"), dict) else "",
        "home_abbr": home_abbr,
        "away_abbr": away_abbr,
        "home_team_id": home_team.get("id"),
        "away_team_id": away_team.get("id"),
        "home_name": home_team.get("displayName") or home_team.get("shortDisplayName") or home_abbr,
        "away_name": away_team.get("displayName") or away_team.get("shortDisplayName") or away_abbr,
        "status": status,
        "status_state": str(status_obj.get("state") or "") if isinstance(status_obj, dict) else "",
        "status_detail": str(status_obj.get("shortDetail") or status_obj.get("detail") or status) if isinstance(status_obj, dict) else status,
        "home_score": _home_score_pre,
        "away_score": _away_score_pre,
        "period": _as_int((event.get("status") or {}).get("period")) if isinstance(event.get("status"), dict) else None,
        "clock": str((event.get("status") or {}).get("displayClock")) if isinstance(event.get("status"), dict) and (event.get("status") or {}).get("displayClock") is not None else None,
        "venue": (competition.get("venue") or {}).get("fullName") if isinstance(competition.get("venue"), dict) else None,
        "source": "espn-nhl",
    }
    # Live v1.4: tiros (saves del rival + goles propios), líneas por
    # periodo y portero probable/confirmado desde probables del scoreboard.
    def _comp_stat(comp: Dict[str, Any], stat_name: str) -> Optional[float]:
        for item in (comp.get("statistics") or []):
            if isinstance(item, dict) and str(item.get("name") or "") == stat_name:
                return _number(item.get("displayValue") or item.get("value"))
        return None

    def _goalie_from_probables(comp: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        for prob in (comp.get("probables") or []):
            if not isinstance(prob, dict):
                continue
            athlete = prob.get("athlete") if isinstance(prob.get("athlete"), dict) else {}
            if not athlete:
                continue
            st = prob.get("status") if isinstance(prob.get("status"), dict) else {}
            confirmed = str(st.get("type") or st.get("name") or "").lower() == "confirmed"
            return {
                "name": str(athlete.get("displayName") or athlete.get("fullName") or ""),
                "position": "G",
                "starter": True,
                "confirmed": confirmed,
                "save_pct": None,
                "source": "scoreboard-probables",
            }
        return None

    game["linescores_home"] = [
        _as_int(ls.get("value")) for ls in (home.get("linescores") or []) if isinstance(ls, dict)
    ] if isinstance(home, dict) else []
    game["linescores_away"] = [
        _as_int(ls.get("value")) for ls in (away.get("linescores") or []) if isinstance(ls, dict)
    ] if isinstance(away, dict) else []
    _saves_home = _comp_stat(home, "saves") if isinstance(home, dict) else None
    _saves_away = _comp_stat(away, "saves") if isinstance(away, dict) else None
    game["saves_home"] = _as_int(_saves_home)
    game["saves_away"] = _as_int(_saves_away)
    game["shots_home"] = (
        _as_int(_saves_away + game["home_score"])
        if (_saves_away is not None and game["home_score"] is not None) else None
    )
    game["shots_away"] = (
        _as_int(_saves_home + game["away_score"])
        if (_saves_home is not None and game["away_score"] is not None) else None
    )
    game["goalies"] = {
        "home": _goalie_from_probables(home) if isinstance(home, dict) else None,
        "away": _goalie_from_probables(away) if isinstance(away, dict) else None,
    }
    return game, _parse_espn_odds(event, home_abbr, away_abbr)


def _parse_nhl_team_stats(payload: Any, abbr: str) -> Optional[Dict[str, Any]]:
    """Estadísticas ESPN NHL -> goles favor/en contra por partido y save%.

    Categorías reales verificadas: general(games,wins,losses),
    offensive(goals,...), defensive(avgGoalsAgainst, savePct, ...)."""
    payload = _as_dict(payload)
    categories = (((payload.get("results") or {}).get("stats") or {}).get("categories") or []) \
        if isinstance(payload.get("results"), dict) else []
    values: Dict[str, float] = {}
    for category in categories:
        if not isinstance(category, dict):
            continue
        for item in (category.get("stats") or []):
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "")
            value = _number(item.get("value"))
            if value is None:
                value = _number(item.get("displayValue"))
            if name and value is not None:
                values[name] = value
    gp = _as_int(values.get("games")) or 0
    if gp <= 0:
        return None
    goals_for = values.get("goals")
    gf_pg = (goals_for / gp) if goals_for is not None else (
        values.get("avgGoalsFor") or values.get("goalsForPerGame"))
    goals_against = values.get("goalsAgainst")
    ga_pg = values.get("avgGoalsAgainst")
    if ga_pg is None and goals_against is not None:
        ga_pg = goals_against / gp
    if gf_pg is None and ga_pg is None:
        return None
    save_pct = values.get("savePct") or values.get("savePercentage")
    if save_pct is not None and save_pct > 1.5:  # viene como porcentaje (90.5)
        save_pct = save_pct / 100.0
    def _pct(key: str) -> Optional[float]:
        v = values.get(key)
        if v is None:
            return None
        return v / 100.0 if v > 1.5 else v

    def _per_game(key: str) -> Optional[float]:
        v = values.get(key)
        return (v / gp) if v is not None else None

    shots = values.get("shotsTotal")
    return {
        "team_abbr": abbr,
        "as_of_date": tz_local_today().isoformat(),
        "season": str((payload.get("season") or {}).get("displayName") or "") if isinstance(payload.get("season"), dict) else "",
        "gp": gp,
        "wins": _as_int(values.get("wins")),
        "losses": _as_int(values.get("losses")),
        "otl": _as_int(values.get("overtimeLosses")),
        "goals_for_total": _as_int(values.get("goals")),
        "goals_against_total": _as_int(values.get("goalsAgainst")),
        "goals_for_pg": gf_pg,
        "goals_against_pg": ga_pg,
        "save_pct": save_pct,
        "shots_for_pg": (shots / gp) if shots is not None else None,
        # Avanzadas base ESPN (bloqueos/PP% no los expone el endpoint de
        # temporada: el motor deriva proxies y los marca como tal).
        "sog_pg": _per_game("shotsTotal"),
        "shots_against_pg": _per_game("shotsAgainst"),
        "blocked_pg": _per_game("blockedShots"),
        "saves_pg": _per_game("saves"),
        "shooting_pct": _pct("shootingPct"),
        "pp_goals_pg": _per_game("powerPlayGoals"),
        "pim_pg": _per_game("penaltyMinutes"),
        "faceoff_pct": _pct("faceoffPercent"),
        "ot_losses_pg": _per_game("overtimeLosses"),
        "metrics_source": "proxy",
        "source": "espn-nhl",
    }


def _nhl_goalie_from_row(athlete_row: Dict[str, Any], keys: List[str]) -> Dict[str, Any]:
    athlete = athlete_row.get("athlete") if isinstance(athlete_row.get("athlete"), dict) else athlete_row
    stats = athlete_row.get("stats") or []
    by_key: Dict[str, Any] = {}
    for i, key in enumerate(keys or []):
        if i < len(stats):
            by_key[str(key)] = stats[i]

    def _pick(*names: str) -> Optional[float]:
        for name in names:
            for key in by_key:
                if str(key).lower() == name.lower():
                    return _number(by_key[key])
        return None

    starter = athlete_row.get("starter")
    if starter is None and isinstance(athlete, dict):
        starter = athlete.get("starter")
    save_pct = _pick("savePct", "savePercentage", "svPct")
    if save_pct is not None and save_pct > 1.5:
        save_pct = save_pct / 100.0
    return {
        "name": str(athlete.get("displayName") or athlete.get("fullName") or athlete.get("name") or ""),
        "position": str(((athlete.get("position") or {}).get("abbreviation") or "") if isinstance(athlete.get("position"), dict) else ""),
        "starter": bool(starter),
        "confirmed": bool(starter),
        "save_pct": save_pct,
        "saves": _pick("saves", "totalSaves"),
        "shots_against": _pick("shotsAgainst", "shotsFaced", "sa"),
        "minutes": _pick("minutesPlayed", "timeOnIce", "minutes"),
    }


def _parse_nhl_goalies(payload: Any, home_abbr: str, away_abbr: str) -> Dict[str, Optional[Dict[str, Any]]]:
    """Portero titular/probable por equipo desde el summary ESPN.

    Fuentes en orden: clave raíz `goalies`, boxscore.players con atleta
    en posición G. Sin fuente -> None (fallback: último portero conocido
    en BD, a cargo del llamador)."""
    payload = _as_dict(payload)
    result: Dict[str, Optional[Dict[str, Any]]] = {"home": None, "away": None}
    side_by_abbr = {home_abbr: "home", away_abbr: "away"}

    raw_goalies = payload.get("goalies")
    if isinstance(raw_goalies, dict):
        # Forma real ESPN NHL: {"homeTeam": {"athletes": [...]}, "awayTeam": {...}}
        # pre-partido lista porteros probables (primero = favorito a titular).
        for side, block_key in (("home", "homeTeam"), ("away", "awayTeam")):
            block = raw_goalies.get(block_key)
            if not isinstance(block, dict):
                continue
            athletes = [a for a in (block.get("athletes") or []) if isinstance(a, dict)]
            if not athletes:
                continue
            athlete = athletes[0]
            confirmed = bool(
                athlete.get("starter") or athlete.get("confirmed")
                or str(athlete.get("status") or "").lower() in ("starter", "confirmed")
            )
            result[side] = {
                "name": str(athlete.get("displayName") or athlete.get("fullName") or ""),
                "position": "G",
                "starter": confirmed,
                "confirmed": confirmed,
                "save_pct": _number(athlete.get("savePct") or athlete.get("savePercentage")),
                "saves": None, "shots_against": None, "minutes": None,
                "probable_only": len(athletes) > 1 or not confirmed,
            }
        if result["home"] or result["away"]:
            return result
    if isinstance(raw_goalies, list):
        for entry in raw_goalies:
            if not isinstance(entry, dict):
                continue
            team = entry.get("team") if isinstance(entry.get("team"), dict) else {}
            side = side_by_abbr.get(_nhl_abbr(team)) or (str(entry.get("homeAway") or "").lower() if entry.get("homeAway") in ("home", "away") else None)
            if side and result.get(side) is None:
                athlete = entry.get("athlete") if isinstance(entry.get("athlete"), dict) else entry
                result[side] = {
                    "name": str(athlete.get("displayName") or entry.get("displayName") or ""),
                    "position": "G",
                    "starter": bool(entry.get("starter")),
                    "confirmed": bool(entry.get("starter")),
                    "save_pct": _number(entry.get("savePct") or entry.get("savePercentage")),
                    "saves": _number(entry.get("saves")),
                    "shots_against": _number(entry.get("shotsAgainst")),
                    "minutes": _number(entry.get("minutesPlayed") or entry.get("minutes")),
                }
        if result["home"] or result["away"]:
            return result

    boxscore = payload.get("boxscore") if isinstance(payload.get("boxscore"), dict) else {}
    candidates: Dict[str, List[Dict[str, Any]]] = {"home": [], "away": []}
    for block in (boxscore.get("players") or []):
        if not isinstance(block, dict):
            continue
        side = side_by_abbr.get(_nhl_abbr(block.get("team") or {}))
        if side is None:
            continue
        for stat_block in (block.get("statistics") or []):
            if not isinstance(stat_block, dict):
                continue
            block_name = str(stat_block.get("name") or "").lower()
            keys = [str(k) for k in (stat_block.get("keys") or [])]
            for athlete_row in (stat_block.get("athletes") or []):
                if not isinstance(athlete_row, dict):
                    continue
                goalie = _nhl_goalie_from_row(athlete_row, keys)
                if goalie["position"] == "G" or "goal" in block_name:
                    goalie["position"] = "G"
                    candidates[side].append(goalie)
    for side, rows in candidates.items():
        if not rows:
            continue
        starters = [r for r in rows if r.get("starter")]
        pool = starters or rows
        result[side] = max(
            pool,
            key=lambda r: (r.get("minutes") or 0.0, r.get("saves") or 0.0),
        )
    return result


NHL_TEAM_ABBR_BY_NAME: Dict[str, str] = {
    "Anaheim Ducks": "ANA", "Boston Bruins": "BOS", "Buffalo Sabres": "BUF",
    "Calgary Flames": "CGY", "Carolina Hurricanes": "CAR", "Chicago Blackhawks": "CHI",
    "Colorado Avalanche": "COL", "Columbus Blue Jackets": "CBJ", "Dallas Stars": "DAL",
    "Detroit Red Wings": "DET", "Edmonton Oilers": "EDM", "Florida Panthers": "FLA",
    "Los Angeles Kings": "LA", "Minnesota Wild": "MIN", "Montreal Canadiens": "MTL",
    "Nashville Predators": "NSH", "New Jersey Devils": "NJ", "New York Islanders": "NYI",
    "New York Rangers": "NYR", "Ottawa Senators": "OTT", "Philadelphia Flyers": "PHI",
    "Pittsburgh Penguins": "PIT", "San Jose Sharks": "SJ", "Seattle Kraken": "SEA",
    "St. Louis Blues": "STL", "Tampa Bay Lightning": "TB", "Toronto Maple Leafs": "TOR",
    "Utah Mammoth": "UTA", "Utah Hockey Club": "UTA", "Utah HC": "UTA",
    "Vegas Golden Knights": "VGK", "Washington Capitals": "WSH", "Winnipeg Jets": "WPG",
}


def _parse_nhl_injuries(payload: Any) -> List[Dict[str, Any]]:
    """Bajas NHL desde el endpoint ESPN real.

    Shape verificada: payload["injuries"] = bloques por equipo
    {id, displayName, injuries:[{status, athlete{displayName,
    position{abbreviation}, team?}}]} — sin sigla de equipo en el
    bloque, así que la sigla sale de athlete.team o del mapa por
    nombre. Si el shape viniera tipo NBA (teams con abbreviation),
    se delega en el parser común y se enriquece la posición."""
    payload = _as_dict(payload)
    raw = payload.get("injuries") or []
    records: List[Dict[str, Any]] = []
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            team_name = str(item.get("displayName") or item.get("name") or "")
            reports = item.get("injuries")
            if not isinstance(reports, list):
                continue
            for report in reports:
                if not isinstance(report, dict):
                    continue
                athlete = report.get("athlete") if isinstance(report.get("athlete"), dict) else report
                name = str(athlete.get("displayName") or athlete.get("fullName") or "")
                if not name:
                    continue
                ath_team = athlete.get("team") if isinstance(athlete.get("team"), dict) else {}
                abbr = _nhl_abbr(ath_team) or NHL_TEAM_ABBR_BY_NAME.get(team_name, "")
                pos_obj = athlete.get("position") if isinstance(athlete.get("position"), dict) else {}
                pos = str(pos_obj.get("abbreviation") or "")
                records.append({
                    "team_abbr": abbr,
                    "player_name": name,
                    "status": str(report.get("status") or athlete.get("status") or ""),
                    "position": pos,
                    "is_goalie": pos.upper() == "G",
                })
    if records:
        return records
    # Fallback shape NBA (teams[].injuries con abbreviation).
    legacy = _parse_injuries(payload)
    for rec in legacy:
        rec.setdefault("position", "")
        rec["is_goalie"] = str(rec.get("position") or "").upper() == "G"
    return legacy


NHL_CONFERENCE_DIVISION: Dict[str, Tuple[str, str]] = {
    "BOS": ("Eastern", "Atlantic"), "BUF": ("Eastern", "Atlantic"),
    "DET": ("Eastern", "Atlantic"), "FLA": ("Eastern", "Atlantic"),
    "MTL": ("Eastern", "Atlantic"), "OTT": ("Eastern", "Atlantic"),
    "TB": ("Eastern", "Atlantic"), "TOR": ("Eastern", "Atlantic"),
    "CAR": ("Eastern", "Metropolitan"), "CBJ": ("Eastern", "Metropolitan"),
    "NJ": ("Eastern", "Metropolitan"), "NYI": ("Eastern", "Metropolitan"),
    "NYR": ("Eastern", "Metropolitan"), "PHI": ("Eastern", "Metropolitan"),
    "PIT": ("Eastern", "Metropolitan"), "WSH": ("Eastern", "Metropolitan"),
    "CHI": ("Western", "Central"), "COL": ("Western", "Central"),
    "DAL": ("Western", "Central"), "MIN": ("Western", "Central"),
    "NSH": ("Western", "Central"), "STL": ("Western", "Central"),
    "UTA": ("Western", "Central"), "WPG": ("Western", "Central"),
    "ANA": ("Western", "Pacific"), "CGY": ("Western", "Pacific"),
    "EDM": ("Western", "Pacific"), "LA": ("Western", "Pacific"),
    "SJ": ("Western", "Pacific"), "SEA": ("Western", "Pacific"),
    "VAN": ("Western", "Pacific"), "VGK": ("Western", "Pacific"),
}


def _nhl_season_for(day) -> int:
    """Año de término de temporada NHL para una fecha (ago→año siguiente)."""
    try:
        return day.year + 1 if day.month >= 8 else day.year
    except AttributeError:
        return 2027


def _parse_nhl_standings_payload(payload: Any) -> List[Dict[str, Any]]:
    """Parser tolerante de standings ESPN (site.web children/entries).

    Hoy ese endpoint devuelve children vacíos para hockey; si en el
    futuro trae entradas, se mapean stats por nombre. Sin entradas -> []."""
    payload = _as_dict(payload)
    rows: List[Dict[str, Any]] = []

    def _walk(node: Any, conf: str, div: str) -> None:
        if isinstance(node, dict):
            entries = ((node.get("standings") or {}).get("entries") if isinstance(node.get("standings"), dict) else None) \
                or node.get("entries")
            if isinstance(entries, list):
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    team = entry.get("team") if isinstance(entry.get("team"), dict) else {}
                    abbr = _nhl_abbr(team)
                    if not abbr:
                        continue
                    vals: Dict[str, float] = {}
                    for item in (entry.get("stats") or []):
                        if isinstance(item, dict) and item.get("name"):
                            v = _number(item.get("value"))
                            if v is None:
                                v = _number(item.get("displayValue"))
                            if v is not None:
                                vals[str(item["name"])] = v
                    c_conf, c_div = NHL_CONFERENCE_DIVISION.get(abbr, (conf, div))
                    rows.append({
                        "team_abbr": abbr,
                        "team_name": str(team.get("displayName") or abbr),
                        "conference": c_conf, "division": c_div,
                        "gp": _as_int(vals.get("gamesPlayed") or vals.get("games")),
                        "wins": _as_int(vals.get("wins")),
                        "losses": _as_int(vals.get("losses")),
                        "otl": _as_int(vals.get("overtimeLosses") or vals.get("otl")),
                        "pts": _as_int(vals.get("points")),
                        "gf": _as_int(vals.get("goalsFor")),
                        "ga": _as_int(vals.get("goalsAgainst")),
                        "pp_pct": None, "pk_pct": None, "streak": None,
                    })
                return
            node_name = str(node.get("name") or node.get("abbreviation") or "")
            next_conf, next_div = conf, div
            if node_name in ("Eastern", "Western"):
                next_conf = node_name
            elif node_name in ("Atlantic", "Metropolitan", "Central", "Pacific"):
                next_div = node_name
            for child in (node.get("children") or []):
                _walk(child, next_conf, next_div)
        elif isinstance(node, list):
            for child in node:
                _walk(child, conf, div)

    _walk(payload, "", "")
    return rows


def _build_nhl_standings_rows(stats_rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Standings desde team stats (fallback): PTS=2W+OTL, grupos y playoff."""
    rows: List[Dict[str, Any]] = []
    for s in stats_rows or []:
        abbr = str(s.get("team_abbr") or "")
        if not abbr:
            continue
        conf, div = NHL_CONFERENCE_DIVISION.get(abbr, ("NHL", "NHL"))
        gp = _as_int(s.get("gp")) or 0
        gf = s.get("goals_for_total")
        if gf is None and s.get("goals_for_pg") is not None and gp:
            gf = round(float(s["goals_for_pg"]) * gp)
        ga = s.get("goals_against_total")
        if ga is None and s.get("goals_against_pg") is not None and gp:
            ga = round(float(s["goals_against_pg"]) * gp)
        wins = _as_int(s.get("wins")) or 0
        otl = _as_int(s.get("otl")) or 0
        rows.append({
            "team_abbr": abbr, "team_name": abbr,
            "conference": conf, "division": div,
            "gp": gp, "wins": wins, "losses": _as_int(s.get("losses")),
            "otl": otl, "pts": 2 * wins + otl,
            "gf": _as_int(gf) if gf is not None else None,
            "ga": _as_int(ga) if ga is not None else None,
            "pp_pct": None, "pk_pct": None, "streak": None,
        })
    by_conf: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        by_conf.setdefault(r["conference"], []).append(r)
    for conf_rows in by_conf.values():
        conf_rows.sort(key=lambda r: (-(r["pts"] or 0), -(r["wins"] or 0), -(r["gf"] or 0)))
        for i, r in enumerate(conf_rows, start=1):
            r["conf_rank"] = i
            r["playoff"] = i <= 8
        by_div: Dict[str, List[Dict[str, Any]]] = {}
        for r in conf_rows:
            by_div.setdefault(r["division"], []).append(r)
        for div_rows in by_div.values():
            div_rows.sort(key=lambda r: (-(r["pts"] or 0), -(r["wins"] or 0)))
            for i, r in enumerate(div_rows, start=1):
                r["div_rank"] = i
    return rows


class NHLConnector:
    """Conector ESPN NHL secuencial con caché TTL en memoria.

    Ningún método lanza por red: ante 401/403/fallo devuelve listas/dicts
    vacíos o None (fallo controlado). La escritura en BD es opcional y
    solo ocurre en sync_date cuando el llamador pasa una conexión nhl_db
    escribible (nunca en modo READ_ONLY)."""

    def __init__(self):
        self._cache: Dict[str, Tuple[Any, float]] = {}

    def _get(self, url: str, ttl_sec: int = 300) -> Any:
        hit = self._cache.get(url)
        if hit is not None and time.monotonic() < hit[1]:
            return hit[0]
        data = _nhl_paced_json(url)
        if data is not None:
            self._cache[url] = (data, time.monotonic() + ttl_sec)
        return data

    def fetch_scoreboard(self, day: str) -> List[Tuple[Dict[str, Any], List[Dict[str, Any]]]]:
        """Juegos de una fecha LOCAL (MAVERICKS_TZ).

        ESPN agrupa por fecha US; se consultan el día local y el anterior
        (secuencial, cacheado) y se filtra por game_date_local para que
        un 2026-12-16T00:00Z caiga en 2026-12-15 en Caracas."""
        try:
            _day_date = date.fromisoformat(day)
        except ValueError:
            return []
        out: List[Tuple[Dict[str, Any], List[Dict[str, Any]]]] = []
        seen: set = set()
        for offset in (1, 0):
            espn_day = (_day_date - timedelta(days=offset)).strftime("%Y%m%d")
            url = f"{NHL_ESPN}/scoreboard?{urlencode({'dates': espn_day})}"
            payload = _as_dict(self._get(url, ttl_sec=60))
            events = payload.get("events") or []
            if not isinstance(events, list):
                continue
            for event in events:
                if not isinstance(event, dict):
                    continue
                try:
                    game, lines = _parse_nhl_event(event, day)
                except Exception as exc:
                    LOG.debug("Evento NHL no parseable (%s): %s", day, exc)
                    continue
                gid = game.get("game_id")
                if not gid or gid in seen:
                    continue
                if game.get("game_date_local") != day:
                    continue
                seen.add(gid)
                if game.get("home_abbr") and game.get("away_abbr"):
                    out.append((game, lines))
        out.sort(key=lambda gl: str(gl[0].get("start_time_utc") or gl[0].get("start_time") or ""))
        return out

    def fetch_team_stats(self, espn_id: Any, abbr: str) -> Optional[Dict[str, Any]]:
        if espn_id in (None, ""):
            return None
        payload = self._get(f"{NHL_ESPN}/teams/{espn_id}/statistics", ttl_sec=3600)
        return _parse_nhl_team_stats(payload, abbr)

    def fetch_injuries(self) -> List[Dict[str, Any]]:
        payload = self._get(f"{NHL_ESPN}/injuries", ttl_sec=600)
        return _parse_nhl_injuries(payload)

    def fetch_goalies(self, game_id: str) -> Dict[str, Optional[Dict[str, Any]]]:
        payload = self._get(f"{NHL_ESPN}/summary?event={game_id}", ttl_sec=300)
        return _parse_nhl_goalies(payload, "", "")

    def fetch_goalies_for_game(self, game: Dict[str, Any]) -> Dict[str, Optional[Dict[str, Any]]]:
        payload = self._get(f"{NHL_ESPN}/summary?event={game.get('game_id')}", ttl_sec=300)
        return _parse_nhl_goalies(
            payload,
            str(game.get("home_abbr") or ""),
            str(game.get("away_abbr") or ""),
        )

    def fetch_teams(self) -> Dict[str, str]:
        """Mapa sigla NHL -> espn_id desde el endpoint de equipos (cacheado)."""
        payload = _as_dict(self._get(f"{NHL_ESPN}/teams", ttl_sec=3600))
        out: Dict[str, str] = {}
        try:
            leagues = (((payload.get("sports") or [{}])[0].get("leagues") or [{}])[0])
            for item in (leagues.get("teams") or []):
                team = item.get("team") if isinstance(item, dict) else {}
                abbr = _nhl_abbr(team or {})
                if abbr and team.get("id") is not None:
                    out[abbr] = str(team["id"])
        except Exception:
            pass
        return out

    def fetch_standings(self) -> Dict[str, Any]:
        """Tabla NHL: ESPN standings si trae entradas; si no, fallback
        calculado desde team stats (32 equipos, cacheado por el conector)."""
        season = _nhl_season_for(tz_local_today())
        payload = self._get(
            f"https://site.web.api.espn.com/apis/v2/sports/hockey/league/standings?season={season}",
            ttl_sec=3600,
        )
        rows = _parse_nhl_standings_payload(payload)
        if len(rows) >= 30:
            return {"rows": rows, "source": "espn-standings", "season": season}
        stats_rows: List[Dict[str, Any]] = []
        for abbr, espn_id in self.fetch_teams().items():
            row = self.fetch_team_stats(espn_id, abbr)
            if row:
                stats_rows.append(row)
        rows = _build_nhl_standings_rows(stats_rows)
        return {"rows": rows, "source": "espn-stats-fallback", "season": season}

    def fetch_team_schedule(self, espn_id: Any, season: Optional[int] = None) -> List[Dict[str, Any]]:
        if espn_id in (None, ""):
            return []
        season = season or _nhl_season_for(tz_local_today())
        payload = _as_dict(self._get(f"{NHL_ESPN}/teams/{espn_id}/schedule?season={season}", ttl_sec=3600))
        games: List[Dict[str, Any]] = []
        for event in (payload.get("events") or []):
            if not isinstance(event, dict):
                continue
            try:
                game, _lines = _parse_nhl_event(event, "")
            except Exception:
                continue
            if game.get("game_id"):
                games.append(game)
        games.sort(key=lambda g: str(g.get("start_time_utc") or ""))
        return games

    def fetch_h2h(self, home_abbr: str, away_abbr: str) -> Dict[str, Any]:
        """Últimos cruces directos (Final) entre dos equipos vía schedules."""
        home_abbr = str(home_abbr or "").upper()
        away_abbr = str(away_abbr or "").upper()
        teams = self.fetch_teams()
        season = _nhl_season_for(tz_local_today())
        mutual: List[Dict[str, Any]] = []
        seen_ids = set()
        for abbr in (home_abbr, away_abbr):
            for game in self.fetch_team_schedule(teams.get(abbr), season=season):
                if game["game_id"] in seen_ids:
                    continue
                pair = {str(game.get("home_abbr") or ""), str(game.get("away_abbr") or "")}
                if pair != {home_abbr, away_abbr}:
                    continue
                if game.get("status") != "Final" or game.get("home_score") is None:
                    continue
                seen_ids.add(game["game_id"])
                mutual.append(game)
        mutual.sort(key=lambda g: str(g.get("start_time_utc") or ""), reverse=True)
        recent = mutual[:10]
        played = len(recent)
        home_wins = away_wins = 0
        total_goals = 0
        over55 = over65 = 0
        for g in recent:
            hs = int(g["home_score"])
            as_ = int(g["away_score"])
            total_goals += hs + as_
            if hs + as_ > 5.5:
                over55 += 1
            if hs + as_ > 6.5:
                over65 += 1
            winner_is_home = hs > as_
            # Serie desde la perspectiva pedida (home_abbr de la consulta).
            winner_abbr = g["home_abbr"] if winner_is_home else g["away_abbr"]
            if winner_abbr == home_abbr:
                home_wins += 1
            elif winner_abbr == away_abbr:
                away_wins += 1
        streak = None
        if recent:
            last_winner = recent[0]["home_abbr"] if int(recent[0]["home_score"]) > int(recent[0]["away_score"]) else recent[0]["away_abbr"]
            streak_n = 0
            for g in recent:
                w = g["home_abbr"] if int(g["home_score"]) > int(g["away_score"]) else g["away_abbr"]
                if w != last_winner:
                    break
                streak_n += 1
            streak = f"{last_winner} x{streak_n}"
        return {
            "home_abbr": home_abbr, "away_abbr": away_abbr,
            "games": [
                {
                    "game_id": g["game_id"], "game_date_local": g.get("game_date_local") or g.get("game_date"),
                    "home_abbr": g.get("home_abbr"), "away_abbr": g.get("away_abbr"),
                    "home_score": g.get("home_score"), "away_score": g.get("away_score"),
                    "total_goals": (int(g["home_score"]) + int(g["away_score"])),
                    "winner_abbr": g["home_abbr"] if int(g["home_score"]) > int(g["away_score"]) else g["away_abbr"],
                }
                for g in recent
            ],
            "summary": {
                "played": played, "home_wins": home_wins, "away_wins": away_wins,
                "avg_total": (total_goals / played) if played else None,
                "over55_pct": (over55 / played) if played else None,
                "over65_pct": (over65 / played) if played else None,
                "current_streak": streak,
            },
        }

    def sync_date(self, conn: Any, day: str) -> Dict[str, Any]:
        """Sincroniza scoreboard+líneas hoy, stats, bajas y porteros.

        Secuencial (una petición ESPN cada vez, con pausa). `conn` es una
        conexión de nhl_db escribible; el llamador decide el modo."""
        import nhl_db
        from nhl_engine import goalie_assessment

        parsed = self.fetch_scoreboard(day)
        games = [g for g, _lines in parsed]
        if games:
            nhl_db.upsert_games(conn, games)
            for game, lines in parsed:
                for line in lines:
                    nhl_db.save_market_line(
                        conn, game["game_id"], line["market"], line["selection"],
                        line.get("line"), line.get("odds"), source=line.get("source") or "espn-nhl",
                        bookmaker=line.get("bookmaker"),
                    )
        stats_saved = 0
        seen_teams: Dict[str, Any] = {}
        for game in games:
            for side in ("home", "away"):
                abbr = str(game.get(f"{side}_abbr") or "")
                if abbr and abbr not in seen_teams:
                    seen_teams[abbr] = game.get(f"{side}_team_id")
        stats_by_abbr: Dict[str, Dict[str, Any]] = {}
        for abbr, espn_id in seen_teams.items():
            row = self.fetch_team_stats(espn_id, abbr)
            if row:
                nhl_db.save_team_stats(conn, [row])
                stats_by_abbr[abbr] = row
                stats_saved += 1
        injuries = self.fetch_injuries()
        if injuries:
            nhl_db.save_injuries(conn, injuries)
        goalies_saved = 0
        today = tz_local_today().isoformat()
        tomorrow = (tz_local_today() + timedelta(days=1)).isoformat()
        for game in games:
            if str(game.get("game_date") or "") not in (today, tomorrow):
                continue
            goalies = self.fetch_goalies_for_game(game)
            for side in ("home", "away"):
                goalie = goalies.get(side)
                if goalie and goalie.get("name"):
                    _abbr = str(game.get(f"{side}_abbr") or "")
                    _assessment = goalie_assessment(goalie, stats_by_abbr.get(_abbr) or {})
                    nhl_db.save_goalie(conn, str(game["game_id"]), _abbr, {
                        **goalie,
                        "gsax_proxy": _assessment["gsax_proxy"],
                        "goalie_delta": _assessment["goalie_delta"],
                    })
                    goalies_saved += 1
        standings_saved = 0
        try:
            standings = self.fetch_standings()
            standings_saved = nhl_db.save_standings(conn, standings.get("rows") or [], season=standings.get("season"))
        except Exception as exc:
            LOG.debug("Standings NHL no persistidas: %s", exc)
        return {
            "games": len(games), "stats_saved": stats_saved,
            "injuries": len(injuries), "goalies_saved": goalies_saved,
            "standings_saved": standings_saved,
            "date": day,
        }
