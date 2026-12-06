import json, urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/api/state?date=2026-12-02')
data = json.loads(response.read().decode())
print('API Status:', response.status)
print('Games count:', len(data.get('games', [])))
for g in data.get('games', []):
    tp = g.get('two_picks', [])
    print(f'{g.get("game_id")}: {g.get("away_abbr")} @ {g.get("home_abbr")} | status={g.get("status")} | picks={len(tp)}')
    for p in tp:
        print(f'  - {p.get("market")}: {p.get("selection")} | line={p.get("line")} | odds={p.get("odds")} | prob={p.get("probability")} | ev={p.get("ev")}')