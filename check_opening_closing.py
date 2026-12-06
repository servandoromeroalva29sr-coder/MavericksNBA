import sqlite3
c = sqlite3.connect('nba_analytics.db')
rows = c.execute('SELECT game_id, market, selection, source, bookmaker, is_opening, is_closing FROM market_lines WHERE game_id IN ("401910076", "401910077") AND (is_opening=1 OR is_closing=1) LIMIT 30').fetchall()
print('Opening/Closing lines:', len(rows))
for r in rows:
    print(' ', r)