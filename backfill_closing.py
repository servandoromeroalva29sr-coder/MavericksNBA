import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

# Get games that need backfill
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
    # Get closing lines from market_lines
    lines = c.execute('SELECT market, selection, line, odds FROM market_lines WHERE game_id = ? AND is_closing = 1', (game_id,)).fetchall()
    
    closing_spread = None
    closing_total = None
    closing_ml_home = None
    closing_ml_away = None
    
    for l in lines:
        market = l['market']
        selection = l['selection']
        line = l['line']
        odds = l['odds']
        
        if market == 'spread' and selection == 'home_closing':
            closing_spread = line
        elif market == 'spread' and selection == 'away_closing':
            closing_spread = -line  # away closing is negative of home
        elif market == 'total' and selection == 'over_closing':
            closing_total = line
        elif market == 'total' and selection == 'under_closing':
            closing_total = line  # same line for under
        elif market == 'ml' and selection == 'home_closing':
            closing_ml_home = l['odds']
        elif market == 'ml' and selection == 'away_closing':
            closing_ml_away = l['odds']
    
    # Update prediction with closing lines
    if any(v is not None for v in [closing_spread, closing_total, closing_ml_home, closing_ml_away]):
        c.execute(
            "UPDATE predictions SET closing_spread=?, closing_total=?, closing_ml_home=?, closing_ml_away=? WHERE game_id=?",
            (closing_spread, closing_total, closing_ml_home, closing_ml_away, game_id),
        )
        updated += 1
        print(f'Updated {game_id}: spread={closing_spread}, total={closing_total}, ml_h={closing_ml_home}, ml_a={closing_ml_away}')

c.commit()
print(f'Total updated: {updated}')