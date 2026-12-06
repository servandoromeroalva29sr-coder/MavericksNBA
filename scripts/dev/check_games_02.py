import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row
rows = c.execute('SELECT game_id, home_abbr, away_abbr, home_score, away_score, status FROM games WHERE game_date = "2026-12-02" ORDER BY start_time').fetchall()
print(f'Games on 2026-12-02: {len(rows)}')
for r in rows:
    print(r['game_id'] + ': ' + r['away_abbr'] + ' @ ' + r['home_abbr'] + ' | Score: ' + str(r['away_score']) + '-' + str(r['home_score']) + ' | Status: ' + r['status'])