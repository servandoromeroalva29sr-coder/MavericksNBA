import urllib.request
import json

# Check health endpoint
url = 'https://mavericks-nba.fly.dev/api/health'
try:
    req = urllib.request.Request(url)
    response = urllib.request.urlopen(req, timeout=10)
    data = json.loads(response.read().decode())
    print('Health OK:', data)
except Exception as e:
    print('Health ERROR:', e)

# Check pick performance endpoint
url = 'https://mavericks-nba.fly.dev/api/pick_performance'
try:
    req = urllib.request.Request(url)
    response = urllib.request.urlopen(req, timeout=10)
    data = json.loads(response.read().decode())
    print('Pick Performance OK:', 'has_data' in data)
except Exception as e:
    print('Pick Performance ERROR:', e)

# Check daily learning endpoint
url = 'https://mavericks-nba.fly.dev/api/daily_learning'
try:
    req = urllib.request.Request(url)
    response = urllib.request.urlopen(req, timeout=10)
    data = json.loads(response.read().decode())
    print('Daily Learning OK:', data.get('has_data'))
except Exception as e:
    print('Daily Learning ERROR:', e)