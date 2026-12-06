import sqlite3
c = sqlite3.connect('nba_analytics.db')
c2 = sqlite3.connect('file:nba_analytics.db?mode=ro', uri=True)
c2.execute('PRAGMA query_only = ON')
try:
    c2.execute('INSERT INTO games (game_id) VALUES ("test")')
    print('ERROR: Write succeeded in readonly mode')
except sqlite3.OperationalError as e:
    print('Readonly mode working:', 'readonly' in str(e).lower())
c2.close()