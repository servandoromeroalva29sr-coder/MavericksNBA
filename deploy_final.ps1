#!powershell
# Script de deploy automático - NBA PREDICCION
# Ejecutar: powershell -ExecutionPolicy Bypass -File .\deploy_final.ps1

Write-Host "=== PASO 1: Verificación de syntax de Python ===" -ForegroundColor Cyan
py -3.12 -c "import ast; ast.parse(open('analytics_service.py', encoding='utf-8').read()); print('Syntax OK')" || Write-Host "FAIL: Error de syntax en analytics_service.py" -ForegroundColor Red

Write-Host "=== PASO 2: Ejecutar pytest ===" -ForegroundColor Cyan
py -3.12 -m pytest tests/ -q --tb=short || Write-Host "FAIL: pytest con errores" -ForegroundColor Red

Write-Host "=== PASO 3: Ejecutar auditoría ===" -ForegroundColor Cyan
py -3.12 scripts/audit_mavericks.py || Write-Host "FAIL: auditoría con errores" -ForegroundColor Red

Write-Host "=== PASO 4: Re-análisis NBA con hora Caracas ===" -ForegroundColor Cyan
$env:MAVERICKS_TZ='America/Caracas'
py -3.12 run_engine.py 2026-12-16 --reanalyze --slim --reason "correccion hora Caracas y dos picks" 2>&1 | Out-File -Encoding UTF8 "reanalyze_nba_error.txt" -Append

Write-Host "=== PASO 5: Re-análisis NHL con hora Caracas ===" -ForegroundColor Cyan
py -3.12 run_engine.py nhl 2026-12-16 --reanalyze --slim --reason "correccion hora Caracas y dos picks" 2>&1 | Out-File -Encoding UTF8 "reanalyze_nhl_error.txt" -Append

Write-Host "=== PASO 6: Verificar slims DB ===" -ForegroundColor Cyan
py -3.12 -c "import sqlite3; c=sqlite3.connect('nba_slim.db'); print('NBA games 2026-12-16:'); c.execute('select away_abbr,home_abbr,start_time,start_time_utc,status from games where game_date=?',('2026-12-16',)); print(c.fetchall()); c.close()" || Write-Host "FAIL: revisar nba_slim.db" -ForegroundColor Red
py -3.12 -c "import sqlite3; c=sqlite3.connect('nhl_slim.db'); print('NHL games 2026-12-16:'); c.execute('select away_abbr,home_abbr,start_time,start_time_utc,status from nhl_games where game_date=?',('2026-12-16',)); print(c.fetchall()); c.close()" || Write-Host "FAIL: revisar nhl_slim.db" -ForegroundColor Red

Write-Host "=== PASO 7: Git operations ===" -ForegroundColor Cyan
git status --short
git add analytics_service.py data_connectors.py run_engine.py web/index.html nba_slim.db nhl_slim.db tests/ scripts/ README.md
git commit -m "fix: hora Caracas UTC-4, 2 picks por partido y UI sin solape"
git push origin main

Write-Host "=== COMPLETADO ===" -ForegroundColor Green
Write-Host "Verifica: https://mavericksports-1.onrender.com/" -ForegroundColor Yellow