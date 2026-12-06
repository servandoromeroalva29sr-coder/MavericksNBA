import urllib.request
import json

# Test local API
req = urllib.request.Request('http://127.0.0.1:8765/api/state?days=2')
response = urllib.request.urlopen(req, timeout=30)
data = json.loads(response.read().decode())
print('Games:', len(data.get('games', [])))
for g in data.get('games', [])[:3]:
    print('Game:', g.get('away_abbr'), '@', g.get('home_abbr'))
    print('  Status:', g.get('status'))
    print('  Has lineups:', 'lineups' in g)
    print('  Lineups away:', len(g.get('lineups', {}).get('away', [])))
    print('  Lineups home:', len(g.get('lineups', {}).get('home', [])))
    print('  Injuries:', len(g.get('injuries', [])))
    print('  Markets:', len(g.get('markets', [])))
    print('  Projection keys:', list(g.get('projection', {}).keys()))
    print()