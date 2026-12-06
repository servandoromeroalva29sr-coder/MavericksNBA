import json, urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/api/learning_insights')
data = json.loads(response.read().decode())
print('Learning insights date:', data.get('date'))
print('Lessons:', len(data.get('lessons', [])))
for l in data.get('lessons', [])[:3]:
    print(f'  {l.get("matchup")}: {l.get("date")} - {l.get("pick")} - {l.get("result")}')