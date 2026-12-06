import sys
sys.path.insert(0, 'C:/Users/Jose/Documents/NBA PREDICCION')
from web_app import _cached_analyze, _get_ro_adapter, DB_PATH
from database import Database

db = Database(DB_PATH)
ro = _get_ro_adapter()

# Get a game
games = db.get_games("2026-12-02", days=1)
game = games[0]
print("Game:", game.get("game_id"))

# Test _cached_analyze
analysis = _cached_analyze(db, game, ro_adapter=ro)
print("Analysis keys:", analysis.keys())
print("Projection:", analysis.get("projection"))
if analysis.get("projection"):
    proj = analysis["projection"]
    print("  exp_margin:", proj.get("exp_margin"))
    print("  exp_total:", proj.get("exp_total"))