#!/usr/bin/env python3
"""
Script para migrar la base de datos local (nba_analytics.db) a Turso.
Lee los datos del SQLite local y los sube a Turso usando la API HTTP.
"""
import os
import sqlite3
import json
import requests
from pathlib import Path
from urllib.parse import urljoin

# Tablas a migrar (en orden de dependencias)
TABLES = [
    "teams",
    "team_stats",
    "games",
    "injuries_log",
    "predictions",
    "market_lines",
    "model_weights",
    "training_samples",
    "parlays",
    "settings_meta",
]

def get_turso_config():
    """Obtiene configuración de Turso desde variables de entorno."""
    url = os.environ.get("TURSO_DATABASE_URL")
    token = os.environ.get("TURSO_AUTH_TOKEN")
    if not url or not token:
        raise ValueError("TURSO_DATABASE_URL y TURSO_AUTH_TOKEN deben estar en variables de entorno")
    
    if url.startswith("libsql://"):
        url = "https://" + url[9:]
    
    api_url = urljoin(url.rstrip("/") + "/", "v2/pipeline")
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json"
    }
    return api_url, headers

def execute_batch(api_url, headers, requests):
    """Ejecuta un lote de peticiones a Turso."""
    payload = {"requests": requests}
    response = requests.post(api_url, headers=headers, json=payload, timeout=60)
    response.raise_for_status()
    return response.json().get("results", [])

def get_table_columns(conn, table):
    """Obtiene las columnas de una tabla."""
    cursor = conn.execute(f"PRAGMA table_info({table})")
    return [row[1] for row in cursor.fetchall()]

def migrate_table(conn, api_url, headers, table, batch_size=100):
    """Migra una tabla completa a Turso."""
    print(f"Migrando tabla: {table}...")
    
    # Obtener columnas
    columns = get_table_columns(conn, table)
    if not columns:
        print(f"  Tabla {table} no existe o está vacía, saltando...")
        return 0
    
    # Contar filas
    count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    if count == 0:
        print(f"  Tabla {table} vacía, saltando...")
        return 0
    
    print(f"  {count} filas a migrar...")
    
    # Leer datos en lotes
    offset = 0
    total_migrated = 0
    
    while offset < count:
        rows = conn.execute(
            f"SELECT * FROM {table} LIMIT {batch_size} OFFSET {offset}"
        ).fetchall()
        
        if not rows:
            break
        
        # Construir INSERTs para el lote
        requests = []
        for row in rows:
            # Convertir row a diccionario
            row_dict = dict(zip([c[0] for c in conn.execute(f"PRAGMA table_info({table})").fetchall()], row))
            
            # Convertir valores a formato SQL
            values = []
            for col in columns:
                val = row_dict.get(col)
                if val is None:
                    values.append("NULL")
                elif isinstance(val, str):
                    # Escapar comillas simples
                    escaped = val.replace("'", "''")
                    values.append(f"'{escaped}'")
                elif isinstance(val, bool):
                    values.append("1" if val else "0")
                else:
                    values.append(str(val))
            
            cols_str = ", ".join(columns)
            vals_str = ", ".join(values)
            sql = f"INSERT OR REPLACE INTO {table} ({cols_str}) VALUES ({vals_str})"
            
            requests.append({"type": "execute", "stmt": {"sql": sql}})
        
        # Ejecutar lote
        try:
            payload = {"requests": requests}
            # Usar requests directamente
            import requests as req
            url = os.environ.get("TURSO_DATABASE_URL", "")
            if url.startswith("libsql://"):
                url = "https://" + url[9:]
            api_url = url.rstrip("/") + "/v2/pipeline"
            token = os.environ.get("TURSO_AUTH_TOKEN")
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            
            response = req.post(api_url, headers=headers, json={"requests": requests}, timeout=30)
            response.raise_for_status()
            
        except Exception as e:
            print(f"  Error migrando lote: {e}")
            # Intentar uno por uno
            for req in requests:
                try:
                    response = requests.post(api_url, headers=headers, json={"requests": [req]}, timeout=10)
                    response.raise_for_status()
                except Exception as e2:
                    print(f"    Error fila individual: {e2}")
        
        total_migrated += len(rows)
        offset += batch_size
        print(f"  Migrados {total_migrated}/{count}...")
    
    return total_migrated

def main():
    print("=== Migración SQLite -> Turso ===")
    
    # Verificar variables de entorno
    if not os.environ.get("TURSO_DATABASE_URL") or not os.environ.get("TURSO_AUTH_TOKEN"):
        print("ERROR: TURSO_DATABASE_URL y TURSO_AUTH_TOKEN deben estar en variables de entorno")
        print("Ejemplo:")
        print("  export TURSO_DATABASE_URL=libsql://your-db.turso.io")
        print("  export TURSO_AUTH_TOKEN=your-token")
        return 1
    
    # Conectar a BD local
    local_db = Path(__file__).parent / "nba_analytics.db"
    if not local_db.exists():
        print(f"ERROR: No se encuentra {local_db}")
        return 1
    
    print(f"BD local: {local_db}")
    conn = sqlite3.connect(str(local_db))
    conn.row_factory = sqlite3.Row
    
    try:
        total = 0
        for table in TABLES:
            migrated = migrate_table(conn, "", "", table)
            total += migrated
        
        print(f"\n=== Migración completada: {total} filas totales ===")
        
        # Verificar en Turso
        print("Verificando en Turso...")
        url = os.environ.get("TURSO_DATABASE_URL", "")
        if url.startswith("libsql://"):
            url = "https://" + url[9:]
        api_url = url.rstrip("/") + "/v2/pipeline"
        token = os.environ.get("TURSO_AUTH_TOKEN")
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        
        for table in TABLES:
            result = requests.post(api_url, headers=headers, json={
                "requests": [{"type": "execute", "stmt": {"sql": f"SELECT COUNT(*) as c FROM {table}"}}]
            }, timeout=10)
            if result.status_code == 200:
                data = result.json()
                if data.get("results") and data["results"][0].get("rows"):
                    count = data["results"][0]["rows"][0][0]
                    print(f"  {table}: {count} filas en Turso")
        
        return 0
    finally:
        conn.close()

if __name__ == "__main__":
    import sys
    sys.exit(main())