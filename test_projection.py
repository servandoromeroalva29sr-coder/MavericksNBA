import sys
sys.path.insert(0, 'C:/Users/Jose/Documents/NBA PREDICCION')
from model_engine import project, build_features, LEAGUE_DEFAULTS
from config import DEFAULT_WEIGHTS

# Test with MEM @ DET
home_stats = {
    "ortg": 113.33,
    "drtg": 109.43,  # from database
    "pace": 99.31,
    "efg_pct": 54.39,
    "tov_pct": 12.48,
    "orb_pct": 27.13,
    "ft_rate": 22.29,
    "l10_ortg": 115.0,
    "l10_drtg": 110.0,
    "l10_pace": 99.5,
    "l5_ortg": 116.0,
    "l5_drtg": 108.0,
    "l5_pace": 100.0,
    "home_ortg": 114.0,
    "home_drtg": 108.0,
    "home_pace": 100.0,
    "away_ortg": 112.0,
    "away_drtg": 111.0,
    "away_pace": 99.0,
    "wins": 15,
    "losses": 10,
    "pts_pg": 115.0,
    "opp_pts_pg": 110.0,
    "opp_efg_pct": 53.0,
    "opp_tov_pct": 13.0,
    "opp_orb_pct": 28.0,
    "opp_ft_rate": 23.0,
    "l5_margin": 5.0,
    "l10_margin": 3.0,
    "net_rtg": 4.0,
}

away_stats = {
    "ortg": 117.28,
    "drtg": 109.5,  # from database
    "pace": 102.22,
    "efg_pct": 57.09,
    "tov_pct": 13.84,
    "orb_pct": 30.52,
    "ft_rate": 22.95,
    "l10_ortg": 118.0,
    "l10_drtg": 110.0,
    "l10_pace": 102.0,
    "l5_ortg": 119.0,
    "l5_drtg": 109.0,
    "l5_pace": 103.0,
    "home_ortg": 118.0,
    "home_drtg": 109.0,
    "home_pace": 102.0,
    "away_ortg": 116.0,
    "away_drtg": 110.0,
    "away_pace": 101.0,
    "wins": 16,
    "losses": 9,
    "pts_pg": 119.0,
    "opp_pts_pg": 110.0,
    "opp_efg_pct": 52.0,
    "opp_tov_pct": 14.0,
    "opp_orb_pct": 29.0,
    "opp_ft_rate": 23.0,
    "l5_margin": 7.0,
    "l10_margin": 5.0,
    "net_rtg": 8.0,
}

game = {
    "game_id": "401910076",
    "game_date": "2026-12-02",
    "start_time": "19:00",
    "home_abbr": "DET",
    "away_abbr": "MEM",
    "status": "Scheduled",
    "home_rest": 1,
    "away_rest": 1,
    "home_b2b": 0,
    "away_b2b": 0,
}

injuries = []
weights = DEFAULT_WEIGHTS

print("Building features...")
features = build_features(home_stats, away_stats, game, injuries, weights)
print("Features built successfully")
print("Home drtg:", features["home"].get("drtg"))
print("Away drtg:", features["away"].get("drtg"))

print("Projecting...")
proj = project(features, weights)
print("Projection:", proj)