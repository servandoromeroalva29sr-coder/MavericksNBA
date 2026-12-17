@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ==========================================
echo   OPTIMIZACION DE DISCO / SQLITE - NBA
echo ==========================================
echo.
echo --- Agregando indices faltantes en games y predictions ---
python -c "
import sqlite3
conn = sqlite3.connect('nba_analytics.db', timeout=60)
cur = conn.cursor()
# Indices para juegos por fecha (muy usado en /api/state)
cur.execute('CREATE INDEX IF NOT EXISTS idx_games_date_status ON games(game_date, status)')
cur.execute('CREATE INDEX IF NOT EXISTS idx_games_date_home_away ON games(game_date, home_abbr, away_abbr)')
cur.execute('CREATE INDEX IF NOT EXISTS idx_games_status_date ON games(status, game_date)')
# Indices para predicciones por juego
cur.execute('CREATE INDEX IF NOT EXISTS idx_predictions_game_id ON predictions(game_id)')
cur.execute('CREATE INDEX IF NOT EXISTS idx_predictions_settled ON predictions(settled)')
cur.execute('CREATE INDEX IF NOT EXISTS idx_predictions_game_settled ON predictions(game_id, settled)')
# Indices para market_lines
cur.execute('CREATE INDEX IF NOT EXISTS idx_market_lines_game_market ON market_lines(game_id, market)')
cur.execute('CREATE INDEX IF NOT EXISTS idx_market_lines_game_selection ON market_lines(game_id, market, selection)')
conn.commit()
conn.close()
print('Indices creados/verificados')
"
echo.
echo --- Ejecutando ANALYZE para actualizar estadísticas del optimizador ---
python -c "
import sqlite3
conn = sqlite3.connect('nba_analytics.db', timeout=60)
conn.execute('ANALYZE')
conn.commit()
conn.close()
print('ANALYZE completado')
"
echo.
echo --- Ejecutando VACUUM para compactar la base de datos ---
python -c "
import sqlite3, os
conn = sqlite3.connect('nba_analytics.db', timeout=60)
conn.execute('PRAGMA journal_mode=WAL')
conn.execute('VACUUM')
conn.close()
size_mb = os.path.getsize('nba_analytics.db') / 1024 / 1024
print(f'VACUUM completado. Tamaño actual: {size_mb:.2f} MB')
"
echo.
echo === VERIFICACION DE INDICES ===
python -c "
import sqlite3
conn = sqlite3.connect('nba_analytics.db', uri=True, timeout=30)
conn.execute('PRAGMA query_only=ON')
tables = ['games', 'predictions', 'market_lines', 'injuries_log']
for t in tables:
    idx = conn.execute(f\"SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='{t}'\").fetchall()
    print(f'{t}: {[r[0] for r in idx]}')
conn.close()
"
echo.
echo === LISTO: Disco optimizado ===
pause
