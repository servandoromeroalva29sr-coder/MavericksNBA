import sqlite3
c = sqlite3.connect('/app/nba_analytics.db')

# Check if market_lines table exists
ml = c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='market_lines'").fetchall()
print('market_lines table exists:', bool(ml))

if not ml:
    c.execute('''
        CREATE TABLE market_lines (
            game_id TEXT NOT NULL,
            market TEXT NOT NULL,
            selection TEXT NOT NULL,
            line REAL,
            odds REAL,
            odds_input TEXT,
            updated_at TEXT,
            source TEXT DEFAULT 'manual',
            bookmaker TEXT,
            is_manual INTEGER DEFAULT 0,
            frozen INTEGER DEFAULT 0,
            frozen_at TEXT,
            captured_at_utc TEXT,
            is_opening INTEGER DEFAULT 0,
            is_closing INTEGER DEFAULT 0,
            is_frozen INTEGER DEFAULT 0,
            PRIMARY KEY (game_id, market, selection)
        )
    ''')
    print('Created market_lines table')
else:
    # Check if columns exist
    cols = [c[1] for c in c.execute('PRAGMA table_info(market_lines)').fetchall()]
    print('Current columns:', cols)
    if 'is_opening' not in cols:
        c.execute('ALTER TABLE market_lines ADD COLUMN is_opening INTEGER DEFAULT 0')
        print('Added is_opening column')
    if 'is_closing' not in cols:
        c.execute('ALTER TABLE market_lines ADD COLUMN is_closing INTEGER DEFAULT 0')
        print('Added is_closing column')
    if 'is_frozen' not in cols:
        c.execute('ALTER TABLE market_lines ADD COLUMN is_frozen INTEGER DEFAULT 0')
        print('Added is_frozen column')

c.commit()
print('Migration complete')

# Verify
cols = c.execute('PRAGMA table_info(market_lines)').fetchall()
for col in cols:
    print(f'  {col[1]}: {col[2]}')