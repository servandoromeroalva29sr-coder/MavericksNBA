import urllib.request
import json

try:
    req = urllib.request.Request('https://mavericks-nba.fly.dev/api/state?days=2')
    response = urllib.request.urlopen(req, timeout=30)
    data = json.loads(response.read().decode())
    print('Games:', len(data.get('games', [])))
    print('Last sync:', data.get('data', {}).get('last_sync'))
    print('Read-only:', data.get('read_only'))
    for g in data.get('games', [])[:3]:
        print('Game:', g.get('away_abbr'), '@', g.get('home_abbr'))
        print('  Status:', g.get('status'))
        print('  primary_picks:', len(g.get('primary_picks', [])))
        print('  picks:', len(g.get('picks', [])))
        print('  two_picks:', g.get('two_picks'))
        print()
except Exception as e:
    print('Error:', e)