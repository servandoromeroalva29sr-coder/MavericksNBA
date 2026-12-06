import sqlite3
c = sqlite3.connect('nba_analytics.db')
c.row_factory = sqlite3.Row

# Check the market_lines for the games that need backfill
game_ids = ['401910068', '401910069', '401910070', '401910071']
for game_id in game_ids:
    lines = c.execute('SELECT market, selection, line, odds, is_opening, is_closing FROM market_lines WHERE game_id = ?', (game_id,)).fetchall()
    print(f'Game {game_id}:')
    for l in lines:
        print(f'  {l["market"]}:{l["selection"]} = line={l["line"]}, odds={l["odds"]}, opening={l["is_opening"]}, closing={l["is_closing"]}')
    print()