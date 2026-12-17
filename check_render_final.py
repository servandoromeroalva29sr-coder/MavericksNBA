import json
with open(r"C:\Users\Jose\AppData\Local\Temp\kilo\render_check.json", "r", encoding="utf-8") as f:
    d = json.load(f)
games = d.get("games") or []
print(f"Total juegos: {len(games)}")
for g in games[:3]:
    print(f"  {g.get('away_abbr')}@{g.get('home_abbr')} time={g.get('time')} status={g.get('status')}")
    pp = g.get("primary_picks") or []
    tp = g.get("two_picks") or []
    print(f"  primary_picks: {[(p.get('market'), p.get('selection')) for p in pp]}")
    print(f"  two_picks: {[(p.get('market'), p.get('selection')) for p in tp]}")
print(f"\nSelected: {d.get('selected', {}).get('away_abbr')}@{d.get('selected', {}).get('home_abbr')}")
print(f"Last sync: {(d.get('data') or {}).get('last_sync')}")