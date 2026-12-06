import sqlite3
c = sqlite3.connect("C:/Users/Jose/Documents/NBA PREDICCION/nba_analytics.db")
# Check all tables
tables = c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
print("Tables:", [t[0] for t in tables])
# Check index
idx = c.execute("SELECT name FROM sqlite_master WHERE type='index' AND name LIKE '%ai_cache%'").fetchall()
print("Indexes:", [i[0] for i in idx])
