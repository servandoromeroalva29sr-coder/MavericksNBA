import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

# Get finished games with null spread_line
games = c.execute('''
    SELECT p.game_id, p.spread_line, p.total_line, p.closing_spread, p.closing_total, p.closing_ml_home, p.closing_ml_away
    FROM predictions p
    WHERE p.settled = 1 
    AND (p.spread_line IS NULL OR p.total_line IS NULL)
''').fetchall()

print('Games needing backfill:', len(games))
updated = 0
for g in games:
    game_id = g['game_id']
    # Get current lines (without _opening or _closing suffix)
    lines = c.execute('SELECT market, selection, line, odds FROM market_lines WHERE game_id = ? AND selection NOT LIKE "%_opening" AND selection NOT LIKE "%_closing"', (game_id,)).fetchall()
    
    spread_line = None
    total_line = None
    
    for l in lines:
        market = l['market']
        selection = l['selection']
        line = l['line']
        
        if market == 'spread' and selection == 'home':
            spread_line = line
        elif market == 'total' and selection == 'over':
            total_line = line
    
    # Update prediction with current lines
    if spread_line is not None or total_line is not None:
        c.execute(
            "UPDATE predictions SET spread_line=?, total_line=? WHERE game_id=?",
            (spread_line, total_line, game_id),
        )
        updated += 1
        print(f'Updated {game_id}: spread={spread_line}, total={total_line}')

c.commit()
print(f'Total updated: {updated}')