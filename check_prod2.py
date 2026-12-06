import urllib.request
import json

# Check production performance endpoint which should show settled predictions
url = 'https://mavericks-nba.fly.dev/api/pick_performance?days=30'
try:
    req = urllib.request.Request(url)
    response = urllib.request.urlopen(req, timeout=30)
    data = json.loads(response.read().decode())
    print('Has data:', data.get('has_data'))
    if data.get('has_data'):
        print('Games:', len(data.get('games', [])))
        for g in data.get('games', [])[:5]:
            print('  Game:', g.get('game_id'), g.get('matchup'), g.get('date'))
            for m in g.get('markets', []):
                print('    Market:', m.get('market'), m.get('selection'), m.get('result'))
except Exception as e:
    print('Error:', e)

# Check daily learning
url2 = 'https://mavericks-nba.fly.dev/api/daily_learning'
try:
    req = urllib.request.Request(url2)
    response = urllib.request.urlopen(req, timeout=30)
    data = json.loads(response.read().decode())
    print('\nDaily learning has_data:', data.get('has_data'))
    if data.get('has_data'):
        print('Date:', data.get('date'))
        print('Total games:', data.get('summary', {}).get('total_games'))
except Exception as e:
    print('Daily learning error:', e)