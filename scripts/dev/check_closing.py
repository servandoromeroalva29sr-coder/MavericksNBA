import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

# Get games with null spread_line or total_line
games = c.execute('''
    SELECT p.game_id, g.home_abbr, g.away_abbr, p.spread_line, p.total_line
    FROM predictions p
    JOIN games g ON g.game_id = p.game_id
    WHERE p.settled = 1 
    AND (p.spread_line IS NULL OR p.total_line IS NULL)
''').fetchall()

print('Games needing backfill:', len(games))
for g in games:
    print(f'Game: {g["game_id"]}: {g["away_abbr"]} @ {g["home_abbr"]} | spread_line={g["spread_line"]}, total_line={g["total_line"]}')
    # Get closing lines from market_lines
    lines = c.execute('SELECT market, selection, line, odds FROM market_lines WHERE game_id = ? AND is_closing = 1', (g['game_id'],)).fetchall()
    for l in lines:
        print(f'  {l["market"]}:{l["selection"]} = line={l["line"]}, odds={l["odds"]}')