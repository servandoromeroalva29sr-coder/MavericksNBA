import json, urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/api/state?date=2026-12-02')
data = json.loads(response.read().decode())
for g in data.get('games', []):
    if g.get('status') == 'Final':
        print(f'{g.get("away")} @ {g.get("home")}: total_odds={g.get("total_odds")}, spread_odds={g.get("spread_odds")}, ml_home_odds={g.get("ml_home_odds")}, ml_away_odds={g.get("ml_away_odds")}')