import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row
r = c.execute('SELECT prob_home_spread, prob_away_spread, prob_over, prob_under, prob_home_ml, prob_away_ml FROM predictions WHERE game_id = "401910076"').fetchone()
if r:
    for k in r.keys():
        print(f'{k}: {r[k]}')