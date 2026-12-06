import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

print("="*80)
print("CURRENT DATABASE STATE AUDIT")
print("="*80)

# 1. Check games table
print("\n--- GAMES TABLE (2026-12-02) ---")
rows = c.execute('SELECT game_id, home_abbr, away_abbr, home_score, away_score, status FROM games WHERE game_date = "2026-12-02" ORDER BY start_time').fetchall()
for r in rows:
    print(f"  {r['game_id']}: {r['away_abbr']} @ {r['home_abbr']} | {r['away_score']}-{r['home_score']} | {r['status']}")

print()
print("="*80)
print("PREDICTIONS FOR 2026-12-02")
print("="*80)
rows = c.execute('SELECT game_id, spread_line, total_line, prob_home_spread, prob_away_spread, prob_over, prob_under, prob_home_ml, prob_away_ml, res_spread, res_total, res_ml FROM predictions WHERE game_id IN (SELECT game_id FROM games WHERE game_date = "2026-12-02") ORDER BY game_id').fetchall()
for r in rows:
    print(r['game_id'] + ': spread_line=' + str(r['spread_line']) + ', total_line=' + str(r['total_line']) + ', prob_hs=' + str(r['prob_home_spread']) + ', prob_as=' + str(r['prob_away_spread']) + ', prob_over=' + str(r['prob_over']) + ', prob_under=' + str(r['prob_under']) + ', prob_hm=' + str(r['prob_home_ml']) + ', prob_am=' + str(r['prob_away_ml']) + ', res_ml=' + str(r['res_ml']) + ', res_spread=' + str(r['res_spread']) + ', res_total=' + str(r['res_total']))

print()
print("="*80)
print("CHECKING TODAY'S GAMES (2026-12-03)")
print("="*80)
rows = c.execute('SELECT game_id, home_abbr, away_abbr, home_score, away_score, status FROM games WHERE game_date = "2026-12-03" ORDER BY start_time').fetchall()
for r in rows:
    print(r['game_id'] + ': ' + r['away_abbr'] + ' @ ' + r['home_abbr'] + ' | Score: ' + str(r['away_score']) + '-' + str(r['home_score']) + ' | Status: ' + r['status'])