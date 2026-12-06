import sqlite3

c = sqlite3.connect(r"C:\Users\Jose\Documents\NBA PREDICCION\nba_analytics.db")
c.row_factory = sqlite3.Row

print("=== GAMES for 2026-12-04 ===")
for r in c.execute("SELECT game_id, home_abbr, away_abbr, home_score, away_score, status FROM games WHERE game_date='2026-12-04'").fetchall():
    print(dict(r))

print()
print("=== PREDICTIONS for 2026-12-04 ===")
for r in c.execute("SELECT p.game_id, p.exp_margin, p.exp_total, p.prob_home_ml, p.prob_away_ml, p.prob_home_spread, p.prob_away_spread, p.prob_over, p.prob_under, p.spread_line, p.total_line FROM predictions p JOIN games g ON p.game_id = g.game_id WHERE g.game_date='2026-12-04'").fetchall():
    print(dict(r))

c.close()