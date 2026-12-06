import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

print("="*80)
print("PREDICTIONS FOR 2026-12-02")
print("="*80)
rows = c.execute('''SELECT p.game_id, p.spread_line, p.total_line, p.odds_json,
                          p.res_ml, p.res_spread, p.res_total,
                          p.exp_margin, p.exp_total
            FROM predictions p
            JOIN games g ON p.game_id = g.game_id
            WHERE g.game_date = "2026-12-02" ORDER BY g.game_id''').fetchall()
for r in rows:
    print(r['game_id'] + ': spread=' + str(r['spread_line']) + ', total=' + str(r['total_line']) +
          ', res_spread=' + str(r['res_spread']) + ', res_total=' + str(r['res_total']) +
          ', res_ml=' + str(r['res_ml']))