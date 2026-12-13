from database import Database
from analytics_service import analyze_game, two_picks_from_prediction
db = Database()
games = db.get_games('2026-12-10', days=1)
print(f'Games on 2026-12-10: {len(games)}')
for game in games[:3]:
    analysis = analyze_game(db, game)
    tp = analysis.get('two_picks', [])
    print(f'{game["away_abbr"]} @ {game["home_abbr"]} - {game["status"]} - two_picks: {len(tp)}')
    for p in tp:
        print(f'  {p["market"]}: {p["label"]} (prob={p["prob"]:.2f}, line={p.get("line")}, ev={p.get("ev_pct")})')