import sqlite3, json
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row
rows = c.execute('SELECT game_id, spread_line, total_line, odds_json FROM predictions WHERE game_id IN (SELECT game_id FROM games WHERE game_date = "2026-12-03")').fetchall()
for r in rows:
    odds = r['odds_json']
    if odds:
        odds_data = json.loads(odds) if isinstance(odds, str) else odds
        print(r['game_id'] + ': spread=' + str(r['spread_line']) + ', total=' + str(r['total_line']) + ', odds=' + json.dumps(r['odds_json']))
    else:
        print(r['game_id'] + ': spread=' + str(r['spread_line']) + ', total=' + str(r['total_line']) + ', odds=NONE')