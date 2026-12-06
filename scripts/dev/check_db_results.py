import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row
rows = c.execute('''
    SELECT p.game_id, g.home_abbr, g.away_abbr, p.res_ml, p.res_spread, p.res_total
    FROM predictions p
    JOIN games g ON g.game_id = p.game_id
    WHERE p.settled = 1 
    ORDER BY g.game_date DESC
    LIMIT 10
''').fetchall()
for r in rows:
    print(f'{r["game_id"]}: {r["away_abbr"]} @ {r["home_abbr"]} | res_ml={r["res_ml"]}, res_spread={r["res_spread"]}, res_total={r["res_total"]}')