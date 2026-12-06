import sqlite3

c = sqlite3.connect(r"C:\Users\Jose\Documents\NBA PREDICCION\nba_analytics.db")
c.row_factory = sqlite3.Row

print("=== GAMES for 2026-12-04 ===")
for r in c.execute("SELECT game_id, home_abbr, away_abbr, home_score, away_score, status FROM games WHERE game_date='2026-12-04'").fetchall():
    print(dict(r))

print()
print("=== PREDICTIONS for 2026-12-04 ===")
for r in c.execute("SELECT game_id, exp_margin, exp_total, prob_home_ml, prob_away_ml, prob_home_spread, prob_away_spread, prob_over, prob_under, spread_line, total_line FROM predictions WHERE game_date='2026-12-04'").fetchall():
    print(dict(r))

c.close()