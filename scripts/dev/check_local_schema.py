import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row
tables = c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
print('Local tables:', [t[0] for t in tables])
ml = c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='market_lines'").fetchall()
print('market_lines table exists:', bool(ml))
if ml:
    cols = c.execute('PRAGMA table_info(market_lines)').fetchall()
    for col in cols:
        print(f'  {col[1]}: {col[2]}')