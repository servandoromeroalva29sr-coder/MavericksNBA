import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

print("=== DATABASE FILE CHECK ===")
tables = c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
print("Tables:", [t[0] for t in tables])

print()
ml = c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='market_lines'").fetchall()
print('market_lines table exists:', bool(ml))

if ml:
    print("\nmarket_lines columns:")
    for col in c.execute('PRAGMA table_info(market_lines)').fetchall():
        print(f'  {col[1]}: {col[2]}')
else:
    print("market_lines table DOES NOT EXIST")

print()
print("="*80)
print("GAMES FOR 2026-12-02:")
print("="*80)
rows = c.execute('SELECT game_id, home_abbr, away_abbr, home_score, away_score, status FROM games WHERE game_date = "2026-12-02" ORDER BY start_time').fetchall()
for r in rows:
    print(r['game_id'] + ': ' + r['away_abbr'] + ' @ ' + r['home_abbr'] + ' | Score: ' + str(r['away_score']) + '-' + str(r['home_score']) + ' | Status: ' + r['status'])

print()
print("="*80)
print("PREDICTIONS FOR 2026-12-02:")
print("="*80)
rows = c.execute('SELECT game_id, spread_line, total_line, prob_home_spread, prob_away_spread, prob_over, prob_under, prob_home_ml, prob_away_ml FROM predictions WHERE game_id IN (SELECT game_id FROM games WHERE game_date = "2026-12-02") ORDER BY game_id').fetchall()
for r in rows:
    odds_text = str(r['odds_json'])
    print(r['game_id'] + ': spread=' + str(r['spread_line']) + ', total=' + str(r['total_line']) + ', prob_hs=' + str(r['prob_home_spread']) + ', prob_as=' + str(r['prob_away_spread']) + ', prob_over=' + str(r['prob_over']) + ', prob_under=' + str(r['prob_under']) + ', prob_hm=' + str(r['prob_home_ml']) + ', prob_am=' + str(r['prob_away_ml']))