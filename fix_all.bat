@echo off
chcp 65001 >nul
cd /d "%~dp0"
set MAVERICKS_TZ=America/Caracas

:: PASO 1: Verificación de syntax
py -3.12 -c "import ast; ast.parse(open('analytics_service.py', encoding='utf-8').read()); print('Syntax OK')" || exit /b 1

:: PASO 2: Ejecutar pytest
py -3.12 -m pytest tests/ -q --tb=short || exit /b 1

:: PASO 3: Ejecutar auditoría
py -3.12 scripts/audit_mavericks.py || exit /b 1

:: PASO 4: Re-análisis NBA con fixes
py -3.12 run_engine.py 2026-12-16 --reanalyze --slim --reason "fix live picks y Caracas" || exit /b 1

:: PASO 5: Re-análisis NHL con fixes
py -3.12 run_engine.py nhl 2026-12-16 --reanalyze --slim --reason "fix live picks y Caracas" || exit /b 1

:: PASO 6: Git operations
git add analytics_service.py data_connectors.py run_engine.py web/index.html web/style.css web_app.py nba_slim.db nhl_slim.db tests/ scripts/ README.md
git commit -m "fix: picks en vivo fallback, UI fecha, rendimiento y 2 picks obligatorios"
git push origin main || (git fetch origin main && git rebase origin main && git push origin main)

echo Tarea completada exitosamente
pause