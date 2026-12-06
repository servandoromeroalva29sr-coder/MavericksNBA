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
    # Get all lines from market_lines (opening, current, closing)
    lines = c.execute('SELECT market, selection, line, odds, is_opening, is_closing FROM market_lines WHERE game_id = ?', (g['game_id'],)).fetchall()
    
    spread_line = None
    total_line = None
    
    # Priority: closing > current > opening
    for l in lines:
        market = l['market']
        selection = l['selection']
        line = l['line']
        is_closing = l['is_closing']
        is_opening = l['is_opening']
        
        # Priority: closing > current > opening
        priority = 0 if l['is_closing'] else (1 if not l['is_opening'] and not l['is_closing'] else 2)
        
        if l['market'] == 'spread' and l['selection'] in ('home', 'home_closing', 'home_opening'):
            if spread_line is None or priority < 2:
                spread_line = l['line']
        elif l['market'] == 'spread' and l['selection'] in ('away', 'away_closing', 'away_opening'):
            if spread_line is None or priority < 2:
                spread_line = -l['line'] if l['line'] is not None else None
        elif l['market'] == 'total' and l['selection'] in ('over', 'over_closing', 'over_opening', 'under', 'under_closing', 'under_opening'):
            if total_line is None or priority < 2:
                total_line = l['line']
    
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