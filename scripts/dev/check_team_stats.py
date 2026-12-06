import sqlite3
c = sqlite3.connect('nba_analytics.db')
teams = ["MEM","DET","DEN","PHI","CHA","BOS","ORL","DAL","NYK","MIL","LAL","NOP","BKN","OKC","SAC","PHX","MIN","IND","ATL","TOR","SAS"]
for t in teams:
    rows = c.execute('SELECT as_of_date, ortg, drtg, pace FROM team_stats WHERE team_abbr=? AND as_of_date<="2026-12-02" ORDER BY as_of_date DESC LIMIT 3', (t,)).fetchall()
    print(f'{t}:')
    for r in rows:
        print(f'  {r}')
    print()