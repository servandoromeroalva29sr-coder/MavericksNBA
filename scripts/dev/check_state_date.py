import json, urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/api/state')
data = json.loads(response.read().decode())
print('Current date in state:', data.get('date'))
print('Daily learning date:', data.get('daily_learning', {}).get('date'))
print('Days param:', data.get('days'))
print()
print('Games in state:', len(data.get('games', [])))
for g in data.get('games', [])[:5]:
    print(f'  {g.get("game_id")}: {g.get("away")} @ {g.get("home")} - {g.get("status")}')