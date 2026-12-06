import json, urllib.request

response = urllib.request.urlopen('http://127.0.0.1:8765/api/state?date=2026-12-02')
data = json.loads(response.read().decode())
print('=== API Response for 2026-12-02 ===')
print(f'Date: {data.get("date")}')
print(f'Games count: {len(data.get("games", []))}')
print()
for g in data.get('games', []):
    tp = g.get('two_picks', [])
    print(f'{g.get("game_id")}: {g.get("away_abbr")} @ {g.get("home_abbr")} | status={g.get("status")} | total_line={g.get("total_line")} | spread_line={g.get("spread_line")} | picks={len(tp)}')
    for p in tp:
        print(f'  - {p.get("market")}: {p.get("selection")} | line={p.get("line")} | odds={p.get("odds")} | prob={p.get("probability")} | ev={p.get("ev")}')
print()
print('=== Checking for missing lines or odds ===')
for g in data.get('games', []):
    issues = []
    if not g.get('spread_line'):
        print(f'  WARNING: {g.get("game_id")} - missing spread_line!')
    if g.get('total_line') is None:
        print(f'  {g.get("game_id")}: total_line is None!')
    if not tp:
        print(f'  {g.get("game_id")}: NO PICKS!')
    elif len(tp) != 2:
        print(f'  {g.get("game_id")}: WARNING - has {len(tp)} picks instead of 2!')