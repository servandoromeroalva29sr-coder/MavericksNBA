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
    """Fast boot check: file exists, non-trivial size, schema readable.

    Full integrity_check is verified offline before publishing the DB;
    running it here on a 321 MB database delayed every Fly.io cold start
    by ~40 s (plus another ~35 s in entrypoint.sh), enough for browsers
    to time out. Note the old check also never fetched the integrity_check
    result rows, so it only caught exceptions, like this schema probe.
    """
    if not os.path.exists(db_path):
        return False
    try:
        if os.path.getsize(db_path) < 1_000_000:
            return False
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        row = conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        conn.close()
        return row is not None
    except Exception:
        return False


SLIM_MEDIA_URL = (
    "https://media.githubusercontent.com/media/"
    "servandoromeroalva29sr-coder/MavericksNBA/main/nba_slim.db"
)


def _slim_timeout_seconds() -> int:
    try:
        return max(5, int(os.environ.get("MAVERICKS_SLIM_TIMEOUT", "15")))
    except (TypeError, ValueError):
        return 15


def _ensure_slim_present(db_path: str) -> None:
    """En Render/Fly sin volumen: si la BD falta o es un puntero LFS (<1 MB),
    descargarla por HTTP antes de validar. Solo en modo solo lectura para
    no alterar el flujo local escribible.

    Nunca cuelga el arranque: si no hay red ni slim, registra degradación
    explícita y deja que `ensure_database_valid` decida si hay backup válido.
    """
    if os.environ.get("MAVERICKS_READ_ONLY") != "1":
        return
    try:
        if os.path.exists(db_path) and os.path.getsize(db_path) >= 1_000_000:
            return
    except Exception:
        pass
    url = os.environ.get("MAVERICKS_SLIM_URL") or SLIM_MEDIA_URL
    try:
        import shutil
        import urllib.request

        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        logger.info("Descargando slim a %s ...", db_path)
        req = urllib.request.Request(url, headers={"User-Agent": "mavericks-slim-fetcher/1.0"})
        with urllib.request.urlopen(req, timeout=_slim_timeout_seconds()) as resp, open(
            db_path, "wb"
        ) as out:
            shutil.copyfileobj(resp, out, length=1024 * 1024)
        logger.info("Slim descargada (%d bytes)", os.path.getsize(db_path))
    except Exception as exc:
        logger.warning(
            "Modo degradado: no se pudo descargar la slim (%s). "
            "El servidor arrancará solo si existe una BD local/backup válida.",
            exc,
        )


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
            # Fly.io con volumen en /data; en otras plataformas (Render) junto a la BD
            backup_path = os.environ.get("MAVERICKS_DB_BACKUP") or (
                "/data/nba_analytics.db.bak" if os.path.isdir("/data") else str(DB_PATH) + ".bak"
            )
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
        
        _ensure_slim_present(db_path)

        if not ensure_database_valid(db_path, backup_path):
            logger.error("Base de datos inválida y sin backup válido")
            return 1

        logger.info("Database valid, starting server...")
        
        # Render inyecta PORT sin HOST: escuchar en 0.0.0.0 cuando hay PORT
        # (plataforma), 127.0.0.1 en local sin PORT. Fly fija HOST=0.0.0.0.
        host = os.environ.get("HOST") or ("0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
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