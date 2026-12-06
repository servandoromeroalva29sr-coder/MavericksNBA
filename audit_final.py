import json, urllib.request

response = urllib.request.urlopen('http://127.0.0.1:8765/api/state?date=2026-12-02')
data = json.loads(response.read().decode())

print("="*80)
print("AUDITING MAVERICKS - 2026-12-02")
print("="*80)

for g in data.get('games', []):
    tp = g.get('two_picks', [])
    print(f'{g.get("game_id")}: {g.get("away_abbr")} @ {g.get("home_abbr")} | Status: {g.get("status")} | Picks: {len(tp)}')
    for p in tp:
        print(f'    - {p.get("market")}: {p.get("selection")} | line={p.get("line")} | odds={p.get("odds")} | prob={p.get("probability")} | ev={p.get("ev")}')

print()
print("="*80)
print("COMPLIANCE CHECKS:")
print("="*80)

# Check 1: All games have exactly 2 picks
all_have_2_picks = True
for g in data.get('games', []):
    tp = g.get('two_picks', [])
    if len(tp) != 2:
        print(f"  WARNING: {g.get('game_id')} has {len(tp)} picks instead of 2!")
        all_have_2_picks = False

if all_have_2_picks:
    print("OK: All games have exactly 2 picks")
else:
    print("WARNING: Some games do not have exactly 2 picks!")

print()
print("="*80)
print("AUDIT COMPLETE")
print("="*80)