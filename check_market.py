import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row
rows = c.execute('SELECT market, selection, line, odds, odds_input, source, bookmaker, frozen, frozen_at, is_opening, is_closing FROM market_lines WHERE game_id = "401910076"').fetchall()
for r in rows:
    print(dict(r))