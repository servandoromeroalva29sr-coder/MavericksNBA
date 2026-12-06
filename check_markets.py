import json, urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/api/state?date=2026-12-02')
data = json.loads(response.read().decode())
for g in data.get('games', []):
    print('Game:', g.get('game_id'))
    print('  markets:', g.get('markets'))
    print('  markets type:', type(g.get('markets')))
    print('  markets length:', len(g.get('markets', [])))
    print()