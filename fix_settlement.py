import sys
sys.path.insert(0, 'C:/Users/Jose/Documents/NBA PREDICCION')
from database import Database
from training_engine import settle_market_result
import sqlite3

db = Database()
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

# Get games that need re-settlement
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
    game_id = r['game_id']
    hs = r['home_score']
    as_ = r['away_score']
    margin = hs - as_
    total = hs + as_
    
    spread_line = r['spread_line']
    total_line = r['total_line']
    
    p_home_spread = r['prob_home_spread']
    p_away_spread = r['prob_away_spread']
    p_over = r['prob_over']
    p_under = r['prob_under']
    p_home_ml = r['prob_home_ml']
    p_away_ml = r['prob_away_ml']
    
    print(f'\nProcessing {game_id}: {r["away_abbr"]} @ {r["home_abbr"]} | Score: {as_}-{hs}')
    print(f'  margin={margin}, total={total}, spread_line={spread_line}, total_line={total_line}')
    
    # ML
    res_ml = settle_market_result(
        p_home_ml if p_home_ml >= 0.5 else p_away_ml,
        margin, None, "home" if p_home_ml >= 0.5 else "away", "ml"
    )
    print(f'  ML: {res_ml}')
    
    # Spread
    res_spread = None
    if r['spread_line'] is not None:
        spread_home = r['spread_line']
        spread_selection = "home" if r['prob_home_spread'] >= r['prob_away_spread'] else "away"
        spread_selection_line = spread_home if r['prob_home_spread'] >= r['prob_away_spread'] else -spread_home
        spread_prob = r['prob_home_spread'] if r['prob_home_spread'] >= r['prob_away_spread'] else r['prob_away_spread']
        res_spread = settle_market_result(
            spread_prob, margin, spread_selection_line, spread_selection, "spread"
        )
        print(f'  Spread: selection={spread_selection}, line={spread_selection_line}, prob={spread_prob}, result={res_spread}')
    
    # Total
    res_total = None
    if r['total_line'] is not None:
        total_line = r['total_line']
        total_sel = "over" if r['prob_over'] >= r['prob_under'] else "under"
        total_prob = r['prob_over'] if r['prob_over'] >= r['prob_under'] else r['prob_under']
        res_total = settle_market_result(
            total_prob, r['away_score'] + r['home_score'], total_line, total_sel, "total"
        )
        print(f'  Total: selection={total_sel}, line={total_line}, prob={total_prob}, result={res_total}')
    
    # Update database
    c = sqlite3.connect('nba_analytics.db')
    c.execute(
        "UPDATE predictions SET res_spread=?, res_total=? WHERE game_id=?",
        (res_spread, res_total, game_id)
    )
    c.commit()
    print(f'  Updated!')

print('\nDone!')