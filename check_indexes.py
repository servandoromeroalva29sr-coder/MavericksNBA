import sqlite3
c = sqlite3.connect("nba_analytics.db")
for r in c.execute('SELECT name, sql FROM sqlite_master WHERE type="index" AND tbl_name="games"'):
    print(r)