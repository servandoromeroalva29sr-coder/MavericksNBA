import json, urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/api/state?date=2026-12-02')
data = json.loads(response.read().decode())
for g in data.get('games', [])[:3]:
    print('Game:', g.get('game_id'))
    print('  markets:', g.get('markets') is not None)
    print('  markets length:', len(g.get('markets', [])))
    if g.get('markets'):
        over = [m for m in g['markets'] if m.get('market') == 'total' and m.get('selection') == 'over']
        under = [m for m in g['markets'] if m.get('market') == 'total' and m.get('selection') == 'under']
        print('  over:', over[0] if over else None)
        print('  under:', under[0] if under else None)
    print()