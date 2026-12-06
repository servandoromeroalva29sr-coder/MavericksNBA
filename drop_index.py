import sqlite3
c = sqlite3.connect("nba_analytics.db")
c.execute('DROP INDEX IF EXISTS games_unique_matchup')
c.commit()
print("Index dropped")
c.close()