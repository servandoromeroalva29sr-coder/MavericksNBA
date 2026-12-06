import json, urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/api/state?date=2026-12-02')
data = json.loads(response.read().decode())
for g in data.get('games', []):
    if g.get('status') == 'Final':
        tp = g.get('two_picks', [])
        if tp:
            print(f'{g.get("away")} @ {g.get("home")}: {len(tp)} picks')
            for p in tp:
                print(f'  {p["market"]}: {p["label"]} (line={p.get("line")}, odds={p.get("odds")}, prob={p.get("prob")})')