import sqlite3
c = sqlite3.connect('nba_analytics.db')
rows = c.execute('SELECT game_id, market, selection, frozen, frozen_at, is_opening, is_closing FROM market_lines WHERE game_id IN ("401910076", "401910077") LIMIT 20').fetchall()
for r in rows:
    print(r)