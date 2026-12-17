@echo off
chcp 65001 >nul
cd /d "%~dp0"
set MAVERICKS_TZ=America/Caracas

echo === SYNTAX ===
py -3.12 -c "import ast; ast.parse(open('analytics_service.py', encoding='utf-8').read()); print('Syntax OK')"

echo === PYTEST ===
py -3.12 -m pytest tests/ -q --tb=short

echo === AUDIT ===
py -3.12 scripts/audit_mavericks.py

echo === REANALYZE NBA ===
py -3.12 run_engine.py 2026-12-16 --reanalyze --slim --reason "correccion hora Caracas y dos picks"

echo === REANALYZE NHL ===
py -3.12 run_engine.py nhl 2026-12-16 --reanalyze --slim --reason "correccion hora Caracas y dos picks"

echo === GIT ===
git add analytics_service.py data_connectors.py run_engine.py web/index.html nba_slim.db nhl_slim.db tests/ scripts/ README.md
git commit -m "fix: hora Caracas UTC-4, 2 picks por partido y UI sin solape"
git push origin main

echo === FIN ===
pause
