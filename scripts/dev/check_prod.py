import json, urllib.request
response = urllib.request.urlopen('https://mavericks-nba.fly.dev/api/state?date=2026-12-02')
data = json.loads(response.read().decode())
print('=== Production API Response ===')
print(f'Date: {data.get("date")}')
print(f'Read Only: {data.get("read_only")}')
print(f'Games count: {len(data.get("games", []))}')
print()
for g in data.get('games', []):
    print(f'{g.get("game_id")}: {g.get("away_abbr")} @ {g.get("home_abbr")} | Score: {g.get("away_score")}-{g.get("home_score")} | Status: {g.get("status")}')
    print(f'  tpicks count: {len(g.get("two_picks", []))}')