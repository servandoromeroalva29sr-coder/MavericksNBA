import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

print("="*80)
print("CHECKING YESTERDAY'S GAMES (2026-12-02)")
print("="*80)
rows = c.execute('SELECT game_id, home_abbr, away_abbr, home_score, away_score, status FROM games WHERE game_date = "2026-12-02" ORDER BY start_time').fetchall()
for r in rows:
    print(f'{r["game_id"]}: {r["away_abbr"]} @ {r["home_abbr"]} | Score: {r["away_score"]}-{r["home_score"]} | Status: {r["status"]}')

print()
print("="*80)
print("PREDICTIONS FOR YESTERDAY")
print("="*80)
rows = c.execute('SELECT game_id, spread_line, total_line, odds_json FROM predictions WHERE game_id IN (SELECT game_id FROM games WHERE game_date = "2026-12-02")').fetchall()
for r in rows:
    odds = r['odds_json']
    if odds:
        odds_data = json.loads(odds) if isinstance(odds, str) else odds
        print(f'{r["game_id"]}: spread={r["spread_line"]}, total={r["total_line"]}, odds={json.dumps(r["odds_json"])}')
    else:
        print(r['game_id'] + ': spread=' + str(r['spread_line']) + ', total=' + str(r['total_line']) + ', odds=NONE')