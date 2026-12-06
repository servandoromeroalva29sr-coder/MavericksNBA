import json, urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/api/state?date=2026-12-02')
data = json.loads(response.read().decode())
for g in data.get('games', []):
    print(f'{g.get("game_id")}: {g.get("away_abbr")} @ {g.get("home_abbr")}: status={g.get("status")}, two_picks={len(g.get("two_picks", []))}')