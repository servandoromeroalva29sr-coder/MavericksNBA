import urllib.request
import json

urls = [
    'https://mavericks-nba.fly.dev/api/learning_insights',
    'https://mavericks-nba.fly.dev/api/agents?ask=ORACLE',
]

for url in urls:
    try:
        req = urllib.request.Request(url)
        response = urllib.request.urlopen(req, timeout=10)
        data = json.loads(response.read().decode())
        print('OK', url)
        print(json.dumps(data, indent=2)[:800])
        print()
    except Exception as e:
        print('ERROR', url, ':', e)
        print()