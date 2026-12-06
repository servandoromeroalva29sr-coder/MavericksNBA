import sqlite3
c = sqlite3.connect('nba_analytics.db')
row = c.execute('SELECT value FROM settings_meta WHERE key LIKE "%sync%" OR key LIKE "%last%"').fetchall()
print('Sync settings:', row)
row = c.execute('SELECT MAX(updated_at) FROM games').fetchone()
print('Max games updated_at:', row[0])
row = c.execute('SELECT MAX(updated_at) FROM market_lines').fetchone()
print('Max market_lines updated_at:', row[0])