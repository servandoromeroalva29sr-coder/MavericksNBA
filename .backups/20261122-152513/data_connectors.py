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

from config import TEAMS, normalize_abbr, now_iso

LOG = logging.getLogger("volcker.data")
ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
NBA_SCOREBOARD = "https://cdn.nba.com/static/json/liveData/scoreboard/todaysScoreboard_00.json"


def _fetch_json(url: str, timeout: float = 9.0) -> Any:
    request = Request(
        url,
        headers={
            "User-Agent": "VOLCKER-PARLAY/1.0 (local analytics dashboard)",
            "Accept": "application/json",
        },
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


def _iso_local_time(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone()
        return parsed.strftime("%H:%M")
    except ValueError:
        return None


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
    game = {
        "game_id": event_id,
        "source_game_id": event_id,
        "game_date": scheduled_date,
        "start_time": _iso_local_time(event.get("date")),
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


def _parse_nba_scoreboard(payload: Dict[str, Any], scheduled_date: str) -> List[Dict[str, Any]]:
    scoreboard = payload.get("scoreboard") or {}
    output: List[Dict[str, Any]] = []
    for event in scoreboard.get("games") or []:
        home = event.get("homeTeam") or {}
        away = event.get("awayTeam") or {}
        game_status = _as_int(event.get("gameStatus"))
        status = "Scheduled" if game_status == 1 else "In Progress" if game_status == 2 else "Final"
        output.append({
            "game_id": str(event.get("gameId") or ""),
            "source_game_id": str(event.get("gameId") or ""),
            "game_date": scheduled_date,
            "start_time": _iso_local_time(event.get("gameTimeUTC")),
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

    def _paced_json(self, url: str) -> Any:
        with self._lock:
            delay = 0.35 - (time.monotonic() - self._last_request)
            if delay > 0:
                time.sleep(delay)
            self._last_request = time.monotonic()
        return _fetch_json(url)

    def _espn_date(self, day: str) -> List[Tuple[Dict[str, Any], List[Dict[str, Any]]]]:
        url = f"{ESPN}/scoreboard?{urlencode({'dates': day.replace('-', '')})}"
        payload = self._paced_json(url)
        return [
            _parse_espn_event(event, day)
            for event in payload.get("events", [])
            if isinstance(event, dict)
        ]

    def refresh_scores(self, start_date: Optional[str] = None, days: int = 7) -> Dict[str, Any]:
        start = date.fromisoformat(start_date) if start_date else date.today()
        days = max(1, min(int(days), 14))
        games: Dict[str, Dict[str, Any]] = {}
        lines: List[Tuple[str, Dict[str, Any]]] = []
        errors: List[str] = []
        sources: List[str] = []
        for offset in range(days):
            current = (start + timedelta(days=offset)).isoformat()
            try:
                parsed = self._espn_date(current)
                sources.append("ESPN")
                for game, game_lines in parsed:
                    if game["game_id"] and game["home_abbr"] and game["away_abbr"]:
                        old = self.db.get_game(game["game_id"])
                        games[game["game_id"]] = _merge_live(old, game)
                        lines.extend((game["game_id"], line) for line in game_lines)
            except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError) as exc:
                errors.append(f"ESPN {current}: {type(exc).__name__}: {exc}")
        today = date.today().isoformat()
        live_or_today = any(
            g.get("game_date") == today or str(g.get("status")).lower() == "in progress"
            for g in games.values()
        )
        if live_or_today:
            try:
                payload = self._paced_json(NBA_SCOREBOARD)
                for fallback in _parse_nba_scoreboard(payload, today):
                    if not fallback.get("game_id") or not fallback.get("home_abbr"):
                        continue
                    matching = next((
                        candidate for candidate in games.values()
                        if candidate.get("game_date") == today
                        and candidate.get("home_abbr") == fallback.get("home_abbr")
                        and candidate.get("away_abbr") == fallback.get("away_abbr")
                    ), None)
                    if matching:
                        fallback["game_id"] = matching["game_id"]
                    old = games.get(fallback["game_id"]) or self.db.get_game(fallback["game_id"])
                    merged = _merge_live(old, fallback)
                    games[merged["game_id"]] = merged
                sources.append("NBA CDN")
            except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError) as exc:
                # ESPN remains authoritative for this calendar/live flow. The NBA
                # CDN is only a secondary fallback; a 403 or block should not
                # replace a successful ESPN synchronization with an alarm.
                LOG.debug("NBA CDN fallback no disponible: %s", exc)

        if games:
            self.db.upsert_games(games.values())
            for game_id, line in lines:
                self.db.save_market_line(
                    game_id, line["market"], line["selection"], line.get("line"),
                    line.get("odds"), line.get("odds_input"), source=line["source"],
                    respect_manual=True, bookmaker=line.get("bookmaker"),
                )
            self._refresh_injuries(list(games.values()))
            self._refresh_lineups(list(games.values()))
            self._refresh_team_stats(games.values())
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

    def _refresh_injuries(self, games: Iterable[Dict[str, Any]]) -> None:
        try:
            payload = self._paced_json(f"{ESPN}/injuries")
        except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError) as exc:
            LOG.warning("No se pudieron actualizar las bajas ESPN: %s", exc)
            return
        records = _parse_injuries(payload)
        if not records:
            return
        by_team: Dict[str, List[Dict[str, Any]]] = {}
        for item in records:
            by_team.setdefault(item["team_abbr"], []).append(item)
        for game in games:
            if game.get("game_date") not in (date.today().isoformat(),
                                             (date.today() + timedelta(days=1)).isoformat()):
                continue
            selected = (
                by_team.get(game["home_abbr"], []) + by_team.get(game["away_abbr"], [])
            )
            if selected:
                self.db.save_injury_snapshot(
                    [dict(item, game_id=game["game_id"]) for item in selected],
                    game_id=game["game_id"], source="espn",
                )

    def _refresh_lineups(self, games: Iterable[Dict[str, Any]]) -> None:
        for game in games:
            if str(game.get("game_date") or "") not in (
                date.today().isoformat(),
                (date.today() + timedelta(days=1)).isoformat(),
            ):
                continue
            lineups: Dict[str, Any] = {"confirmed": False, "home": [], "away": [], "source": "espn"}
            confirmed = False
            if str(game.get("game_id") or "").isdigit():
                try:
                    summary = self._paced_json(
                        f"{ESPN}/summary?event={game['game_id']}"
                    )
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
                    lineups[team_key] = _parse_roster_preview(roster)
                except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError) as exc:
                    LOG.debug("No se pudo consultar plantilla de %s: %s", abbr, exc)
            lineups["confirmed"] = confirmed
            lineups["updated_at"] = now_iso()
            self.db.save_game_lineups(str(game["game_id"]), lineups)

    def _refresh_team_stats(self, games: Iterable[Dict[str, Any]]) -> None:
        teams = {abbr for game in games for abbr in
                 (game.get("home_abbr"), game.get("away_abbr")) if abbr}
        today = date.today().isoformat()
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
                row = _parse_espn_team_stats(payload, abbr)
                if row:
                    self.db.save_team_stats([row])
            except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError) as exc:
                LOG.warning("No se pudieron actualizar estadísticas de %s: %s", abbr, exc)


def _parse_injuries(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    cutoff = date.today() - timedelta(days=7)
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
                "impact_pts": 0.0,
                "off_impact_pts": 0.0,
                "def_impact_pts": 0.0,
                "is_key_player": False,
                "player_context": {},
                "source": "espn",
            })
    return records


def _parse_confirmed_lineup(payload: Dict[str, Any], abbr: str) -> List[Dict[str, Any]]:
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
    row: Dict[str, Any] = {
        "team_abbr": abbr,
        "as_of_date": date.today().isoformat(),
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
    if possessions:
        row["tov_pct"] = 100.0 * turnovers / possessions
    row["drtg"] = values.get("avgPointsAllowed")
    return row
