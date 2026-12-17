@echo off
chcp 65001 >nul
echo === MEDICION ANTES DE OPTIMIZACION ===
echo.
echo --- Medicion /api/health ---
python -c "import time,requests; t=time.time(); r=requests.get('http://127.0.0.1:8765/api/health',timeout=10); print(f'health: {r.status_code} tiempo={(time.time()-t)*1000:.0f}ms tam={len(r.content)/1024:.1f}KB')" 2>&1 || echo "health: no disponible"
echo.
echo --- Medicion /api/state ---
python -c "import time,requests; t=time.time(); r=requests.get('http://127.0.0.1:8765/api/state?date=2026-12-14&days=1',timeout=30); print(f'state: {r.status_code} tiempo={(time.time()-t)*1000:.0f}ms tam={len(r.content)/1024:.1f}KB')" 2>&1 || echo "state: no disponible"
echo.
echo --- Medicion / ---
python -c "import time,requests; t=time.time(); r=requests.get('http://127.0.0.1:8765/',timeout=15); print(f'root: {r.status_code} tiempo={(time.time()-t)*1000:.0f}ms tam={len(r.content)/1024:.1f}KB')" 2>&1 || echo "root: no disponible"
echo.
echo === VERIFICACION DE INDICES SQLITE ===
python -c "import sqlite3; conn=sqlite3.connect('nba_analytics.db',uri=True,timeout=30); conn.execute('PRAGMA query_only=ON'); idx=conn.execute(\"SELECT name FROM sqlite_master WHERE type='index' AND tbl_name IN ('games','predictions')\").fetchall(); print('Indices juegos:', [r[0] for r in idx if 'games' in r[0]]); print('Indices predicciones:', [r[0] for r in idx if 'predictions' in r[0]]); conn.close()" 2>&1
echo.
echo === TAMAÑO DE DBs ===
python -c "import os; print(f'nba_analytics.db: {os.path.getsize(\"nba_analytics.db\")/1024/1024:.1f} MB'); print(f'nba_slim.db: {os.path.getsize(\"nba_slim.db\")/1024/1024:.1f} MB')" 2>&1