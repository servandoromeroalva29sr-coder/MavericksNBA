import sqlite3
c = sqlite3.connect('nba_analytics.db')
rows = c.execute('SELECT game_id, market, selection, line, odds, source, bookmaker, frozen, is_opening, is_closing FROM market_lines WHERE game_id="401910074" AND (is_opening=1 OR is_closing=1 OR frozen=1)').fetchall()
for r in rows:
    print(r)