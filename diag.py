import sqlite3

conn = sqlite3.connect('nba_analytics.db')
conn.row_factory = sqlite3.Row
c = conn.cursor()

# Check tables
c.execute("SELECT name FROM sqlite_master WHERE type='table'")
print('Tables:', [r[0] for r in c.fetchall()])

# Check games today
c.execute('SELECT game_id, game_date, home_abbr, away_abbr, status, start_time, home_score, away_score FROM games WHERE game_date >= date("now") ORDER BY game_date, start_time LIMIT 20')
for row in c.fetchall():
    print(dict(row))