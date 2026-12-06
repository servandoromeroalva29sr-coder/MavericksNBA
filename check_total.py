import sqlite3
conn = sqlite3.connect('nba_analytics.db')
c = conn.cursor()
c.execute('PRAGMA table_info(market_lines)')
for r in c.fetchall():
    print(r)
print()
c.execute('SELECT game_id, market, selection, line, odds, frozen, frozen_at FROM market_lines WHERE market IN ("total", "total:over", "total:under") ORDER BY game_id DESC LIMIT 20')
for r in c.fetchall():
    print(r)
conn.close()