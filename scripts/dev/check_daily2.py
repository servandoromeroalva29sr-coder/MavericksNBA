import json, urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/api/daily_learning?date=2026-12-02')
data = json.loads(response.read().decode())
print('Daily learning date:', data.get('date'))
print('Has data:', data.get('has_data'))
print('Games:', len(data.get('games', [])))
for g in data.get('games', []):
    print(f'  {g.get("matchup")}: {g.get("score")} - ML: {g.get("ml_result")}, SPR: {g.get("spread_result")}, O/U: {g.get("total_result")}')