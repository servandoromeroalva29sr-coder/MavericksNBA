import urllib.request
import json
try:
    req = urllib.request.Request('https://mavericks-nba.fly.dev/api/state?game_id=401910061')
    response = urllib.request.urlopen(req, timeout=30)
    data = json.loads(response.read().decode())
    selected = data.get('selected')
    if selected:
        tp = selected.get('two_picks', [])
        for i, p in enumerate(tp):
            exp = p.get('explanation', '')
            with open('exp_' + str(i) + '.txt', 'w', encoding='utf-8') as f:
                f.write(exp)
            print('Pick', i, ':', p.get('market'), p.get('selection'), '-', p.get('label'))
            print('  Explanation length:', len(exp))
except Exception as e:
    print('Error:', e)