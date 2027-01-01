"""Lanzador de MAVERICKS 3.0 en puerto dedicado (default 8775) sin colisionar con Chronos (8765)."""
from __future__ import annotations

import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
os.chdir(BASE_DIR)
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

os.environ.setdefault("MAVERICKS_TZ", "America/Caracas")
os.environ.setdefault("MAVERICKS_READ_ONLY", "0")
os.environ.setdefault("MAVERICKS_NO_BROWSER", "1")


def _parse_port() -> int:
    raw = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("MAVERICKS_PORT", "8775")
    try:
        port = int(raw)
    except ValueError:
        port = 8775
    if port == 8765:
        print("[AVISO] Puerto 8765 reservado para Chronos; cambiando a 8775.", flush=True)
        port = 8775
    return port


def _port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def _open_when_ready(port: int, timeout_sec: float = 45.0) -> None:
    url = f"http://127.0.0.1:{port}/"
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if _port_open("127.0.0.1", port):
            print(f"[OK] Servidor listo en {url} — abriendo navegador...", flush=True)
            webbrowser.open(url)
            return
        time.sleep(0.5)
    print(f"[AVISO] El servidor tardó más de {int(timeout_sec)}s en abrir el puerto {port}.", flush=True)


def main() -> None:
    port = _parse_port()
    if _port_open("127.0.0.1", port):
        print(f"[ERROR] El puerto {port} ya está en uso. Prueba con otro (ej: 8785).", flush=True)
        raise SystemExit(1)

    print("=================================================", flush=True)
    print(" MAVERICKS 3.0 - Servidor local independiente", flush=True)
    print(f" Puerto : {port} (Chronos en 8765 intacto)", flush=True)
    print(f" URL    : http://127.0.0.1:{port}/", flush=True)
    print(f" TZ     : {os.environ.get('MAVERICKS_TZ')}", flush=True)
    print("=================================================", flush=True)
    print("Cargando módulos (puede tardar ~10-15 segundos)...", flush=True)

    threading.Thread(target=_open_when_ready, args=(port,), daemon=True).start()
    import web_app

    web_app.serve(host="0.0.0.0", port=port, open_browser=False)


if __name__ == "__main__":
    main()
