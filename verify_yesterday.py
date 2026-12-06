import json, urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/api/state?date=2026-12-02')
data = json.loads(response.read().decode())
print('Date:', data.get('date'))
print('Games:', len(data.get('games', [])))
for g in data.get('games', []):
    tp = g.get('two_picks', [])
    if tp:
        print(f'{g.get("game_id")}: {g.get("away")} @ {g.get("home")} - {g.get("status")} - two_picks: {len(tp)}')
        for p in tp:
            print(f'  {p["market"]}: {p["label"]} (prob={p["prob"]:.2f}, line={p.get("line")}, odds={p.get("odds")})')