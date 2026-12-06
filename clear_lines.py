import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.execute('DELETE FROM market_lines WHERE game_id IN (SELECT game_id FROM games WHERE game_date="2026-12-02")')
c.commit()
print('Cleared market lines for today')