import sqlite3
c = sqlite3.connect('/app/nba_analytics.db')
tables = c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
print('Tables:', [r[0] for r in tables])