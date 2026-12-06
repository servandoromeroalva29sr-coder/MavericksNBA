import sqlite3
c = sqlite3.connect('nba_analytics.db')
rows = c.execute('SELECT game_id, updated_at FROM games WHERE game_id IN ("401910076", "401910077")').fetchall()
for r in rows:
    print(r)