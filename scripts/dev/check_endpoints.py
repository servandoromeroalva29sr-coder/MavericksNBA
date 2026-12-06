import json, urllib.request

endpoints = [
    '/api/state',
    '/api/health',
    '/api/agents',
    '/api/pick_performance',
    '/api/learning_insights',
    '/api/daily_learning?date=2026-12-01',
    '/api/daily_learning',
]

for ep in endpoints:
    try:
        response = urllib.request.urlopen('http://127.0.0.1:8765' + ep)
        data = json.loads(response.read().decode())
        print('OK', ep, '->', response.status)
    except Exception as e:
        print('FAIL', ep, '->', e)