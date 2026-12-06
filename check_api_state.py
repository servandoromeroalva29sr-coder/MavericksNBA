import json, urllib.request
response = urllib.request.urlopen('http://127.0.0.1:8765/api/state?date=2026-12-02')
data = json.loads(response.read().decode())
for g in data.get('games', []):
    print(f'{g.get("game_id")}: {g.get("away_abbr")} @ {g.get("home_abbr")} | status={g.get("status")} | two_picks={len(g.get("two_picks", []))} | total_line={g.get("total_line")} | spread_line={g.get("spread_line")} | ml_home={g.get("ml_home_odds")}, ml_away={g.get("ml_away_odds")}')
    settlement = g.get('settlement')
    if settlement:
        print(f'  settlement: hits={settlement.get("hits")}, evaluated={settlement.get("evaluated")}')
        for outcome in settlement.get('outcomes', []):
            print(f'    - {settlement.get("game_id", "")} outcome: {outcome.get("market")} {p.get("selection")} -> {p.get("result")}')
