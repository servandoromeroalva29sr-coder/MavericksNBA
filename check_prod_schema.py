import sqlite3
c = sqlite3.connect('/app/nba_analytics.db')
tables = c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
print('Tables:', [r[0] for r in tables])
ml = c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='market_lines'").fetchall()
print('market_lines table exists:', bool(ml))
if ml:
    cols = c.execute('PRAGMA table_info(market_lines)').fetchall()
    for col in cols:
        print(f'  {col[1]}: {col[2]}')