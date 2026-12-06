#!/bin/bash
# Entrypoint script for Fly.io deployment
# Downloads database from GitHub if not present or invalid in volume

set -e

DB_PATH="/data/nba_analytics.db"
BACKUP_PATH="/data/nba_analytics.db.bak"
GITHUB_DB_URL="https://github.com/servandoromeroalva29sr-coder/MavericksNBA/raw/main/nba_slim.db?raw=true"

echo "=== MAVERICKS Entrypoint ==="

db_valid() {
    if [ ! -f "$1" ]; then
        return 1
    fi
    sqlite3 "$1" "PRAGMA integrity_check;" 2>/dev/null | grep -q "^ok$"
}

if db_valid "$DB_PATH"; then
    SIZE_MB=$(du -m "$DB_PATH" | cut -f1)
    echo "Database already valid at $DB_PATH (${SIZE_MB} MB)"
else
    echo "Database missing or invalid. Downloading from GitHub..."
    rm -f "$DB_PATH" "$BACKUP_PATH" "$DB_PATH-wal" "$DB_PATH-shm"
    wget -q -O "$BACKUP_PATH" "$GITHUB_DB_URL"

    if db_valid "$BACKUP_PATH"; then
        cp "$BACKUP_PATH" "$DB_PATH"
        SIZE_MB=$(du -m "$DB_PATH" | cut -f1)
        echo "Database downloaded and ready at $DB_PATH (${SIZE_MB} MB)"
    else
        echo "ERROR: Downloaded database is invalid"
        exit 1
    fi
fi

# Start the application
echo "Starting MAVERICKS..."
exec python main.py