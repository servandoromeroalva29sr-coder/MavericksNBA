import sys
sys.path.insert(0, 'C:/Users/Jose/Documents/NBA PREDICCION')
from database import Database, _ROAdapter
from model_engine import build_features, project, LEAGUE_DEFAULTS
from config import DEFAULT_WEIGHTS, local_today
from analytics_service import analyze_game

db = Database()
ro = _ROAdapter(db.path)
today = local_today().isoformat()

# Test analyze_game for MEM @ DET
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

print("Testing analyze_game with ROAdapter...")
result = analyze_game(ro, game)
print("Result keys:", result.keys())
print("Projection:", result.get("projection"))
if "projection" in result:
    proj = result["projection"]
    print("  exp_margin:", proj.get("exp_margin"))
    print("  exp_total:", proj.get("exp_total"))