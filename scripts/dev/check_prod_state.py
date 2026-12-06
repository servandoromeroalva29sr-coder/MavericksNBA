import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

print("="*80)
print("CHECKING GAMES FOR 2026-12-02")
print("="*80)
rows = c.execute('SELECT game_id, home_abbr, away_abbr, home_score, away_score, status FROM games WHERE game_date = "2026-12-02" ORDER BY start_time').fetchall()
for r in rows:
    print(r['game_id'] + ': ' + r['away_abbr'] + ' @ ' + r['home_abbr'] + ' | Score: ' + str(r['away_score']) + '-' + str(r['home_score']) + ' | Status: ' + r['status'])

print("\n" + "="*80)
print("CHECKING PREDICTIONS FOR 2026-12-02")
print("="*80)
rows = c.execute('SELECT p.game_id, p.spread_line, p.total_line, p.res_ml, p.res_spread, p.res_total, p.res_home_tt, p.res_away_tt FROM predictions p JOIN games g ON g.game_id = p.game_id WHERE p.game_date = "2026-12-02" ORDER BY g.start_time').fetchall()
for r in rows:
    print(r['game_id'] + ': spread_line=' + str(r['spread_line']) + ', total_line=' + str(r['total_line']) + ', res_ml=' + str(r['res_ml']) + ', res_spread=' + str(r['res_spread']) + ', res_total=' + str(r['res_total']))

print()
print("="*80)
print("CHECKING MARKET_LINES TABLE")
print("="*80)
rows = c.execute("SELECT game_id, market, selection, line, odds, is_opening, is_closing, is_frozen FROM market_lines WHERE game_id IN (SELECT game_id FROM games WHERE game_date = '2026-12-02') ORDER BY game_id").fetchall()
if rows:
    for r in rows:
        print(r['game_id'] + ': market=' + r['market'] + ', selection=' + r['selection'] + ', line=' + str(r['line']) + ', odds=' + str(r['odds']) + ', is_opening=' + str(r['is_opening']) + ', is_closing=' + str(r['is_closing']) + ', is_frozen=' + str(r['is_frozen']))
else:
    print("market_lines table does not exist or is empty")

c.close()