import sys
sys.path.insert(0, '.')

import sqlite3
from model_engine import project, market_probabilities, build_market_rows, build_features, devig_worst_case_2way, shrink_to_market, DEFAULT_WEIGHTS, LEAGUE_DEFAULTS
from analytics_service import analyze_game, _primary_market_picks
from database import Database
from config import DB_PATH

db = Database(DB_PATH)

# Get scheduled games for today
games = db.get_games('2026-11-27', days=1)
scheduled = [g for g in games if g.get('status') == 'Scheduled']

print(f"=== DIAGNOSTIC: {len(scheduled)} scheduled games for 2026-11-27 ===\n")

for game in scheduled:
    game_id = game['game_id']
    home = game['home_abbr']
    away = game['away_abbr']
    
    print(f"\n{'='*80}")
    print(f"GAME: {away} @ {home}  (game_id: {game_id})")
    print(f"{'='*80}")
    
    # Get team stats
    home_stats = db.get_team_stats(home, '2026-11-27') or {}
    away_stats = db.get_team_stats(away, '2026-11-27') or {}
    
    # Get injuries
    injuries = db.get_latest_injuries(str(game_id))
    
    # Get market lines
    raw_lines = db.get_market_lines(str(game_id))
    print(f"\n--- RAW MARKET LINES ---")
    for k, v in raw_lines.items():
        if v.get('line') is not None or v.get('odds') is not None:
            print(f"  {k}: line={v.get('line')}, odds={v.get('odds')}, odds_input={v.get('odds_input')}, source={v.get('source')}")
    
    # Build features
    from analytics_service import _market_inputs
    lines, odds = _market_inputs(raw_lines)
    print(f"\n--- PROCESSED LINES (for model) ---")
    for k, v in lines.items():
        print(f"  {k}: {v}")
    print(f"  odds keys: {list(odds.keys())}")
    
    # Build features
    feature_game = dict(game)
    feature_game['home_rest'] = home_stats.get('rest_days', game.get('home_rest'))
    feature_game['away_rest'] = away_stats.get('rest_days', game.get('away_rest'))
    feature_game['home_b2b'] = home_stats.get('b2b', game.get('home_b2b', 0))
    feature_game['away_b2b'] = away_stats.get('b2b', game.get('away_b2b', 0))
    
    features = build_features(home_stats, away_stats, feature_game, injuries, DEFAULT_WEIGHTS)
    proj = project(features, DEFAULT_WEIGHTS)
    
    print(f"\n--- PROJECTION ---")
    print(f"  home_pts: {proj['home_pts']:.2f}")
    print(f"  away_pts: {proj['away_pts']:.2f}")
    print(f"  exp_margin (home-away): {proj['exp_margin']:.2f}")
    print(f"  exp_total: {proj['exp_total']:.2f}")
    print(f"  possessions: {proj['possessions']:.2f}")
    
    # Market probabilities
    probs = market_probabilities(proj, lines, DEFAULT_WEIGHTS)
    print(f"\n--- MARKET PROBABILITIES (pre-shrinkage) ---")
    print(f"  ml_home: {probs.get('ml_home', 0):.4f}  ml_away: {probs.get('ml_away', 0):.4f}")
    print(f"  spread_home: {probs.get('spread_home', 0):.4f}  spread_away: {probs.get('spread_away', 0):.4f}")
    print(f"  over: {probs.get('over', 0):.4f}  under: {probs.get('under', 0):.4f}")
    print(f"  spread_line: {probs['lines'].get('spread_home')}")
    print(f"  total_line: {probs['lines'].get('total')}")
    
    # Build market rows (with shrinkage)
    market_rows = build_market_rows(proj, probs, odds, DEFAULT_WEIGHTS)
    
    print(f"\n--- MARKET ROWS (post-shrinkage, with EV) ---")
    for row in market_rows:
        if row.get('odds'):
            p_raw = probs.get(row['key'].replace(':', '_').replace(':', '_'), 0)
            p_mkt = row.get('p_mkt_novig', 0)
            p_final = row.get('prob', 0)
            ev = row.get('ev_pct')
            edge_novig = row.get('edge_novig')
            if ev is not None:
                ev_str = f"{ev:+.2f}%"
            else:
                ev_str = "None"
            if edge_novig is not None:
                edge_str = f"{edge_novig*100:+.2f}"
            else:
                edge_str = "None"
            print(f"  {row['key']:20s} | odds={row['odds']:.2f} ({row['odds_input']}) | p_raw={p_raw:.4f} p_mkt={p_mkt:.4f} p_final={p_final:.4f} | edge_novig={edge_str} | ev_pct={ev_str} | label={row['label']}")
    
    # Show picks from analysis
    print(f"\n--- ANALYSIS PICKS ---")
    analysis = analyze_game(db, game)
    for pick in analysis.get('picks', []):
        print(f"  {pick['title']}: {pick['conclusion']} | conf={pick['confidence']} | prob={pick.get('probability')}")
    
    # Primary picks
    print(f"\n--- PRIMARY PICKS (Top 2) ---")
    primary = _primary_market_picks(analysis.get('picks', []), analysis.get('projection', {}))
    for p in primary:
        print(f"  {p['title']}: {p['conclusion']} | support={p.get('support_score')}")

db.close()