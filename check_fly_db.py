import sqlite3
conn = sqlite3.connect('/data/nba_analytics.db')
conn.row_factory = sqlite3.Row
c = conn.cursor()

c.execute('SELECT COUNT(*) as cnt FROM games')
print('Games:', c.fetchone()['cnt'])

c.execute('SELECT game_date, COUNT(*) as cnt FROM games GROUP BY game_date ORDER BY game_date DESC LIMIT 15')
for row in c.fetchall():
    print('  ' + row['game_date'] + ': ' + str(row['cnt']) + ' games')

c.execute('SELECT COUNT(*) as cnt FROM predictions')
print('Predictions:', c.fetchone()['cnt'])

c.execute('SELECT settled, COUNT(*) as cnt FROM predictions GROUP BY settled')
for row in c.fetchall():
    print('  Settled=' + str(row['settled']) + ': ' + str(row['cnt']))

c.execute('''SELECT g.game_date, COUNT(*) as cnt 
             FROM predictions p JOIN games g ON g.game_id=p.game_id 
             WHERE p.settled=1 
             GROUP BY g.game_date ORDER BY g.game_date DESC LIMIT 15''')
for row in c.fetchall():
    print('  ' + row['game_date'] + ': ' + str(row['cnt']) + ' settled')

c.execute('SELECT COUNT(*) as cnt FROM box_scores')
print('Box scores:', c.fetchone()['cnt'])

conn.close()