import sqlite3
conn = sqlite3.connect('nba_analytics.db')
c = conn.cursor()

tables = ['games', 'predictions', 'injuries_log', 'market_lines', 'team_stats', 'box_scores', 'market_lines_history', 'market_lines_history']

for table in tables:
    c.execute(f"SELECT COUNT(*) FROM {table}")
    count = c.fetchone()[0]
    print(f"{table}: {count:,} rows")

# Check injuries_log size
c.execute("SELECT COUNT(*) FROM injuries_log WHERE snapshot_date < '2026-11-01'")
old_injuries = c.fetchone()[0]
print(f"Old injuries (< 2026-11-01): {old_injuries:,}")

# Check market_lines_history size
c.execute("SELECT COUNT(*) FROM market_lines_history")
mlh_count = c.fetchone()[0]
print(f"market_lines_history: {mlh_count:,} rows")

# Check database page count
c.execute("PRAGMA page_count")
pages = c.fetchone()[0]
c.execute("PRAGMA page_size")
page_size = c.fetchone()[0]
print(f"Pages: {pages:,}, Page size: {page_size}, Total size: {pages * page_size / 1024 / 1024:.1f} MB")

conn.close()