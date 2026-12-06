import json, urllib.request
response = urllib.request.urlopen('https://mavericks-nba.fly.dev/api/state')
data = json.loads(response.read().decode())
print('Current date:', data.get('date'))
print('Days:', data.get('days'))
print('Total games:', len(data.get('games', [])))
for g in data.get('games', []):
    print(f'{g.get("away")} @ {g.get("home")}: status={g.get("status")}, two_picks={len(g.get("two_picks", []))}, total_line={g.get("total_line")}, spread_line={g.get("spread_line")}, ml_home_odds={g.get("ml_home_odds")}, ml_away_odds={g.get("ml_away_odds")}')