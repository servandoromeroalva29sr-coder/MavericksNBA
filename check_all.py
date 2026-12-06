import sqlite3
import json

c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

print("="*80)
print("CURRENT DATABASE STATE AUDIT")
print("="*80)

# 1. Check games table schema
print("\n=== GAMES TABLE SCHEMA ===")
try:
    rows = c.execute("PRAGMA table_info(games)").fetchall()
    cols = [r[1] for r in rows]
    print("Columns:", cols)
except Exception as e:
    print(f"Error checking games table: {e}")

# Check yesterday's games (2026-12-02)
print("\n" + "="*80)
print("GAMES FOR 2026-12-02")
print("="*80)
rows = c.execute('SELECT game_id, home_abbr, away_abbr, home_score, away_score, status FROM games WHERE game_date = "2026-12-02" ORDER BY start_time').fetchall()
for r in rows:
    print(f"  {r['game_id']}: {r['away_abbr']} @ {r['home_abbr']} | Score: {r['away_score']}-{r['home_score']} | Status: {r['status']}")

print("\n" + "="*80)
print("PREDICTIONS FOR 2026-12-02 GAMES")
print("="*80)
rows = c.execute('''
    SELECT p.game_id, p.spread_line, p.total_line, p.spread_odds, p.total_odds,
           p.ml_home_odds, p.ml_away_odds,
           p.res_spread, p.res_total, p.res_ml,
           p.settled
    FROM predictions p
    JOIN games g ON g.game_id = p.game_id
    WHERE g.game_date = '2026-12-02'
    ORDER BY g.game_id
''').fetchall()
for r in rows:
    print(r['game_id'] + ': spread=' + str(r['spread_line']) + ', total=' + str(r['total_line']) +
          ', spread_odds=' + str(r['spread_odds']) + ', total_odds=' + str(r['total_odds']) +
          ', res_spread=' + str(r['res_spread']) + ', res_total=' + str(r['res_total']) +
          ', res_ml=' + str(r['res_ml']))

print()
print("="*80)
print("2026-12-03 GAMES IN DATABASE")
print("="*80)
rows = c.execute('SELECT game_id, home_abbr, away_abbr, home_score, away_score, status FROM games WHERE game_date = "2026-12-03" ORDER BY start_time').fetchall()
for r in rows:
    print(r['game_id'] + ': ' + r['away_abbr'] + ' @ ' + r['home_abbr'] + ' | Score: ' + str(r['away_score']) + '-' + str(r['home_score']) + ' | Status: ' + r['status'])