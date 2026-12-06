import sys
sys.path.insert(0, 'C:/Users/Jose/Documents/NBA PREDICCION')
from database import Database
from analytics_service import analyze_game
from config import local_today

db = Database()
today = local_today().isoformat()
games = db.get_games(today, days=1)
print(f'Games for today: {len(games)}')
for g in games:
    if str(g.get('status') or '').lower() in ('scheduled', 'pre', 'pregame'):
        print(f'Game: {g["away_abbr"]} @ {g["home_abbr"]} ({g["game_id"]})')
        try:
            analysis = analyze_game(db, g)
            print(f'  Analysis keys: {list(analysis.keys())}')
            if 'markets' in analysis:
                print(f'  Markets: {len(analysis["markets"])}')
                for m in analysis['markets']:
                    print(f'  Market: {m.get("market")}, selection={m.get("selection")}, ev={m.get("ev_pct")}, line={m.get("line")}, odds={m.get("odds")}')
        except Exception as e:
            print(f'  Error: {e}')
            import traceback
            traceback.print_exc()