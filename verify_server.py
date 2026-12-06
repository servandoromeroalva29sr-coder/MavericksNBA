import urllib.request
import json

try:
    req = urllib.request.Request('http://127.0.0.1:8765/', timeout=10)
    response = urllib.request.urlopen(req, timeout=30)
    data = json.loads(response.read().decode())
    print('SERVIDOR LOCAL RESPONDIENDO - Puerto 8765 OK')
    print(f'Games: {len(data.get("games", []))}')
    print('Read-only:', data.get('read_only'))
except Exception as e:
    print(f'Error conectando al servidor local: {e}')

try:
    req = urllib.request.Request('https://mavericks-nba.fly.dev/api/state?days=2')
    response = urllib.request.urlopen(req, timeout=30)
    data = json.loads(response.read().decode())
    print('Producción (Fly.io) respondiendo: OK')
    print('Games:', len(data.get('games', [])))
except Exception as e:
    print(f'Error en producción: {e}')