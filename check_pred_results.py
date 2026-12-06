import json, urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/api/state?date=2026-12-02')
data = json.loads(response.read().decode())
for g in data.get('games', []):
    if g.get('status') == 'Final':
        pred = g.get('prediction')
        if pred:
            print(f'{g.get("away")} @ {g.get("home")}: res_ml={pred.get("res_ml")}, res_spread={pred.get("res_spread")}, res_total={pred.get("res_total")}')