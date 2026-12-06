import json, urllib.request
try:
    response = urllib.request.urlopen('http://127.0.0.1:8765/api/state?date=2026-12-02', timeout=5)
    data = json.loads(response.read().decode())
    print('State endpoint OK:', response.status)
    print('Games:', len(data.get('games', [])))
    for g in data.get('games', []):
        tp = g.get('two_picks', [])
        print(f'  {g.get("game_id")}: {g.get("away_abbr")} @ {g.get("home_abbr")} | status={g.get("status")} | picks={len(tp)}')
except Exception as e:
    print(f'Error: {e}')