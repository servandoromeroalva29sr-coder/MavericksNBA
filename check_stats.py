import sqlite3
c = sqlite3.connect('nba_analytics.db')
rows = c.execute('SELECT team_abbr, ortg, drtg, pace, efg_pct, tov_pct, orb_pct, ft_rate FROM team_stats WHERE team_abbr IN ("MEM","DET","DEN","PHI","CHA","BOS") ORDER BY team_abbr, as_of_date').fetchall()
for r in rows:
    print(r)