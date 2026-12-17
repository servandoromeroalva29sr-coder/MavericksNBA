$ErrorActionPreference = "Continue"
$env:MAVERICKS_TZ = "America/Caracas"
Start-Transcript -Path "deploy_log.txt" -Force

Write-Host "=== SYNTAX CHECK ==="
py -3.12 -c "import ast; ast.parse(open('analytics_service.py', encoding='utf-8').read()); print('Syntax OK')"

Write-Host "=== PYTEST ==="
py -3.12 -m pytest tests/ -q --tb=short

Write-Host "=== AUDITORIA ==="
py -3.12 scripts/audit_mavericks.py

Write-Host "=== REANALISIS NBA ==="
py -3.12 run_engine.py 2026-12-16 --reanalyze --slim --reason "correccion hora Caracas y dos picks" 2>&1 | Tee-Object -Append -FilePath "reanalyze_nba_error.txt"

Write-Host "=== REANALISIS NHL ==="
py -3.12 run_engine.py nhl 2026-12-16 --reanalyze --slim --reason "correccion hora Caracas y dos picks" 2>&1 | Tee-Object -Append -FilePath "reanalyze_nhl_error.txt"

Write-Host "=== CHECK SLIMS ==="
py -3.12 -c "import sqlite3; c=sqlite3.connect('nba_slim.db'); print('NBA games:'); c.execute('select away_abbr,home_abbr,start_time,start_time_utc,status from games where game_date=?',('2026-12-16',)); print(c.fetchall()); print('NBA preds:'); c.execute('select game_id,market,selection,odds,is_frozen from predictions where game_id in (select game_id from games where game_date=?)',('2026-12-16',)); print(c.fetchall()); c.close()"
py -3.12 -c "import sqlite3; c=sqlite3.connect('nhl_slim.db'); print('NHL games:'); c.execute('select away_abbr,home_abbr,start_time,start_time_utc,status from nhl_games where game_date=?',('2026-12-16',)); print(c.fetchall()); print('NHL preds:'); c.execute('select game_id,market,selection,odds,is_frozen from nhl_predictions where game_id in (select game_id from nhl_games where game_date=?)',('2026-12-16',)); print(c.fetchall()); c.close()"

Write-Host "=== GIT ==="
git status --short
git add analytics_service.py data_connectors.py run_engine.py web/index.html nba_slim.db nhl_slim.db tests/ scripts/ README.md
git commit -m "fix: hora Caracas UTC-4, 2 picks por partido y UI sin solape"
git push origin main

Stop-Transcript