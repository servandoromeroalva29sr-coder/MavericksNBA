"""NBA schedule filtering by the configured local game date."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from tzutil import local_date_of


def canonical_nba_games(
    games: Iterable[Dict[str, Any]],
    target_dates: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    """Drop OddsAPI-only rows and keep one canonical matchup per VET date."""
    winners: Dict[Tuple[str, Tuple[str, str]], Dict[str, Any]] = {}
    for game in games:
        game_id = str(game.get("game_id") or "").strip()
        if game_id.lower().startswith("oddsapi_"):
            continue

        local_date = local_date_of(
            game.get("start_time_utc") or game.get("start_time")
        )
        game_date = local_date.isoformat() if local_date else str(game.get("game_date") or "")
        if not game_date or (target_dates is not None and game_date not in target_dates):
            continue

        home = str(game.get("home_abbr") or "").strip().upper()
        away = str(game.get("away_abbr") or "").strip().upper()
        if not home or not away:
            continue
        key = (game_date, tuple(sorted((home, away))))
        candidate = {**game, "game_date": game_date}
        current = winners.get(key)
        if current is None or (
            game_id.isdigit()
            and not str(current.get("game_id") or "").isdigit()
        ):
            winners[key] = candidate

    return sorted(
        winners.values(),
        key=lambda game: (
            str(game.get("game_date") or ""),
            str(game.get("start_time_utc") or game.get("start_time") or ""),
            str(game.get("game_id") or ""),
        ),
    )
