import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

print("="*60)
print("DATABASE STATE CHECK")
print("="*80)

# List all tables
tables = c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
print("Tables in database:")
for t in tables:
    print(f"  - {t[0]}")

print()
print("="*80)
print("CHECKING market_lines TABLE")
print("="*80)

# Check if market_lines table exists
ml = c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='market_lines'").fetchall()
print(f"market_lines table exists: {bool(ml)}")

if ml:
    # Check columns
    cols = [c[1] for c in c.execute('PRAGMA table_info(market_lines)').fetchall()]
    print('Current columns:', cols)
    if 'is_opening' not in cols:
        c.execute('ALTER TABLE market_lines ADD COLUMN is_opening INTEGER DEFAULT 0')
        print('Added is_opening column')
    if 'is_closing' not in cols:
        c.execute('ALTER TABLE market_lines ADD COLUMN is_closing INTEGER DEFAULT 0')
        print('Added is_closing column')
    if 'is_frozen' not in cols:
        c.execute('ALTER TABLE market_lines ADD COLUMN is_frozen INTEGER DEFAULT 0')
        print('Added is_frozen column')

print()
print("="*80)
print("GAMES FOR 2026-12-02:")
print("="*80)
rows = c.execute('SELECT game_id, home_abbr, away_abbr, home_score, away_score, status FROM games WHERE game_date = "2026-12-02" ORDER BY start_time').fetchall()
for r in rows:
    print(r['game_id'] + ': ' + r['away_abbr'] + ' @ ' + r['home_abbr'] + ' | Score: ' + str(r['away_score']) + '-' + str(r['home_score']) + ' | Status: ' + r['status'])

print()
print("="*80)
print("PREDICTIONS FOR 2026-12-02:")
print("="*80)
rows = c.execute('SELECT game_id, spread_line, total_line FROM predictions WHERE game_id IN (SELECT game_id FROM games WHERE game_date = "2026-12-02") ORDER BY game_id').fetchall()
for r in rows:
    print(r['game_id'] + ': spread=' + str(r['spread_line']) + ', total=' + str(r['total_line']))