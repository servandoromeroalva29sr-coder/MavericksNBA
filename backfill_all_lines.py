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
    lines = c.execute('SELECT market, selection, line, odds, is_opening, is_closing FROM market_lines WHERE game_id = ?', (game_id,)).fetchall()
    
    spread_line = None
    total_line = None
    ml_home_odds = None
    ml_away_odds = None
    total_odds = None
    spread_odds = None
    
    # Priority: closing > current > opening
    for l in lines:
        market = l['market']
        selection = l['selection']
        line = l['line']
        odds = l['odds']
        is_closing = l['is_closing']
        is_opening = l['is_opening']
        
        # Priority: closing > current > opening
        priority = 0 if is_closing else (1 if not is_opening and not is_closing else 2)
        
        if market == 'spread' and selection in ('home', 'home_closing', 'home_opening'):
            if spread_line is None or priority < 2:
                spread_line = l['line']
        elif market == 'spread' and selection in ('away', 'away_closing', 'away_opening'):
            # away spread is negative of home spread
            if spread_line is None or priority < 2:
                spread_line = -l['line'] if l['line'] is not None else None
        elif market == 'total' and selection in ('over', 'over_closing', 'over_opening', 'under', 'under_closing', 'under_opening'):
            if total_line is None or priority < 2:
                total_line = l['line']
        elif market == 'ml' and selection in ('home', 'home_closing', 'home_opening'):
            if ml_home_odds is None or priority < 2:
                ml_home_odds = l['odds']
        elif market == 'ml' and selection in ('away', 'away_closing', 'away_opening'):
            if ml_away_odds is None or priority < 2:
                ml_away_odds = l['odds']
        elif market == 'total' and selection in ('over', 'over_closing', 'over_opening'):
            if total_odds is None or priority < 2:
                total_odds = l['odds']
        elif market == 'spread' and selection in ('home', 'home_closing', 'home_opening'):
            if spread_odds is None or priority < 2:
                spread_odds = l['odds']
    
    # Update prediction with lines
    if any(v is not None for v in [spread_line, total_line, ml_home_odds, ml_away_odds, total_odds, None]):
        c.execute(
            "UPDATE predictions SET spread_line=?, total_line=?, ml_home_odds=?, ml_away_odds=?, total_odds=? WHERE game_id=?",
            (spread_line, total_line, ml_home_odds, ml_away_odds, total_odds, g['game_id']),
        )
        updated += 1
        print(f'Updated {g["game_id"]}: spread={spread_line}, total={total_line}, ml_h={ml_home_odds}, ml_a={ml_away_odds}')

c.commit()
print(f'Total updated: {updated}')