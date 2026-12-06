import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

print("="*60)
print("CHECKING GAMES FOR 2026-12-02")
print("="*80)
rows = c.execute('SELECT game_id, home_abbr, away_abbr, home_score, away_score, status FROM games WHERE game_date = "2026-12-02" ORDER BY start_time').fetchall()
print(f"Total games: {len(rows)}")
for r in rows:
    print(f"  {r['game_id']}: {r['away_abbr']} @ {r['home_abbr']} | Score: {r['away_score']}-{r['home_score']} | Status: {r['status']}")

print()
print("="*80)
print("PREDICTIONS FOR 2026-12-02:")
print("="*80)
rows = c.execute('SELECT p.game_id, p.spread_line, p.total_line, p.res_ml, p.res_spread, p.res_total, p.prob_home_spread, p.prob_away_spread, p.prob_over, p.prob_under, p.prob_home_ml, p.prob_away_ml FROM predictions p WHERE game_id IN (SELECT game_id FROM games WHERE game_date = "2026-12-02") ORDER BY p.game_id').fetchall()
for r in rows:
    print(f'{r["game_id"]}: spread_line={r["spread_line"]}, total_line={r["total_line"]}, res_ml={r["res_ml"]}, res_spread={r["res_spread"]}, res_total={r["res_total"]}')

print()
print("="*80)
print("CHECKING 2026-12-03 GAMES")
print("="*80)
rows = c.execute('SELECT game_id, home_abbr, away_abbr, home_score, away_score, status FROM games WHERE game_date = "2026-12-03" ORDER BY start_time').fetchall()
for r in rows:
    print(r['game_id'] + ': ' + r['away_abbr'] + ' @ ' + r['home_abbr'] + ' | Score: ' + str(r['away_score']) + '-' + str(r['home_score']) + ' | Status: ' + r['status'])