#!/bin/bash
# Entrypoint para Fly.io (volumen /data) y Render (sin .git, sin volumen).
# Descarga la slim via HTTP (python) solo si la BD falta o es puntero LFS (<1 MB).
# Sin dependencias de git/wget en runtime.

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

# Resolver un Python real (descartar alias/stubs que no ejecutan).
PYBIN=""
for cand in python3 python; do
    if command -v "$cand" >/dev/null 2>&1 && "$cand" -c "import urllib.request, sqlite3" >/dev/null 2>&1; then
        PYBIN="$cand"
        break
    fi
done

db_valid() {
    # Chequeo rapido: tamano razonable + esquema legible (integridad completa
    # se valida en el build/offline; aqui solo se detecta puntero LFS/ausencia).
    if [ ! -f "$1" ]; then
        return 1
    fi
    size=$(stat -c%s "$1" 2>/dev/null || echo 0)
    if [ "$size" -lt 1000000 ]; then
        return 1
    fi
    if command -v sqlite3 >/dev/null 2>&1; then
        sqlite3 "$1" "SELECT count(*) FROM sqlite_master;" >/dev/null 2>&1
    elif [ -n "$PYBIN" ]; then
        "$PYBIN" -c "import sqlite3,sys; sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True).execute('SELECT count(*) FROM sqlite_master')" "$1" >/dev/null 2>&1
    else
        return 1
    fi
}

download_slim() {
    local dest="$1"
    if [ -n "$PYBIN" ]; then
        "$PYBIN" -c "import urllib.request,sys; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])" "$GITHUB_DB_URL" "$dest" && return 0
    fi
    if command -v wget >/dev/null 2>&1; then
        wget -q -O "$dest" "$GITHUB_DB_URL" && return 0
    fi
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL -o "$dest" "$GITHUB_DB_URL" && return 0
    fi
    return 1
}

# Solo descargar si la BD no existe o es invalida (preservar BD del volumen)
if ! db_valid "$DB_PATH"; then
    echo "Database missing/invalid (LFS pointer?). Downloading slim via HTTP..."
    if ! download_slim "$BACKUP_PATH"; then
        echo "ERROR: slim download failed"
        exit 1
    fi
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
