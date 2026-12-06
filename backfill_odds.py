import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

# Get finished games with null odds
games = c.execute('''
    SELECT p.game_id, p.odds_json
    FROM predictions p
    WHERE p.settled = 1 
    AND (p.spread_line IS NOT NULL OR p.total_line IS NOT NULL)
''').fetchall()

print('Games to update:', len(games))
updated = 0
for g in games:
    game_id = g['game_id']
    # Get current lines with odds from market_lines
    lines = c.execute('SELECT market, selection, line, odds FROM market_lines WHERE game_id = ? AND selection NOT LIKE "%_opening" AND selection NOT LIKE "%_closing"', (game_id,)).fetchall()
    
    odds_dict = {}
    for l in lines:
        key = f"{l['market']}:{l['selection']}"
        odds_dict[key] = {
            "odds": l['odds'],
            "odds_input": ""
        }
    
    if odds_dict:
        import json
        c.execute("UPDATE predictions SET odds_json = ? WHERE game_id = ?", (json.dumps(odds_dict), game_id))
        updated += 1
        print(f'Updated {game_id} odds_json')

c.commit()
print(f'Total updated: {updated}')