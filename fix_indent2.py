with open('web_app.py', 'rb') as f:
    content = f.read()

# Fix the indentation for the if today_games: block
# The block starts at 'if today_games:' and should be at 16 spaces (4 levels)
# Current: 'if today_games:' at 8 spaces, content at 24 spaces
# Should be: 'if today_games:' at 16 spaces, content at 20 spaces

old = b'                if today_games:\r\n                        ro = _get_ro_adapter()'
new = b'                if today_games:\r\n                    ro = _get_ro_adapter()'
content = content.replace(old, new)

# Also fix the inner content indentation (24 -> 20 spaces)
old2 = b'                        top3_picks = []\r\n                        for game in today_games:'
new2 = b'                    top3_picks = []\r\n                    for game in today_games:'
content = content.replace(old2, new2)

# Fix the analysis line
old3 = b'                            analysis = _cached_analyze(self.db, game, ro_adapter=ro)'
new3 = b'                        analysis = _cached_analyze(self.db, game, ro_adapter=ro)'
content = content.replace(old3, new3)

# Fix the for mkt line
old4 = b'                            for mkt in analysis.get("markets", []):\r\n                                if mkt.get("ev_pct") is not None and mkt.get("ev_pct", 0) > 0:'
new4 = b'                        for mkt in analysis.get("markets", []):\r\n                            if mkt.get("ev_pct") is not None and mkt.get("ev_pct", 0) > 0:'
content = content.replace(old4, new4)

# Fix the top3_picks.append block
old5 = b'                                    top3_picks.append({\r\n                                        "game_id": game["game_id"],'
new5 = b'                            top3_picks.append({\r\n                                "game_id": game["game_id"],'
content = content.replace(old5, new5)

# Fix the matchup line
old6 = b'                                        "matchup": f"{game[\'away_abbr\']} @ {game[\'home_abbr\']}",'
new6 = b'                                "matchup": f"{game[\'away_abbr\']} @ {game[\'home_abbr\']}",'
content = content.replace(old6, new6)

# Fix the rest of the fields
fields = ['market', 'selection', 'label', 'prob', 'odds', 'ev_pct', 'line']
for field in fields:
    old_f = f'                                        "{field}": mkt.get("{field}"),'.encode()
    new_f = f'                                "{field}": mkt.get("{field}"),'.encode()
    content = content.replace(old_f, new_f)

# Fix the closing brace and sort line
old7 = b'                                    })\r\n                    # Ordenar por EV y tomar top 3 (uno por partido)\r\n                    top3_picks.sort(key=lambda x: x.get("ev_pct", 0), reverse=True)'
new7 = b'                            })\r\n                    # Ordenar por EV y tomar top 3 (uno por partido)\r\n                    top3_picks.sort(key=lambda x: x.get("ev_pct", 0), reverse=True)'
content = content.replace(old7, new7)

# Fix the rest of the block
old8 = b'                    seen_games = set()\r\n                    final_top3 = []\r\n                    for pick in top3_picks:\r\n                        if pick["game_id"] not in seen_games:\r\n                            seen_games.add(pick["game_id"])\r\n                            final_top3.append(pick)\r\n                        if len(final_top3) >= 3:\r\n                            break\r\n                    if final_top3:\r\n                        self.db.save_daily_top3(today_iso, final_top3)\r\n                        LOG.info("Top 3 diario guardado para %s: %d picks", today_iso, len(final_top3))'
new8 = b'                    seen_games = set()\r\n                    final_top3 = []\r\n                    for pick in top3_picks:\r\n                        if pick["game_id"] not in seen_games:\r\n                            seen_games.add(pick["game_id"])\r\n                            final_top3.append(pick)\r\n                        if len(final_top3) >= 3:\r\n                            break\r\n                    if final_top3:\r\n                        self.db.save_daily_top3(today_iso, final_top3)\r\n                        LOG.info("Top 3 diario guardado para %s: %d picks", today_iso, len(final_top3))'
content = content.replace(old8, new8)

# Fix the finalized line
old9 = b'        finalized = ['
new9 = b'            finalized = ['
content = content.replace(old9, new9)

with open('web_app.py', 'wb') as f:
    f.write(content)

print('Fixed indentation')