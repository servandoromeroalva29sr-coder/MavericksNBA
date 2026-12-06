import urllib.request
import json

# Check agents endpoint
url = 'https://mavericks-nba.fly.dev/api/agents'
try:
    req = urllib.request.Request(url)
    response = urllib.request.urlopen(req, timeout=10)
    data = json.loads(response.read().decode())
    print('OK', url)
    for a in data.get('agents', []):
        print(f"  {a['id']}: {a['activity'].get('detail', '')[:80]}...")
except Exception as e:
    print('ERROR', url, ':', e)