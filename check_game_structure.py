import json, urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/api/state?date=2026-12-02')
data = json.loads(response.read().decode())
for g in data.get('games', []):
    print(f'{g.get("game_id")}: status={g.get("status")}, two_picks={g.get("two_picks")}, analysis={g.get("analysis") is not None}')