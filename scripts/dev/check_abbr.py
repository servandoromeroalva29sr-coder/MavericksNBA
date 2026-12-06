import sqlite3
conn = sqlite3.connect('nba_analytics.db')
c = conn.cursor()
c.execute("SELECT game_id, home_abbr, away_abbr, status FROM games WHERE game_date >= '2026-11-30' LIMIT 10")
for r in c.fetchall():
    print(r)
print()
c.execute("SELECT COUNT(*) FROM games WHERE home_abbr IS NULL OR away_abbr IS NULL")
print('Games with NULL abbr:', c.fetchone()[0])
c.execute("SELECT COUNT(*) FROM games")
print('Total games:', c.fetchone()[0])
conn.close()