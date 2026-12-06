#!/usr/bin/env python3
"""
Script to seed historical games and market lines for BOS, DET, MEM, POR.
Run with: python seed_matchups.py
"""
import sqlite3
from datetime import date, timedelta

DB_PATH = "nba_analytics.db"

# Historical games data: (game_date, home_abbr, away_abbr, home_score, away_score, spread_line, total_line)
# Format: date, home, away, home_score, away_score, spread (home perspective), total
GAMES = [
    # BOS @ DET H2H (5 games)
    ("2026-10-20", "DET", "BOS", 121, 113, -3.5, 224.5),
    ("2026-02-15", "BOS", "DET", 118, 110, -6.5, 228.5),
    ("2026-01-10", "DET", "BOS", 105, 112, 4.5, 222.0),
    ("2025-12-05", "BOS", "DET", 124, 108, -7.5, 230.5),
    ("2025-11-20", "DET", "BOS", 115, 121, 3.5, 226.5),
    ("2025-10-28", "BOS", "DET", 109, 102, -5.5, 221.0),
    ("2025-02-10", "DET", "BOS", 98, 110, 6.5, 218.5),
    ("2025-01-05", "BOS", "DET", 116, 107, -8.5, 224.0),
    ("2024-12-15", "DET", "BOS", 103, 114, 5.5, 222.5),
    ("2024-11-08", "BOS", "DET", 122, 111, -4.5, 228.0),
    
    # MEM @ POR H2H (5 games)
    ("2026-10-29", "POR", "MEM", 103, 124, 4.5, 225.5),
    ("2026-02-20", "MEM", "POR", 112, 108, -5.5, 222.0),
    ("2026-01-15", "POR", "MEM", 107, 115, 3.5, 220.5),
    ("2025-12-10", "MEM", "POR", 118, 110, -6.5, 228.5),
    ("2025-11-15", "POR", "MEM", 101, 109, 5.5, 219.0),
    ("2025-10-30", "MEM", "POR", 121, 113, -4.5, 224.5),
    ("2025-02-25", "POR", "MEM", 96, 118, 7.5, 221.0),
    ("2025-01-20", "MEM", "POR", 114, 106, -5.5, 223.0),
    ("2024-12-28", "POR", "MEM", 105, 111, 4.5, 218.5),
    ("2024-11-18", "MEM", "POR", 125, 109, -6.5, 230.0),
    
    # BOS Last 10 (vs various teams)
    ("2026-12-02", "BOS", "CHA", 125, 110, -10.5, 228.5),
    ("2026-11-30", "DAL", "BOS", 112, 118, 4.5, 226.0),
    ("2026-11-29", "BOS", "SAS", 108, 115, -7.5, 224.0),
    ("2026-11-27", "BOS", "ATL", 111, 107, -5.5, 222.5),
    ("2026-11-24", "WAS", "BOS", 105, 122, 12.5, 230.5),
    ("2026-11-22", "BOS", "GSW", 119, 114, -6.5, 227.0),
    ("2026-11-21", "SAC", "BOS", 113, 109, 2.5, 223.0),
    ("2026-11-18", "BOS", "DEN", 108, 115, 1.5, 225.5),
    ("2026-11-16", "BOS", "ORL", 106, 110, -3.5, 218.5),
    ("2026-11-15", "DAL", "BOS", 110, 116, 4.5, 226.5),
    
    # DET Last 10 (vs various teams)
    ("2026-12-03", "DET", "UTA", 118, 112, -4.5, 225.0),
    ("2026-12-01", "PHI", "DET", 107, 115, 8.5, 222.0),
    ("2026-11-29", "LAL", "DET", 109, 116, 7.5, 228.5),
    ("2026-11-27", "MIN", "DET", 104, 112, 5.5, 219.5),
    ("2026-11-25", "DET", "LAC", 110, 108, -2.5, 221.0),
    ("2026-11-23", "DET", "CHA", 116, 105, -8.5, 224.5),
    ("2026-11-21", "MIN", "DET", 108, 105, 1.5, 218.5),
    ("2026-11-19", "DET", "GSW", 112, 107, -4.5, 223.0),
    ("2026-11-18", "CLE", "DET", 115, 110, -5.5, 226.0),
    ("2026-11-16", "DET", "WAS", 120, 104, -10.5, 229.5),
    
    # MEM Last 10 (vs various teams)
    ("2026-12-02", "DET", "MEM", 114, 108, -2.5, 223.5),
    ("2026-12-01", "PHI", "MEM", 112, 105, -3.5, 218.0),
    ("2026-11-29", "LAL", "MEM", 108, 112, 4.5, 224.5),
    ("2026-11-27", "MIN", "MEM", 106, 118, 6.5, 222.0),
    ("2026-11-25", "MEM", "LAC", 120, 110, -5.5, 228.0),
    ("2026-11-23", "MEM", "CHA", 125, 108, -11.5, 230.5),
    ("2026-11-21", "MIN", "MEM", 110, 104, 3.5, 217.5),
    ("2026-11-19", "MEM", "GSW", 118, 112, -6.5, 227.0),
    ("2026-11-18", "CLE", "MEM", 113, 108, -1.5, 221.5),
    ("2026-11-16", "MEM", "WAS", 122, 107, -9.5, 231.0),
    
    # POR Last 10 (vs various teams)
    ("2026-12-03", "POR", "UTA", 113, 108, -4.5, 222.0),
    ("2026-12-01", "POR", "MIN", 105, 112, 5.5, 219.5),
    ("2026-11-29", "NOP", "POR", 109, 115, 4.5, 225.0),
    ("2026-11-27", "POR", "GSW", 111, 106, -3.5, 220.5),
    ("2026-11-25", "SAS", "POR", 102, 110, 6.5, 218.5),
    ("2026-11-23", "POR", "PHI", 114, 108, -5.5, 224.0),
    ("2026-11-21", "MIN", "POR", 108, 103, 2.5, 216.0),
    ("2026-11-19", "POR", "DEN", 107, 114, 7.5, 226.5),
    ("2026-11-17", "POR", "OKC", 109, 115, 8.5, 227.5),
    ("2026-11-15", "POR", "SAC", 116, 112, -2.5, 225.5),
]


