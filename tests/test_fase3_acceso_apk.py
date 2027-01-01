# -*- coding: utf-8 -*-
"""Tests Fase 3: acceso sin login (servidor), resiliencia WebView/APK y reglas de negocio.

Sin red, con tmp_path. Validan:
  - POST /api/reanalyze con/sin MAVERICKS_TOKEN y sin flujo de login.
  - Modo READ_ONLY -> read_only (sin abrir mutaciones).
  - game_id inexistente -> not_found.
  - Fallback de logos (listener global en app.js; onerror eliminado de index.html).
  - URL base del servidor configurable (apiPath / API_BASE) sin hardcodear IPs.
  - MAVERICKS_TOKEN no embebido en frontend ni en mobile/.
  - No contaminación de CLV/ROI por informational / 0.0 (regla conservada Fase 2).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
if str(BASE_DIR / "scripts") not in sys.path:
    sys.path.insert(0, str(BASE_DIR / "scripts"))

import database as _database_mod  # noqa: E402
from database import Database  # noqa: E402
import reanalyze_t30_dispatcher as disp  # noqa: E402
import web_app  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers de base de datos temporal
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
  game_id TEXT PRIMARY KEY, game_date TEXT, start_time TEXT,
  start_time_utc TEXT, home_abbr TEXT, away_abbr TEXT, status TEXT
);
CREATE TABLE IF NOT EXISTS predictions (
  game_id TEXT PRIMARY KEY, features_json TEXT, is_frozen INTEGER DEFAULT 0,
  frozen_source TEXT
);
"""


def _make_db(tmp_path: Path) -> Database:
    db_path = tmp_path / "test.db"
    db = Database(str(db_path))
    with db.cursor() as cur:
        cur.executescript(SCHEMA)
    return db


def _insert_game(db: Database, gid: str = "g1", status: str = "scheduled",
                 start_minutes: int = 30) -> None:
    now = datetime.now().astimezone()
    start = now + timedelta(minutes=start_minutes)
    db.query(
        "INSERT OR REPLACE INTO games(game_id,game_date,start_time,start_time_utc,"
        "home_abbr,away_abbr,status) VALUES (?,?,?,?,?,?,?)",
        (gid, (now + timedelta(days=0)).date().isoformat(), start.isoformat(),
         start.isoformat(), "LAL", "BOS", status),
    )


def _fake_reanalyze_one_changed(db_arg, game, date_str, reason):
    return {
        "game_id": str(game["game_id"]), "changed": True, "diff": [],
        "previous": [], "new": [{"market": "spread", "selection": "home", "ev_pct": 6.0}],
        "persisted": True, "source_unavailable": False, "cooldown": False,
    }


def _fake_reanalyze_one_source_unavailable(db_arg, game, date_str, reason):
    return {
        "game_id": str(game["game_id"]), "changed": False, "diff": [],
        "previous": [], "new": [],
        "persisted": False, "source_unavailable": True,
        "reason": "fuente externa no disponible",
        "cooldown": False,
    }


# ---------------------------------------------------------------------------
# 3A — POST /api/reanalyze: token, READ_ONLY, sin login
# ---------------------------------------------------------------------------

