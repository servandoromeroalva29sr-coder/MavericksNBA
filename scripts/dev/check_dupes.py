import sqlite3
c = sqlite3.connect('nba_analytics.db')
rows = c.execute("SELECT game_date, home_abbr, away_abbr, COUNT(*) FROM games WHERE game_id NOT LIKE '%:%' GROUP BY game_date, home_abbr, away_abbr HAVING COUNT(*) > 1").fetchall()
print('Duplicates:', len(rows))
for r in rows:
    print(' ', r)