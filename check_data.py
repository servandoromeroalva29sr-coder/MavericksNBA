import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

print("="*80)
print("CHECKING YESTERDAY'S GAMES (2026-12-02)")
print("="*80)

rows = c.execute('SELECT game_id, home_abbr, away_abbr, home_score, away_score, status FROM games WHERE game_date = "2026-12-02" ORDER BY start_time').fetchall()
for r in rows:
    print(r['game_id'] + ': ' + r['away_abbr'] + ' @ ' + r['home_abbr'] + ' | Score: ' + str(r['away_score']) + '-' + str(r['home_score']) + ' | Status: ' + r['status'])

print()
print("PREDICTIONS FOR YESTERDAY:")
rows = c.execute('SELECT p.game_id, p.spread_line, p.total_line, p.res_spread, p.res_total, p.res_ml FROM predictions p JOIN games g ON g.game_id = p.game_id WHERE p.game_date = "2026-12-02" ORDER BY p.game_id').fetchall()
for r in rows:
    print(r['game_id'] + ': spread_line=' + str(r['spread_line']) + ', total_line=' + str(r['total_line']) + ', res_spread=' + str(r['res_spread']) + ', res_total=' + str(r['res_total']))

print()
print("="*80)
print("CHECKING TODAY'S GAMES (2026-12-03)")
print("="*80)
rows = c.execute('SELECT game_id, home_abbr, away_abbr, home_score, away_score, status FROM games WHERE game_date = "2026-12-03" ORDER BY start_time').fetchall()
for r in rows:
    print(r['game_id'] + ': ' + r['away_abbr'] + ' @ ' + r['home_abbr'] + ' | Score: ' + str(r['away_score']) + '-' + str(r['home_score']) + ' | Status: ' + r['status'])