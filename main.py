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


def ensure_database_valid(db_path: str, backup_path: str) -> bool:
    """Restore database from backup. In production (read-only), always restore."""
    read_only = os.environ.get("MAVERICKS_READ_ONLY") == "1"
    # Check if we're in production with Turso - skip local DB validation
    use_turso = bool(os.environ.get("TURSO_DATABASE_URL") and os.environ.get("TURSO_AUTH_TOKEN"))
    
    if use_turso:
        logger.info("Producción con Turso detectada, omitiendo validación local de BD")
        return True
    
    if read_only and os.path.exists(backup_path):
        # Always restore from backup in production to ensure latest data
        try:
            # Remove existing database and WAL/SHM files
            for suffix in ['', '-wal', '-shm']:
                stale = db_path + suffix
                if os.path.exists(stale):
                    os.remove(stale)
            
            # Copy backup
            shutil.copy2(backup_path, db_path)
            
            # Verify restored database
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA integrity_check")
            conn.close()
            
            size_mb = os.path.getsize(db_path) // (1024*1024)
            logging.getLogger("mavericks").info("Base de datos restaurada desde backup (%d MB)", size_mb)
            return True
        except Exception as e:
            logging.getLogger("mavericks").error("Fallo al restaurar backup: %s", e)
            return False

    # Local mode: only restore if corrupted
    if os.path.exists(db_path):
        try:
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA integrity_check")
            conn.close()
            return True
        except sqlite3.DatabaseError:
            pass

    if os.path.exists(backup_path):
        try:
            shutil.copy2(backup_path, db_path)
            for suffix in ['-wal', '-shm']:
                stale = db_path + suffix
                if os.path.exists(stale):
                    os.remove(stale)
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA integrity_check")
            conn.close()
            return True
        except Exception as e:
            logging.getLogger("mavericks").error("Fallo al restaurar backup: %s", e)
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
        # El backup se hornea en la imagen (BASE_DIR/nba_analytics.db.bak). En
        # producción el volumen /data se monta encima, así que el backup NO debe
        # buscarse dentro de /data. Se admite override por env.
        backup_path = os.environ.get("MAVERICKS_DB_BACKUP") or str(
            BASE_DIR / "nba_analytics.db.bak"
        )
        if not os.path.exists(backup_path):
            # Compatibilidad: ubicación histórica junto a la BD.
            legacy = str(DB_PATH) + ".bak"
            if os.path.exists(legacy):
                backup_path = legacy
        
        logger.info("DB path: %s", db_path)
        logger.info("Backup path: %s", backup_path)
        logger.info("Backup exists: %s", os.path.exists(backup_path))
        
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