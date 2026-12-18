#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WSGI configuration for MAVERICKS on PythonAnywhere.

COPIAR ESTE ARCHIVO EN EL WEB TAB DE PYTHONANYWHERE como el archivo WSGI,
ej.: /var/www/volker_pythonanywhere_com_wsgi.py

web_app.py usa http.server (no Flask). Este adaptador traduce cada
petición WSGI a do_GET/do_POST del handler personalizado, sin lanzar
ThreadingHTTPServer ni hilos de refresco/backup (que llamarían a ESPN,
bloqueado en el plan gratuito).
"""
import io
import json
import os
import sys

# =====================================================================
# 1. Ruta del proyecto
# =====================================================================
PROJECT_DIR = "/home/volker/MAVERICKS"
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

# =====================================================================
# 2. Variables de entorno (antes de importar web_app)
# =====================================================================
os.environ.setdefault("MAVERICKS_READ_ONLY", "1")
os.environ.setdefault("MAVERICKS_TZ", "America/Caracas")
os.environ.setdefault("MAVERICKS_NO_BACKUP", "1")
os.environ.setdefault("MAVERICKS_DB", os.path.join(PROJECT_DIR, "nba_slim.db"))
os.environ.setdefault("MAVERICKS_NHL_DB", os.path.join(PROJECT_DIR, "nhl_slim.db"))
os.environ.setdefault("MAVERICKS_FOOTBALL_DB", os.path.join(PROJECT_DIR, "football_slim.db"))

# =====================================================================
# 3. Importar web_app (no lanza servidor al importar, gracias al guard if __name__)
# =====================================================================
from web_app import Dashboard, make_handler  # noqa: E402

# =====================================================================
# 4. Instanciar Dashboard (constructor solo abre SQLite; no llama a ESPN)
# =====================================================================
_dashboard = Dashboard()
_HandlerClass = make_handler(_dashboard)

# =====================================================================
# 5. Parcheo para plan gratuito de PythonAnywhere (sin internet saliente)
# =====================================================================
# Nunca llamar a ESPN/OddsAPI para overlay en vivo
_dashboard._live_overlay = lambda days: {}
# Nunca lanzar refresco en background
_dashboard.request_refresh = lambda force=False: False


class _ResponseCapture:
    """Captura status, headers y body del _send() del handler."""
    def __init__(self):
        self.status = "200 OK"
        self.headers = []
        self.body = b""

    def capture(self, status, content, content_type):
        self.status = f"{status} OK" if 100 <= status < 600 else str(status)
        self.headers = [
            ("Content-Type", content_type),
            ("Cache-Control", "no-store"),
            ("Content-Length", str(len(content))),
            ("X-Content-Type-Options", "nosniff"),
            ("X-Frame-Options", "DENY"),
            ("Referrer-Policy", "no-referrer"),
        ]
        self.body = content


class _Headers:
    """Wrapper simple de cabeceras HTTP del entorno WSGI."""
    def __init__(self, d):
        self._d = d

    def get(self, key, default=None):
        return self._d.get(key, default)

    def __getitem__(self, key):
        return self._d[key]

    def get_all(self, key):
        v = self._d.get(key)
        return [v] if v is not None else []

    def __contains__(self, key):
        return key in self._d


def _build_wsgi_headers(environ):
    """Convierte el environ de WSGI en un objeto headers para el handler."""
    headers = {}
    for key, value in environ.items():
        if key.startswith("HTTP_"):
            name = key[5:].replace("_", "-")
            headers[name] = value
    if environ.get("CONTENT_TYPE"):
        headers["Content-Type"] = environ["CONTENT_TYPE"]
    if environ.get("CONTENT_LENGTH"):
        headers["Content-Length"] = environ["CONTENT_LENGTH"]
    return _Headers(headers)


def application(environ, start_response):
    """Punto de entrada WSGI para PythonAnywhere."""
    cap = _ResponseCapture()

    # Crear instancia del handler sin llamar a BaseHTTPRequestHandler.__init__
    # (evita que intente leer de un socket real)
    handler = _HandlerClass.__new__(_HandlerClass)
    handler.server_version = "MavericksDashboard/1.0"
    handler.path = environ.get("PATH_INFO", "/")
    qs = environ.get("QUERY_STRING", "")
    if qs:
        handler.path += "?" + qs
    handler.command = environ.get("REQUEST_METHOD", "GET")
    handler.headers = _build_wsgi_headers(environ)

    # Leer body de POST si lo hay
    try:
        length = int(environ.get("CONTENT_LENGTH") or 0)
    except (ValueError, TypeError):
        length = 0
    body = environ["wsgi.input"].read(length) if length > 0 else b""
    handler.rfile = io.BytesIO(body)
    handler.wfile = io.BytesIO()

    # Capturar respuesta en lugar de escribir a socket
    handler._send = lambda status, content, content_type: cap.capture(status, content, content_type)

    try:
        if handler.command == "GET":
            handler.do_GET()
        elif handler.command == "POST":
            handler.do_POST()
        else:
            cap.capture(405, json.dumps({"error": "Method not allowed"}).encode("utf-8"), "application/json")
    except Exception as exc:
        cap.capture(500, json.dumps({"error": f"{type(exc).__name__}: {exc}"}).encode("utf-8"), "application/json")

    start_response(cap.status, cap.headers)
    return [cap.body]
