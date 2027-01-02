from nba_schedule import canonical_nba_games


def test_canonical_nba_games_filters_by_vet_and_drops_oddsapi_duplicates():
    games = [
        {
            "game_id": "oddsapi_stale",
            "game_date": "2027-01-02",
            "start_time": "2027-01-01T20:40:00",
            "home_abbr": "DET",
            "away_abbr": "ORL",
        },
        {
            "game_id": "401910236",
            "game_date": "2027-01-01",
            "start_time_utc": "2027-01-02T00:40:00Z",
            "home_abbr": "DET",
            "away_abbr": "ORL",
        },
        {
            "game_id": "401910241",
            "game_date": "2027-01-02",
            "start_time_utc": "2027-01-02T18:00:00Z",
            "home_abbr": "CHA",
            "away_abbr": "CLE",
        },
    ]

    result = canonical_nba_games(games, {"2027-01-02"})

    assert [game["game_id"] for game in result] == ["401910241"]
    assert result[0]["game_date"] == "2027-01-02"


def test_canonical_nba_games_prefers_numeric_espn_id_for_duplicate_matchup():
    games = [
        {
            "game_id": "legacy_game",
            "game_date": "2027-01-02",
            "start_time": "2027-01-02T14:00:00",
            "home_abbr": "CHA",
            "away_abbr": "CLE",
        },
        {
            "game_id": "401910241",
            "game_date": "2027-01-02",
            "start_time": "2027-01-02T14:00:00",
            "home_abbr": "CLE",
            "away_abbr": "CHA",
        },
    ]

    result = canonical_nba_games(games, {"2027-01-02"})

    assert [game["game_id"] for game in result] == ["401910241"]
