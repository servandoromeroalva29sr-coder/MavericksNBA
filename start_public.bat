@echo off
setlocal
cd /d "%~dp0"
set MAVERICKS_READ_ONLY=1
echo Iniciando MAVERICKS en modo SOLO LECTURA...
start "MAVERICKS" cmd /c python main.py
timeout /t 4 >nul
echo Abriendo tunel Cloudflare...
start "TUNNEL" cmd /c ""C:\Program Files (x86)\cloudflared\cloudflared.exe" tunnel --url http://127.0.0.1:8765"
echo Listo. Revisa la ventana TUNNEL para la URL trycloudflare.com
endlocal