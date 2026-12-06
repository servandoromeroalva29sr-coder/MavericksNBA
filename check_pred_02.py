import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row
rows = c.execute('SELECT game_id, spread_line, total_line, prob_home_spread, prob_away_spread, prob_over, prob_under, prob_home_ml, prob_away_ml, res_ml, res_spread, res_total FROM predictions WHERE game_id IN (SELECT game_id FROM games WHERE game_date = "2026-12-02")').fetchall()
for r in rows:
    print(r['game_id'] + ': spread=' + str(r['spread_line']) + ', total=' + str(r['total_line']) + ', prob_hs=' + str(r['prob_home_spread']) + ', prob_as=' + str(r['prob_away_spread']) + ', prob_over=' + str(r['prob_over']) + ', prob_under=' + str(r['prob_under']) + ', prob_hm=' + str(r['prob_home_ml']) + ', prob_am=' + str(r['prob_away_ml']))
    print('  res_ml=' + str(r['res_ml']) + ', res_spread=' + str(r['res_spread']) + ', res_total=' + str(r['res_total']))