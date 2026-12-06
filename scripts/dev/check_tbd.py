import sqlite3
c = sqlite3.connect('nba_analytics.db')
rows = c.execute("SELECT game_id, game_date, home_abbr, away_abbr, status FROM games WHERE game_date='2026-12-08' AND home_abbr='TBD'").fetchall()
for r in rows:
    print(r)