import json, urllib.request

try:
    response = urllib.request.urlopen('http://127.0.0.1:8765/api/state?date=2026-12-02')
    data = json.loads(response.read().decode())
    print('State endpoint OK:', response.status)
    print('  Games:', len(data.get('games', [])))
    print('  Date:', data.get('date'))
    print('  Read-only:', data.get('read_only'))
    print('  Games:')
    for g in data.get('games', [])[:5]:
        tp = g.get('two_picks', [])
        print(f'  - {g.get("away_abbr")} @ {g.get("home_abbr")}: status={g.get("status")}, picks={len(tp)}')
except Exception as e:
    print('Error:', type(e).__name__, '-', str(e))