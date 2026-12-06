import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

# Get games that have lines but no results
rows = c.execute('''
    SELECT p.game_id, g.home_abbr, g.away_abbr, g.home_score, g.away_score,
           p.spread_line, p.total_line, p.res_ml, p.res_spread, p.res_total,
           p.prob_home_spread, p.prob_away_spread, p.prob_over, p.prob_under,
           p.prob_home_ml, p.prob_away_ml
    FROM predictions p
    JOIN games g ON g.game_id = p.game_id
    WHERE p.settled = 1 
    AND (p.res_spread IS NULL OR p.res_total IS NULL)
    AND (p.spread_line IS NOT NULL OR p.total_line IS NOT NULL)
    ORDER BY g.game_date DESC
''').fetchall()

print(f'Games needing re-settlement: {len(rows)}')
for r in rows:
    print(f'{r["game_id"]}: {r["away_abbr"]} @ {r["home_abbr"]} | Score: {r["away_score"]}-{r["home_score"]} | spread_line={r["spread_line"]}, total_line={r["total_line"]} | res_ml={r["res_ml"]}, res_spread={r["res_spread"]}, res_total={r["res_total"]}')
    print(f'  probs: hs={r["prob_home_spread"]}, as={r["prob_away_spread"]}, ov={r["prob_over"]}, un={r["prob_under"]}, hm={r["prob_home_ml"]}, am={r["prob_away_ml"]}')