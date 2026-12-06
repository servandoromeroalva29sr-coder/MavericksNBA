import sqlite3
c = sqlite3.connect("nba_analytics.db")
for r in c.execute('PRAGMA table_info(market_lines)'):
    print(r)