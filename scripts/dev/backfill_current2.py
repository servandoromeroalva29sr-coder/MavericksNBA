import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

# Get games that still have null lines
games = c.execute('''
    SELECT p.game_id, g.home_abbr, g.away_abbr, p.spread_line, p.total_line
    FROM predictions p
    JOIN games g ON g.game_id = p.game_id
    WHERE p.settled = 1 
    AND (p.spread_line IS NULL OR p.total_line IS NULL)
''').fetchall()

print(f'Games needing backfill: {len(games)}')
updated = 0
for g in games:
    game_id = g['game_id']
    # Get current lines (not opening, not closing)
    lines = c.execute('SELECT market, selection, line, odds FROM market_lines WHERE game_id = ? AND is_opening = 0 AND is_closing = 0', (g['game_id'],)).fetchall()
    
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
    
    # Update prediction with lines
    if spread_line is not None or total_line is not None:
        c.execute(
            "UPDATE predictions SET spread_line=?, total_line=? WHERE game_id=?",
            (spread_line, total_line, g['game_id']),
        )
        updated += 1
        print(f'Updated {g["game_id"]}: spread={spread_line}, total={total_line}')

c.commit()
print(f'Total updated: {updated}')