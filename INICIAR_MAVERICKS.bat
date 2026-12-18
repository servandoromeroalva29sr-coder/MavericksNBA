@echo off
:: =====================================================================
:: INICIAR_MAVERICKS.bat
:: Lanzador local de MAVERICKS 3.0 en Windows (doble clic)
::
:: 1. Entra en la carpeta del proyecto
:: 2. Activa el entorno virtual .venv
:: 3. Configura MAVERICKS_TZ=America/Caracas
:: 4. Actualiza desde GitHub (git pull + git lfs pull)
:: 5. Levanta el servidor web_app.py en el puerto 8765
:: 6. Abre http://127.0.0.1:8765/ en el navegador
:: 7. Muestra la IP local para acceder desde el móvil en LAN
:: =====================================================================

@echo off
setlocal EnableDelayedExpansion

:: --- Paso 1: ir a la carpeta del proyecto ---
cd /d "%~dp0"
echo.
echo ==========================================
echo  MAVERICKS 3.0 - Lanzador local (Windows)
echo ==========================================
echo Carpeta: %CD%
echo.

:: --- Paso 2: activar entorno virtual .venv ---
echo [1/6] Activando entorno virtual .venv...
if not exist ".venv\Scripts\activate.bat" (
    echo ADVERTENCIA: No se encontro .venv\Scripts\activate.bat
    echo Usando python del sistema...
    set PY=python
) else (
    call .venv\Scripts\activate.bat
    set PY=python
)

:: --- Paso 3: zona horaria Caracas (UTC-4) ---
echo [2/6] Configurando zona horaria MAVERICKS_TZ=America/Caracas
set MAVERICKS_TZ=America/Caracas
set MAVERICKS_READ_ONLY=0
set MAVERICKS_NO_BROWSER=0

:: --- Paso 4: actualizar desde GitHub ---
echo [3/6] Actualizando desde GitHub...
git pull --rebase origin main >nul 2>nul
if %ERRORLEVEL% neq 0 (
    echo.
    echo  AVISO: git pull fallo (posibles cambios locales sin commitear).
    echo     Se continuara con las bases de datos locales existentes.
    echo.
) else (
    echo OK: repositorio actualizado.
)

echo [4/6] Descargando bases slim con Git LFS...
git lfs pull >nul 2>nul
if %ERRORLEVEL% neq 0 (
    echo ADVERTENCIA: git lfs fallo. Se usaran las bases locales existentes.
) else (
    echo OK: bases slim sincronizadas.
)

:: Verificar bases slim (informativo)
for %%f in (nba_slim.db nhl_slim.db football_slim.db) do (
    if exist "%%f" (
        echo   OK: %%f presente
    ) else (
        echo   AVISO: %%f no encontrada (la app usara estado vacio)
    )
)

:: --- Paso 5: mostrar IP local para acceso desde movil ---
echo [5/6] Detectando IP local para acceso desde movil...
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr "Direcci�n IPv4"') do (
    set "IP_LOCAL=%%a"
    set "IP_LOCAL=!IP_LOCAL: =!"
    if not "!IP_LOCAL!"=="127.0.0.1" (
        echo   IP local para movil: !IP_LOCAL!
        echo   URL movil: http://!IP_LOCAL!:8765/
    )
)

:: --- Paso 6: lanzar servidor ---
echo [6/6] Levantando servidor en http://127.0.0.1:8765/
echo   Puerto: 8765
echo   URL local: http://127.0.0.1:8765/
echo   Presiona Ctrl+C para detener el servidor.
echo.
echo ==========================================
echo.

:: Lanzar web_app.py (puerto 8765 por defecto, bind 0.0.0.0 para LAN)
start "MAVERICKS" cmd /k "python web_app.py"

:: Abrir navegador en la URL local
start "" "http://127.0.0.1:8765/"

echo.
echo Servidor iniciado. La consola de python se abrio en una ventana aparte.
echo Si no se abre el navegador, ve a: http://127.0.0.1:8765/
echo.
pause
endlocal