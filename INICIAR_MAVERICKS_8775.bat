@echo off
:: =====================================================================
:: INICIAR_MAVERICKS_8775.bat
:: Lanzador local de MAVERICKS 3.0 en puerto independiente (8775)
:: para NO chocar con Chronos (puerto 8765).
::
:: Uso:
::   - Doble clic: inicia en http://127.0.0.1:8775/
::   - Opcional por consola: INICIAR_MAVERICKS_8775.bat 8888
:: =====================================================================
setlocal EnableDelayedExpansion
title MAVERICKS_8775

cd /d "%~dp0"

set "MAVERICKS_PORT=%~1"
if "!MAVERICKS_PORT!"=="" set "MAVERICKS_PORT=8775"
if "!MAVERICKS_PORT!"=="8765" set "MAVERICKS_PORT=8775"

if exist ".venv\Scripts\python.exe" (
    set "PY=.venv\Scripts\python.exe"
) else (
    set "PY=python"
)

echo.
echo Iniciando MAVERICKS en puerto !MAVERICKS_PORT!...
echo (El navegador se abrira automaticamente cuando el servidor este listo.)
echo (Para detenerlo, cierra esta ventana o presiona Ctrl+C.)
echo.

"%PY%" run_mavericks_port.py !MAVERICKS_PORT!

echo.
echo El servidor se detuvo (codigo %ERRORLEVEL%).
pause
endlocal
