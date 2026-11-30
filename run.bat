@echo off
setlocal
cd /d "%~dp0"
echo Iniciando MAVERICKS...
start "" "http://127.0.0.1:8765/"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" main.py
) else (
    python main.py
)
if errorlevel 1 pause
endlocal
