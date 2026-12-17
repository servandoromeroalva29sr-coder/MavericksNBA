import sqlite3
conn = sqlite3.connect('nba_analytics.db', uri=True, timeout=30)
conn.execute('PRAGMA query_only=ON')
tables = ['games', 'predictions', 'market_lines', 'injuries_log']
for t in tables:
    idx = conn.execute(f"SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='{t}'").fetchall()
    print(f'{t}: {[r[0] for r in idx]}')
conn.close()