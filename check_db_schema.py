import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

# Check predictions table schema
print("=== PREDICTIONS TABLE SCHEMA ===")
cols = c.execute('PRAGMA table_info(predictions)').fetchall()
for col in rows if False else c.execute('PRAGMA table_info(predictions)').fetchall():
    print(f'  {col[1]} ({col[2]})')

print()
print("Sample predictions for 2026-12-02:")
rows = c.execute('SELECT game_id, spread_line, total_line, odds_json FROM predictions WHERE game_id IN (SELECT game_id FROM games WHERE game_date = "2026-12-02") ORDER BY game_date').fetchall()
for r in rows:
    print(r['game_id'] + ': spread=' + str(r['spread_line']) + ', total=' + str(r['total_line']) + ', odds_json=' + str(r['odds_json'])[:200])