import json, urllib.request
response = urllib.request.urlopen('https://mavericks-nba.fly.dev/api/state?date=2026-12-02')
data = json.loads(response.read().decode())
for g in data.get('games', []):
    print(g.get('away') + ' @ ' + g.get('home') + ': status=' + str(g.get('status')) + ', settlement=' + str(g.get('settlement')))