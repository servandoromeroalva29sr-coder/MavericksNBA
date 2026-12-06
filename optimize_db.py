#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Optimize the database: clean up old injuries_log duplicates and run VACUUM."""

import sqlite3
import os
import shutil
from datetime import datetime

DB_PATH = "nba_analytics.db"
BACKUP_PATH = f"nba_analytics.db.backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}"

def main():
    print(f"Optimizing database: {DB_PATH}")
    
    # Create backup first
    print(f"Creating backup: {BACKUP_PATH}")
    shutil.copy2(DB_PATH, BACKUP_PATH)
    
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    
    # Enable WAL mode
    c.execute("PRAGMA journal_mode=WAL")
    conn.commit()
    
    # Check current size
    c.execute("PRAGMA page_count")
    pages_before = c.fetchone()[0]
    c.execute("PRAGMA page_size")
    page_size = c.fetchone()[0]
    size_before_mb = pages_before * page_size / 1024 / 1024
    print(f"Database size before: {size_before_mb:.1f} MB ({pages_before:,} pages)")
    
    # Check injuries_log duplicates - keep latest snapshot per game/player/date
    print("\nCleaning up injuries_log duplicates...")
    c.execute("""
        DELETE FROM injuries_log 
        WHERE id NOT IN (
            SELECT MAX(id) 
            FROM injuries_log 
            GROUP BY game_id, player_name, snapshot_date
        )
    """)
    deleted_injuries = c.rowcount
    print(f"Deleted {deleted_injuries:,} duplicate injury records")
    conn.commit()
    
    # Clean up old market_lines_history - keep only latest per game/market/selection/date
    print("\nCleaning up market_lines_history duplicates...")
    c.execute("""
        DELETE FROM market_lines_history 
        WHERE id NOT IN (
            SELECT MAX(id) 
            FROM market_lines_history 
            GROUP BY game_id, market, selection, snapshot_date
        )
    """)
    deleted_mlh = c.rowcount
    print(f"Deleted {deleted_mlh:,} duplicate market_lines_history records")
    conn.commit()
    
    # Run VACUUM to reclaim space
    print("\nRunning VACUUM...")
    conn.close()  # Need to close connection for VACUUM
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("VACUUM")
    conn.commit()
    print("VACUUM completed")
    
    # Check size after
    c.execute("PRAGMA page_count")
    pages_after = c.fetchone()[0]
    c.execute("PRAGMA page_size")
    page_size = c.fetchone()[0]
    size_after_mb = pages_after * page_size / 1024 / 1024
    print(f"\nDatabase size after: {size_after_mb:.1f} MB ({pages_after:,} pages)")
    print(f"Space saved: {size_before_mb - size_after_mb:.1f} MB")
    
    # Verify row counts
    tables = ['games', 'predictions', 'injuries_log', 'market_lines', 'team_stats', 'box_scores', 'market_lines_history']
    print("\nFinal row counts:")
    for table in ['games', 'predictions', 'injuries_log', 'market_lines', 'team_stats', 'box_scores', 'market_lines_history']:
        c.execute(f"SELECT COUNT(*) FROM {table}")
        count = c.fetchone()[0]
        print(f"  {table}: {count:,} rows")
    
    conn.close()
    print("\nOptimization complete!")

if __name__ == "__main__":
    from datetime import datetime
    main()