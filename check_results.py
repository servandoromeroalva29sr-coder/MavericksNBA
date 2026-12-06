import json, urllib.request
response = urllib.request.urlopen('https://mavericks-nba.fly.dev/api/state?date=2026-12-02')
data = json.loads(response.read().decode())
for g in data.get('games', []):
    if g.get('status') == 'Final':
        settlement = g.get('settlement')
        if settlement:
            print(f'{g.get("away")} @ {g.get("home")}: hits={settlement.get("hits")}, evaluated={settlement.get("evaluated")}, outcomes={len(settlement.get("outcomes", []))}')