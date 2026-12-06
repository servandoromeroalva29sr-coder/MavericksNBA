#!/bin/bash
# Entrypoint script for Fly.io deployment
# Downloads database from GitHub if not present in volume

set -e

DB_PATH="/data/nba_analytics.db"
BACKUP_PATH="/data/nba_analytics.db.bak"
GITHUB_DB_URL="https://github.com/servandoromeroalva29sr-coder/MavericksNBA/raw/main/nba_analytics.db?raw=true"

echo "=== MAVERICKS Entrypoint ==="

# Check if database already exists in volume
if [ -f "$DB_PATH" ]; then
    echo "Database already exists at $DB_PATH"
else
    echo "Database not found in volume. Checking for backup..."
    
    if [ -f "$BACKUP_PATH" ]; then
        echo "Backup found at $BACKUP_PATH, restoring..."
        cp "$BACKUP_PATH" "$DB_PATH"
    else
        echo "No backup found. Downloading database from GitHub..."
        wget -q -O "$BACKUP_PATH" "https://github.com/servandoromeroalva29sr-coder/MavericksNBA/raw/main/nba_analytics.db?raw=true"
        
        if [ -f "$BACKUP_PATH" ]; then
            echo "Database downloaded successfully. Restoring..."
            cp "$BACKUP_PATH" "$DB_PATH"
        else
            echo "ERROR: Failed to download database"
            exit 1
        fi
    fi
    
    # Verify database
    sqlite3 "$DB_PATH" "PRAGMA integrity_check;" > /dev/null
    if [ $? -eq 0 ]; then
        SIZE_MB=$(du -m "$DB_PATH" | cut -f1)
        echo "Database ready at $DB_PATH (${SIZE_MB} MB)"
    else
        echo "ERROR: Database integrity check failed"
        exit 1
    fi
fi

# Start the application
echo "Starting MAVERICKS..."
exec python main.py