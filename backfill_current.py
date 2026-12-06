import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

# Get finished games with null spread_line but have market_lines data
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
    # Get opening/current lines from market_lines (use the regular lines, not opening/closing)
    lines = c.execute('SELECT market, selection, line, odds FROM market_lines WHERE game_id = ? AND is_closing = 0 AND is_opening = 0', (game_id,)).fetchall()
    
    spread_line = None
    total_line = None
    ml_home_odds = None
    ml_away_odds = None
    total_odds = None
    spread_odds = None
    
    for l in lines:
        market = l['market']
        selection = l['selection']
        line = l['line']
        odds = l['odds']
        
        if market == 'spread' and selection == 'home':
            spread_line = line
        elif market == 'total' and selection == 'over':
            total_line = line
        elif market == 'ml' and selection == 'home':
            ml_home_odds = l['odds']
        elif market == 'ml' and selection == 'away':
            ml_away_odds = l['odds']
        elif market == 'total' and selection == 'over':
            total_odds = l['odds']
        elif market == 'spread' and selection == 'home':
            spread_odds = l['odds']
    
    # Update prediction with current lines
    if any(v is not None for v in [spread_line, total_line, ml_home_odds, ml_away_odds, total_odds, spread_odds]):
        c.execute(
            "UPDATE predictions SET spread_line=?, total_line=?, ml_home_odds=?, ml_away_odds=?, total_odds=?, spread_odds=? WHERE game_id=?",
            (spread_line, total_line, ml_home_odds, ml_away_odds, total_odds, spread_odds, game_id),
        )
        updated += 1
        print(f'Updated {game_id}: spread={spread_line}, total={total_line}, ml_h={ml_home_odds}, ml_a={ml_away_odds}')

c.commit()
print(f'Total updated: {updated}')