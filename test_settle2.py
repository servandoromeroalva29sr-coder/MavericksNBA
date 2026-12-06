import sqlite3
from model_engine import settle_market_result

c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row
r = c.execute('SELECT prob_home_spread, prob_away_spread, prob_over, prob_under FROM predictions WHERE game_id = "401910077"').fetchone()
print('DEN @ PHI probs:', dict(r))

# DEN @ PHI: Score 103-119, margin = 119-103 = 16 (home margin)
# spread_line = 8.5 (home is +8.5), so home spread = +8.5
# total_line = 227.5
# spread_selection = home (PHI), line = 8.5
# actual = 16 (home margin), line = 8.5, selection = home
# diff = actual + line = 16 + 8.5 = 24.5 > 0 -> 1 (hit)
print('Spread home:', settle_market_result(0.5, 16, 8.5, 'home', 'spread'))

# Total: line = 227.5, total = 103+119=222, selection = under (222 < 227.5)
# diff = line - actual = 227.5 - 222 = 5.5 > 0 -> 1 (hit for under)
print('Total under:', settle_market_result(0.5, 222, 227.5, 'under', 'total'))