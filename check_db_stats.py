import sys
sys.path.insert(0, 'C:/Users/Jose/Documents/NBA PREDICCION')
from database import Database
from config import local_today

db = Database()
today = local_today().isoformat()

# Check what get_team_stats returns for today's teams
teams = ["MEM", "DET", "DEN", "PHI", "CHA", "BOS"]
for t in teams:
    stats = db.get_team_stats(t, today)
    print(f'{t}: drtg={stats.get("drtg")}, ortg={stats.get("ortg")}, pace={stats.get("pace")}, drtg_type={type(stats.get("drtg"))}')