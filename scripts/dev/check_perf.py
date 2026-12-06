import json, urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/api/state')
data = json.loads(response.read().decode())
perf = data.get('performance', {})
print('Performance detail keys:', list(perf.get('detail', {}).keys()))
print('Recent games:', len(perf.get('recent', [])))
for g in perf.get('recent', [])[:5]:
    print(f'  {g.get("date")}: {g.get("matchup")} - {g.get("score")} - {g.get("hits")}/{g.get("evaluated")}')