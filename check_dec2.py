import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

print("=== CHECKING GAMES FOR 2026-12-02 ===")
rows = c.execute("SELECT game_id, home_abbr, away_abbr, home_score, away_score, status FROM games WHERE game_date = '2026-12-02' ORDER BY start_time").fetchall()
for r in rows:
    print(r['game_id'] + ': ' + r['away_abbr'] + ' @ ' + r['home_abbr'] + ' | Score: ' + str(r['away_score']) + '-' + str(r['home_score']) + ' | Status: ' + r['status'])

print("\n=== CHECKING PREDICTIONS FOR 2026-12-02 ===")
rows = c.execute('''SELECT p.game_id, p.spread_line, p.total_line, p.res_ml, p.res_spread, p.res_total,
                          p.prob_home_spread, p.prob_away_spread, p.prob_over, prob_under,
                          p.prob_home_ml, p.prob_away_ml
            FROM predictions p 
            WHERE game_id IN (SELECT game_id FROM games WHERE game_date = '2026-12-02')
            ORDER BY game_id''').fetchall()
for r in rows:
    print(r['game_id'] + ': spread=' + str(r['spread_line']) + ', total=' + str(r['total_line']) + 
          ', prob_hs=' + str(r['prob_home_spread']) + ', prob_as=' + str(r['prob_away_spread']) +
          ', prob_over=' + str(r['prob_over']) + ', prob_under=' + str(r['prob_under']) +
          ', prob_hm=' + str(r['prob_home_ml']) + ', prob_am=' + str(r['prob_away_ml']) +
          ', res_ml=' + str(r['res_ml']) + ', res_spread=' + str(r['res_spread']) + ', res_total=' + str(r['res_total']))