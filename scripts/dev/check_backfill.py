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
for g in games:
    print('Game:', g['game_id'])
    # Get closing lines from market_lines
    lines = c.execute('SELECT market, selection, line, odds FROM market_lines WHERE game_id = ? AND is_closing = 1', (g['game_id'],)).fetchall()
    for l in lines:
        print('  ', l['market'], ':', l['selection'], '=', 'line=', l['line'], ', odds=', l['odds'])