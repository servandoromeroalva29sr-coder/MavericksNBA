import sqlite3
import sys
import os

print("="*60)
print("MAVERICKS DIAGNOSTIC CHECK")
print("="*80)

# 1. Check database exists and has correct schema
print("\n1. CHECKING DATABASE...")
db_path = "nba_analytics.db"
if not os.path.exists(c if False else 'nba_analytics.db'):
    print("ERROR: nba_analytics.db not found!")
else:
    c = sqlite3.connect('nba_analytics.db')
    c.row_factory = sqlite3.Row
    
    # Check tables
    tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    print(f"Tables: {tables}")
    
    # Check market_lines table columns
    if 'market_lines' in [t[0] for t in tables]:
        cols = [r[1] for r in c.execute('PRAGMA table_info(market_lines)').fetchall()]
        print(f"\nmarket_lines columns: {cols}")
        required_cols = ['is_opening', 'is_closing', 'is_frozen']
        for col in cols:
            if col in ['is_opening', 'is_closing', 'is_frozen']:
                print(f"  ✓ {col[1]} exists")
            else:
                print(f"  MISSING: {col[1]}")
    
    # Check games for 2026-12-02
    print("\n--- GAMES FOR 2026-12-02 ---")
    rows = c.execute('SELECT game_id, home_abbr, away_abbr, home_score, away_score, status FROM games WHERE game_date = "2026-12-02" ORDER BY start_time').fetchall()
    print(f"Total games: {len(rows)}")
    for r in rows:
        print(f"  {r['game_id']}: {r['away_abbr']} @ {r['home_abbr']} | {r['away_score']}-{r['home_score']} | {r['status']}")
    
    print()
    print("="*80)
    print("PREDICTIONS FOR 2026-12-02:")
    print("="*80)
    rows = c.execute('SELECT game_id, spread_line, total_line, prob_home_spread, prob_away_spread, prob_over, prob_under, prob_home_ml, prob_away_ml FROM predictions WHERE game_id IN (SELECT game_id FROM games WHERE game_date = "2026-12-02")').fetchall()
    for r in rows:
        print(f"  {r['game_id']}: spread={r['spread_line']}, total={r['total_line']}, prob_hs={r['prob_home_spread']}, prob_as={r['prob_away_spread']}, prob_over={r['prob_over']}, prob_under={r['prob_under']}, prob_hm={r['prob_home_ml']}, prob_am={r['prob_away_ml']}")