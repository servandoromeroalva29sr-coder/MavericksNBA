import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

# Check all games that still have null lines
games = c.execute('''
    SELECT p.game_id, g.home_abbr, g.away_abbr, p.spread_line, p.total_line
    FROM predictions p
    JOIN games g ON g.game_id = p.game_id
    WHERE p.settled = 1 
    AND (p.spread_line IS NULL OR p.total_line IS NULL)
''').fetchall()

print(f'Games needing backfill: {len(games)}')
for g in games:
    game_id = g['game_id']
    # Get ALL lines from market_lines (opening, current, closing)
    lines = c.execute('SELECT market, selection, line, odds, is_opening, is_closing FROM market_lines WHERE game_id = ?', (g['game_id'],)).fetchall()
    print(f'Game: {game_id}')
    for l in lines:
        print(f'  {l["market"]}:{l["selection"]} = line={l["line"]}, odds={l["odds"]}, opening={l["is_opening"]}, closing={l["is_closing"]}')