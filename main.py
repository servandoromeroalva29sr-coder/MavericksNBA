#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Start the MAVERICKS local web dashboard."""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import sys
import traceback

from config import APP_NAME, APP_VERSION, BASE_DIR, LOG_PATH, DB_PATH
from web_app import serve

logger = logging.getLogger("mavericks")


def _db_is_valid(db_path: str) -> bool:
    """Return True if the SQLite file exists and passes integrity_check."""
    if not os.path.exists(db_path):
        return False
    try:
        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA integrity_check")
        conn.close()
        return True
    except Exception:
        return False


def ensure_database_valid(db_path: str, backup_path: str) -> bool:
    """Ensure a valid database exists, restoring from backup only if needed."""
    # Check if we're in production with Turso - skip local DB validation
    use_turso = bool(os.environ.get("TURSO_DATABASE_URL") and os.environ.get("TURSO_AUTH_TOKEN"))
    if use_turso:
        logger.info("Producción con Turso detectada, omitiendo validación local de BD")
        return True

    # 1) If the main DB is already valid, nothing to do.
    if _db_is_valid(db_path):
        size_mb = os.path.getsize(db_path) // (1024 * 1024)
        logger.info("Base de datos local válida (%d MB): %s", size_mb, db_path)
        return True

    # 2) Main DB missing/corrupt -> try to restore from backup.
    if not backup_path:
        logger.error("Base de datos inválida y backup no configurado")
        return False

    if not os.path.exists(backup_path):
        logger.error("Base de datos inválida y backup no existe: %s", backup_path)
        return False

    try:
        # Remove existing database and WAL/SHM files
        for suffix in ['', '-wal', '-shm']:
            stale = db_path + suffix
            if os.path.exists(stale):
                os.remove(stale)

        # Copy backup
        shutil.copy2(backup_path, db_path)

        # Verify restored database
        if not _db_is_valid(db_path):
            logger.error("El backup restaurado no pasa integrity_check")
            return False

        size_mb = os.path.getsize(db_path) // (1024 * 1024)
        logger.info("Base de datos restaurada desde backup (%d MB)", size_mb)
        return True
    except Exception as e:
        logger.error("Fallo al restaurar backup: %s", e)
        return False


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        handlers=[
            logging.FileHandler(LOG_PATH, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )
    logger = logging.getLogger("mavericks")
    logger.info("=== INICIO MAIN ===")
    logger.info("Iniciando %s v%s", APP_NAME, APP_VERSION)

    try:
        db_path = str(DB_PATH)
        # Backup path: Fly.io monta el volumen en /data, local usa BASE_DIR
        # En producción (Fly.io), el backup debe estar en /data/nba_analytics.db.bak
        # En local, busca en BASE_DIR o junto a la BD
        read_only = os.environ.get("MAVERICKS_READ_ONLY") == "1"
        use_turso = bool(os.environ.get("TURSO_DATABASE_URL") and os.environ.get("TURSO_AUTH_TOKEN"))
        
        # Determinar backup_path según entorno
        if read_only and not use_turso:
            # Fly.io con volumen persistente
            backup_path = os.environ.get("MAVERICKS_DB_BACKUP") or "/data/nba_analytics.db.bak"
        elif use_turso:
            # Turso no necesita backup local
            backup_path = ""
        else:
            # Local
            backup_path = os.environ.get("MAVERICKS_DB_BACKUP") or str(
                BASE_DIR / "nba_analytics.db.bak"
            )
            if not os.path.exists(backup_path):
                legacy = str(DB_PATH) + ".bak"
                if os.path.exists(legacy):
                    backup_path = legacy
        
        logger.info("DB path: %s", db_path)
        logger.info("Backup path: %s", backup_path)
        logger.info("Backup exists: %s", os.path.exists(backup_path) if backup_path else "N/A (Turso)")
        
        if not ensure_database_valid(db_path, backup_path):
            logger.error("Base de datos inválida y sin backup válido")
            return 1

        logger.info("Database valid, starting server...")
        
        host = os.environ.get("HOST", "127.0.0.1")
        port = int(os.environ.get("PORT", "8765"))
        open_browser = os.environ.get("MAVERICKS_NO_BROWSER") != "1" and host in ("127.0.0.1", "localhost")
        try:
            serve(host=host, port=port, open_browser=open_browser)
            return 0
        except OSError as exc:
            logger.error("No se pudo iniciar el servidor local: %s", exc)
            return 1
    except Exception as e:
        logger.error("EXCEPTION in main: %s", e)
        logger.error(traceback.format_exc())
        return 1


if __name__ == "__main__":
    raise SystemExit(main())