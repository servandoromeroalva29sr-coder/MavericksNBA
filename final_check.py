import json, urllib.request
response = urllib.request.urlopen('https://mavericks-nba.fly.dev/api/state')
data = json.loads(response.read().decode())
print('=== SYSTEM STATE ===')
print('App:', data.get('app_name'))
print('Date:', data.get('date'))
print('Days:', data.get('days'))
print('Games:', len(data.get('games', [])))
print('Day Summary:', data.get('day_summary'))
print('Read Only:', data.get('read_only'))
print('Performance n_games:', data.get('performance', {}).get('detail', {}).get('n'))
print('Daily Learning:', data.get('daily_learning', {}).get('date'))
print('Learning Insights:', len(data.get('learning_insights', {}).get('lessons', [])))
print('Parlays:', len(data.get('parlays', [])))
print('Training Samples:', data.get('training_samples'))
print('Daily Top3:', len(data.get('daily_top3') or []))
print('Daily Parley:', data.get('daily_parlay'))
print()
print('=== SETTLEMENT DATA ===')
for g in data.get('games', []):
    if g.get('status') == 'Final':
        settlement = g.get('settlement')
        if settlement:
            print(f'{g.get("away")} @ {g.get("home")}: hits={settlement.get("hits")}, evaluated={settlement.get("evaluated")}, outcomes={len(settlement.get("outcomes", []))}')