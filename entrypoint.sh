#!/bin/bash
# Entrypoint para Fly.io (volumen /data) y Render (sin volumen persistente).
# Descarga la slim desde GitHub solo si la BD falta o es un puntero LFS (<1 MB).

set -e

if [ -n "${MAVERICKS_DB:-}" ]; then
    DB_PATH="$MAVERICKS_DB"
elif [ -d /data ] && [ -w /data ]; then
    DB_PATH="/data/nba_analytics.db"
else
    DB_PATH="/app/nba_slim.db"
fi
BACKUP_PATH="${DB_PATH}.bak"
GITHUB_DB_URL="https://media.githubusercontent.com/media/servandoromeroalva29sr-coder/MavericksNBA/main/nba_slim.db"
mkdir -p "$(dirname "$DB_PATH")"

echo "=== MAVERICKS Entrypoint ==="

db_valid() {
    # Chequeo rapido de arranque: tamano razonable + esquema legible.
    # El integrity_check completo (321 MB) se verifica offline al publicar
    # la BD; hacerlo aqui anadia ~35 s al cold start tras el stop de trial.
    if [ ! -f "$1" ]; then
        return 1
    fi
    size=$(stat -c%s "$1" 2>/dev/null || echo 0)
    if [ "$size" -lt 1000000 ]; then
        return 1
    fi
    sqlite3 "$1" "SELECT count(*) FROM sqlite_master;" >/dev/null 2>&1
}

# Solo descargar si la BD no existe o es inválida (preservar BD actualizada por SFTP/deploy)
if ! db_valid "$DB_PATH"; then
    echo "Database missing or invalid. Downloading from GitHub..."
    wget -q -O "$BACKUP_PATH" "$GITHUB_DB_URL"

    if db_valid "$BACKUP_PATH"; then
        cp "$BACKUP_PATH" "$DB_PATH"
        SIZE_MB=$(du -m "$DB_PATH" | cut -f1)
        echo "Database downloaded and ready at $DB_PATH (${SIZE_MB} MB)"
    else
        echo "ERROR: Downloaded database is invalid"
        exit 1
    fi
else
    SIZE_MB=$(du -m "$DB_PATH" | cut -f1)
    echo "Using existing valid database at $DB_PATH (${SIZE_MB} MB)"
fi

# Start the application
echo "Starting MAVERICKS..."
exec python main.py