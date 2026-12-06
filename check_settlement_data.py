import json, urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/api/state?date=2026-12-02')
data = json.loads(response.read().decode())
for g in data.get('games', []):
    if g.get('status') == 'Final':
        settlement = g.get('settlement')
        if settlement:
            print(f'{g.get("away")} @ {g.get("home")}:')
            print(f'  settlement: {settlement}')
            print()