import sqlite3
c = sqlite3.connect('/app/nba_analytics.db')
c.execute('ALTER TABLE market_lines ADD COLUMN is_opening INTEGER DEFAULT 0')
c.execute('ALTER TABLE market_lines ADD COLUMN is_closing INTEGER DEFAULT 0')
c.commit()
print('Columns added')