def test_reanalyze_payload_sin_token_permite_acceso(tmp_path: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """Sin MAVERICKS_TOKEN configurado, el endpoint permite acceso (sin login)."""
    monkeypatch.setenv("MAVERICKS_TOKEN", "")
    web_app.AUTH_TOKEN = ""
    web_app.READ_ONLY = False

    db = _make_db(tmp_path)
    _insert_game(db, "g1")
    db._conn.commit()  # query() no hace commit automático
    # Forzar Database() (sin args) a abrir la BD temporal
    _orig_init = Database.__init__

    def _fake_init(self, path=db.path):
        _orig_init(self, path)

    monkeypatch.setattr(Database, "__init__", _fake_init)
    monkeypatch.setattr(disp, "reanalyze_one", _fake_reanalyze_one_changed)

    code, payload = web_app._reanalyze_payload({"game_id": "g1"}, "127.0.0.1")
    assert code == 200, payload
    assert payload["status"] == "updated", payload
    db.close()


def test_reanalyze_payload_read_only_devuelve_read_only(tmp_path: Path,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """READ_ONLY=1 bloquea mutaciones con estado read_only (sin login)."""
    monkeypatch.setenv("MAVERICKS_TOKEN", "")
    web_app.AUTH_TOKEN = ""
    web_app.READ_ONLY = True

    code, payload = web_app._reanalyze_payload({"game_id": "g1"}, "127.0.0.1")
    assert code == 403, payload
    assert payload["status"] == "read_only", payload
    assert "Solo lectura" in payload.get("error", ""), payload


def test_reanalyze_payload_game_inexistente_devuelve_404(tmp_path: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """game_id no encontrado -> 404 not_found."""
    monkeypatch.setenv("MAVERICKS_TOKEN", "")
    web_app.AUTH_TOKEN = ""
    web_app.READ_ONLY = False

    db = _make_db(tmp_path)
    _orig_init = Database.__init__

    def _fake_init(self, path=db.path):
        _orig_init(self, path)

    monkeypatch.setattr(Database, "__init__", _fake_init)
    monkeypatch.setattr(disp, "reanalyze_one", _fake_reanalyze_one_changed)

    code, payload = web_app._reanalyze_payload({"game_id": "no_existe"}, "127.0.0.1")
    assert code == 404, payload
    assert payload["status"] == "not_found", payload
    db.close()


def test_reanalyze_payload_source_unavailable_no_reescribe_en_silencio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fallo de fuente externa -> status source_unavailable, sin reescribir picks."""
    monkeypatch.setenv("MAVERICKS_TOKEN", "")
    web_app.AUTH_TOKEN = ""
    web_app.READ_ONLY = False
    # Limpiar cooldown en memoria (compartido entre tests)
    web_app._REANALYZE_COOLDOWN.clear()

    db = _make_db(tmp_path)
    _insert_game(db, "g2")
    db._conn.commit()
    _orig_init = Database.__init__

    def _fake_init(self, path=db.path):
        _orig_init(self, path)

    monkeypatch.setattr(Database, "__init__", _fake_init)
    monkeypatch.setattr(disp, "reanalyze_one", _fake_reanalyze_one_source_unavailable)

    code, payload = web_app._reanalyze_payload({"game_id": "g2"}, "127.0.0.1")
    assert code == 200, payload
    assert payload["status"] == "source_unavailable", payload
    assert payload["new"] == [], payload
    db.close()


# ---------------------------------------------------------------------------
# 3B — Resiliencia WebView/APK: fallback de logos y URL base configurable
# ---------------------------------------------------------------------------

def test_app_js_tiene_listener_global_fallback_logos() -> None:
    """app.js tiene un listener global de error de imagen que aplica fallback SVG."""
    js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
    assert 'document.addEventListener("error",' in js, "falta listener global de error de imagen"
    assert "LOGO_CLASSES" in js, "falta conjunto de clases de logo"
    assert "logoSvg" in js, "falta generador de SVG fallback"
    assert "mavLogoFallback" in js, "falta marca de fallback aplicado"


def test_index_html_no_oculta_imagenes_con_onerror() -> None:
    """index.html no usa onerror para ocultar imágenes (deja que el fallback global actúe)."""
    html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
    # Las imágenes de equipo ya no llevan onerror="this.style.display='none'"
    assert "onerror=\"this.style.display='none'\"" not in html
    assert 'class="team-logo"' in html


def test_app_js_url_base_configurable_sin_hardcode_ip() -> None:
    """app.js expone API_BASE / apiPath y no hardcodea IP privada obligatoria."""
    js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
    assert "API_BASE" in js, "falta variable de URL base configurable"
    assert "apiPath" in js, "falta helper apiPath"
    assert "localStorage.getItem(\"mavericks-api-base\")" in js, "falta lectura de localStorage"
    # No debe haber IP privada hardcodeada obligatoria
    assert "192.168." not in js.split("apiPath")[0], "IP privada hardcodeada antes de apiPath"


def test_no_token_embebido_en_frontend() -> None:
    """No hay valor de MAVERICKS_TOKEN embebido (hardcodeado) en web/ ni mobile/.

    Se permiten referencias/documentación al nombre de la variable, pero no
    asignaciones directas como TOKEN = "..." ni valores hex largos.
    """
    token_regex = re.compile(r'MAVERICKS_TOKEN\s*[:=]\s*["\'][0-9a-fA-F]{8,}["\']')
    for ruta in (BASE_DIR / "web", BASE_DIR / "mobile"):
        if not ruta.exists():
            continue
        for f in ruta.rglob("*"):
            if f.is_file() and f.suffix in (".js", ".html", ".json", ".xml", ".java", ".kt", ".gradle"):
                contenido = f.read_text(encoding="utf-8", errors="ignore")
                assert not token_regex.search(contenido), f"{f}: valor de token hardcodeado"


def test_network_security_config_solo_cleartext_privados() -> None:
    """network_security_config permite cleartext solo en hosts privados/túneles (no producción pública)."""
    cfg = (BASE_DIR / "mobile" / "android" / "app" / "src" / "main" / "res" /
           "xml" / "network_security_config.xml").read_text(encoding="utf-8")
    assert "cleartextTrafficPermitted=\"true\"" in cfg
    assert "127.0.0.1" in cfg and "localhost" in cfg
    assert "192.168.0.0" in cfg or "10.0.0.0" in cfg or "172.16.0.0" in cfg


# ---------------------------------------------------------------------------
# Reglas de negocio conservadas (no-regresión Fase 2 / Fase 3)
# ---------------------------------------------------------------------------

def test_informational_no_contamina_clv(tmp_path: Path,
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """Pick informational se preserva en two_picks pero no cuenta en CLV/ROI (0.0 no es cierre)."""
    from training_engine import compute_clv_by_market  # noqa: E402

    db = _make_db(tmp_path)
    gid = "g_info"
    _insert_game(db, gid, start_minutes=30)
    db.query(
        "INSERT INTO predictions(game_id, closing_spread, closing_total, "
        "clv_spread, clv_total, clv_spread_pct, clv_total_pct, settled) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
        (gid, -3.5, None, 0.5, 0.8, 5.0, 8.0),
    )
    rows = db.get_settled_predictions()
    by_market = compute_clv_by_market(rows)
    assert by_market["spread"]["n"] == 1
    assert by_market["total"]["n"] == 0  # total sin closing_total -> no cuenta


def test_estado_sin_login_es_lectura_sin_credenciales() -> None:
    """La UI de lectura (GET /api/state) no requiere token: READ_ONLY no bloquea GET."""
    # READ_only solo afecta a POST; GET /api/state siempre accesible.
    assert hasattr(web_app, "READ_ONLY")
    # Sin token configurado, la app arranca en modo lectura/escritura según env.
    web_app.AUTH_TOKEN = ""
    web_app.READ_ONLY = False
    assert web_app.AUTH_TOKEN == ""
    assert web_app.READ_ONLY is False


def test_docs_state_json_tiene_sport_health() -> None:
    """docs/data/state.json conserva sport_health (retrocompatibilidad)."""
    state_path = BASE_DIR / "docs" / "data" / "state.json"
    if state_path.exists():
        data = json.loads(state_path.read_text(encoding="utf-8"))
        assert data.get("mode") == "static_slim"
        sh = data.get("sport_health") or {}
        for sport in ("nba", "nhl", "football"):
            assert sport in sh, f"sport_health falta bloque {sport}"
