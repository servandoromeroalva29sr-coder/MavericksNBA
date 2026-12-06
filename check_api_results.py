import json, urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/api/state?date=2026-12-02')
data = json.loads(response.read().decode())
for g in data.get('games', []):
    if g.get('status') == 'Final':
        print(f'{g.get("away")} @ {g.get("home")}: res_ml={g.get("res_ml")}, res_spread={g.get("res_spread")}, res_total={g.get("res_total")}')