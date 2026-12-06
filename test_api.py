import os
import subprocess
import time
import urllib.request
import json

os.environ['MAVERICKS_READ_ONLY'] = '0'
os.environ['MAVERICKS_NO_BROWSER'] = '1'
os.environ['MAVERICKS_DB'] = 'nba_analytics.db'

proc = subprocess.Popen(['python', 'main.py'], stdout=subprocess.PIPE, stderr=subprocess.PIPE)

time.sleep(5)

try:
    req = urllib.request.Request('http://127.0.0.1:8765/api/state?days=2')
    response = urllib.request.urlopen(req, timeout=30)
    data = json.loads(response.read().decode())
    for g in data.get('games', [])[:3]:
        print('Game:', g.get('away_abbr'), '@', g.get('home_abbr'))
        print('  Status:', g.get('status'))
        print('  primary_picks:', len(g.get('primary_picks', [])))
        print('  picks:', len(g.get('picks', [])))
        print('  two_picks:', g.get('two_picks'))
        if 'projection' in g:
            print('  projection keys:', list(g['projection'].keys()))
        if 'markets' in g:
            print('  markets:', len(g['markets']))
        print()
except Exception as e:
    print('Error:', e)
finally:
    proc.terminate()