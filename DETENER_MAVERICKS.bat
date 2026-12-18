@echo off
:: =====================================================================
:: DETENER_MAVERICKS.bat
:: Detiene el servidor local de MAVERICKS si quedo colgado
:: =====================================================================

@echo off
echo ==========================================
echo  MAVERICKS - Detener servidor local
echo ==========================================
echo.

echo Buscando procesos de python ejecutando web_app.py...

:: Matar cualquier proceso python que tenga web_app.py en la línea de comando
taskkill /F /IM python.exe /FI "WINDOWTITLE eq MAVERICKS*" >nul 2>&1
taskkill /F /IM python.exe /FI "MODULESIZE eq web_app.py" >nul 2>&1

:: Alternativa: buscar por nombre de ventana
for /f "tokens=2 delims=," %%a in ('tasklist /V /FO CSV ^| findstr /i "web_app.py" ^| findstr /i "python"') do (
    set "PID=%%a"
    set "PID=!PID:"=!"
    if defined PID (
        echo Matando proceso PID: !PID!
        taskkill /PID !PID! /F >nul 2>&1
    )
)

echo.
echo Procesos terminados (si los hubo).
echo Si el servidor no responde, reinicia tu PC o usa el Administrador de tareas.
echo.
pause
endlocal