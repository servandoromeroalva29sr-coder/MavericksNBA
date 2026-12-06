import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row
rows = c.execute('''
    SELECT p.game_id, g.home_abbr, g.away_abbr, g.home_score, g.away_score,
           p.spread_line, p.total_line, p.res_ml, p.res_spread, p.res_total,
           p.closing_spread, p.closing_total, p.closing_ml_home, p.closing_ml_away
    FROM predictions p
    JOIN games g ON g.game_id = p.game_id
    WHERE p.settled = 1
    ORDER BY g.game_date DESC
    LIMIT 15
''').fetchall()
for r in rows:
    print(f'{r["game_id"]}: {r["away_abbr"]} @ {r["home_abbr"]} | Score: {r["away_score"]}-{r["home_score"]} | spread_line={r["spread_line"]}, total_line={r["total_line"]} | res_ml={r["res_ml"]}, res_spread={r["res_spread"]}, res_total={r["res_total"]} | closing_spread={r["closing_spread"]}, closing_total={r["closing_total"]}')