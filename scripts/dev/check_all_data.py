import sqlite3

c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

print("=== CHECKING PREDICTIONS FOR 2026-12-02 ===")
rows = c.execute("SELECT game_id, spread_line, total_line, odds_json FROM predictions WHERE game_id IN (SELECT game_id FROM games WHERE game_date = '2026-12-02') ORDER BY start_time").fetchall()
for r in rows:
    odds_raw = r['odds_json']
    odds_info = "NONE"
    if odds:
        try:
            odds_data = json.loads(odds) if isinstance(odds, str) else odds
            odds_str = json.dumps(odds_data)[:200]
        except:
            odds_data = odds
            odds_data = str(odds)[:100]
        print(r['game_id'] + ': spread=' + str(r['spread_line']) + ', total=' + str(r['total_line']) + ', odds=' + odds_data[:120])
    else:
        print(r['game_id'] + ': spread=' + str(r['spread_line']) + ', total=' + str(r['total_line']) + ', odds=None')

print("\n=== SETTLEMENT RESULTS ===")
rows = c.execute('SELECT game_id, res_ml, res_spread, res_total FROM predictions WHERE game_id IN (SELECT game_id FROM games WHERE game_date = "2026-12-02")').fetchall()
for r in rows:
    print(r['game_id'] + ': res_ml=' + str(r['res_ml']) + ', res_spread=' + str(r['res_spread']) + ', res_total=' + str(r['res_total']))

print("\n" + "="*80)
print("CHECKING DEC 3 GAMES")
print("="*80)
rows = c.execute('SELECT game_id, spread_line, total_line, odds_json FROM predictions WHERE game_id IN (SELECT game_id FROM games WHERE game_date = "2026-12-03") ORDER BY game_id').fetchall()
for r in rows:
    odds = r['odds_json']
    if odds:
        odds_data = json.loads(odds) if isinstance(odds, str) else odds
        print(r['game_id'] + ': spread=' + str(r['spread_line']) + ', total=' + str(r['total_line']) + ', odds=' + json.dumps(r['odds_json']))
    else:
        print(r['game_id'] + ': spread=' + str(r['spread_line']) + ', total=' + str(r['total_line']) + ', odds=NONE')