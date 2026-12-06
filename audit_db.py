import sqlite3

c = sqlite3.connect(r"C:\Users\Jose\Documents\NBA PREDICCION\nba_analytics.db")
c.row_factory = sqlite3.Row

print("=== TABLES ===")
tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
print(tables)

print("\n=== games schema ===")
for r in c.execute("PRAGMA table_info(games)"):
    print(" ", r[1], r[2])

print("\n=== team_stats schema ===")
for r in c.execute("PRAGMA table_info(team_stats)"):
    print(" ", r[1], r[2])

print("\n=== predictions schema ===")
for r in c.execute("PRAGMA table_info(predictions)"):
    print(" ", r[1], r[2])

print("\n=== games sample (5) ===")
for r in c.execute("SELECT * FROM games LIMIT 3"):
    print(" ", dict(r))

print("\n=== team_stats sample (5) ===")
for r in c.execute("SELECT * FROM team_stats LIMIT 5"):
    print(" ", dict(r))

print("\n=== predictions sample (5) ===")
for r in c.execute("SELECT * FROM predictions LIMIT 5"):
    print(" ", dict(r))

c.close()