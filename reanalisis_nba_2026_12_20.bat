@echo off
set MAVERICKS_TZ=America/Caracas
set MAVERICKS_NO_BACKUP=1
cd /d "C:\Users\Jose\Documents\NBA PREDICCION"
py -3.12 run_engine.py 2026-12-20 --reanalyze --slim --reason "reanalisis NBA 2026-12-20"
