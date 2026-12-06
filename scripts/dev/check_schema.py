import sqlite3
c = sqlite3.connect('nba_analytics.db')
print('Tables:', [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()])
ml = c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='market_lines'").fetchall()
print('market_lines table exists:', bool(ml))
if ml:
    print('Columns:', [c[1] for c in c.execute('PRAGMA table_info(market_lines)').fetchall()])