def seed_database():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    # Clear existing games for these teams to avoid duplicates
    teams = ["BOS", "DET", "MEM", "POR"]
    placeholders = ",".join(["?" for _ in teams])
    cursor.execute(f"DELETE FROM games WHERE home_abbr IN ({placeholders}) OR away_abbr IN ({placeholders})", teams + teams)
    cursor.execute(f"DELETE FROM market_lines WHERE game_id IN (SELECT game_id FROM games WHERE home_abbr IN ({placeholders}) OR away_abbr IN ({placeholders}))", teams + teams)
    cursor.execute(f"DELETE FROM predictions WHERE game_id IN (SELECT game_id FROM games WHERE home_abbr IN ({placeholders}) OR away_abbr IN ({placeholders}))", teams + teams)
    
    game_id_counter = 401909000
    
    for i, (game_date, home_abbr, away_abbr, home_score, away_score, spread, total) in enumerate(GAMES):
        game_id = f"{game_id_counter + i}"
        
        # Insert game
        cursor.execute("""
            INSERT INTO games (game_id, game_date, home_abbr, away_abbr, home_score, away_score, status, start_time)
            VALUES (?, ?, ?, ?, ?, ?, 'Final', '19:00')
        """, (game_id, game_date, home_abbr, away_abbr, home_score, away_score))
        
        # Insert market lines
        # Spread: home team gets the spread
        cursor.execute("""
            INSERT INTO market_lines (game_id, market, selection, line, odds)
            VALUES (?, 'spread', 'home', ?, -110)
        """, (game_id, spread))
        cursor.execute("""
            INSERT INTO market_lines (game_id, market, selection, line, odds)
            VALUES (?, 'spread', 'away', ?, -110)
        """, (game_id, -spread))
        
        # Total
        cursor.execute("""
            INSERT INTO market_lines (game_id, market, selection, line, odds)
            VALUES (?, 'total', 'over', ?, -110)
        """, (game_id, total))
        cursor.execute("""
            INSERT INTO market_lines (game_id, market, selection, line, odds)
            VALUES (?, 'total', 'under', ?, -110)
        """, (game_id, total))
        
        # Moneyline (approximate based on spread)
        if spread < 0:
            ml_home = round(-100 * (abs(spread) / 1.5 + 1))
            ml_away = round(100 * (abs(spread) / 1.5 + 1))
        else:
            ml_home = round(100 * (abs(spread) / 1.5 + 1))
            ml_away = round(-100 * (abs(spread) / 1.5 + 1))
        
        cursor.execute("""
            INSERT INTO market_lines (game_id, market, selection, line, odds)
            VALUES (?, 'ml', 'home', ?, ?)
        """, (game_id, 0, ml_home))
        cursor.execute("""
            INSERT INTO market_lines (game_id, market, selection, line, odds)
            VALUES (?, 'ml', 'away', ?, ?)
        """, (game_id, 0, ml_away))
    
    conn.commit()
    conn.close()
    print(f"Seeded {len(GAMES)} games with market lines.")

if __name__ == "__main__":
    seed_database()