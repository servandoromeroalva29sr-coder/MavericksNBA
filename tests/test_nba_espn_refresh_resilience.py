"""Tests de resiliencia del refresh complementario ante ESPN caído.

Simula respuestas None (fetch_json_backoff devuelve None ante un 401,
sin lanzar) en lesiones/alineaciones/estadísticas/boxscores y verifica
que el refresh falla de forma controlada: sin AttributeError por
``.get()`` sobre None, sin reintentos en 401/403, con headers de
navegador y en ejecución secuencial (sin ráfagas que disparen el 401).
"""
import sys
import threading
import time
from pathlib import Path
from urllib.error import HTTPError

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import data_connectors as dc  # noqa: E402
from config import local_today  # noqa: E402
from data_connectors import (  # noqa: E402
    DataConnector,
    _parse_confirmed_lineup,
    _parse_espn_team_stats,
    _parse_injuries,
    _parse_roster_preview,
    fetch_json_backoff,
)


class FakeDB:
    def __init__(self):
        self.injury_snapshots = []
        self.lineups_saved = []
        self.team_stats_saved = []
        self.boxscores_saved = []

    def get_team_stats(self, abbr, as_of_date=None):
        return None

    def save_team_stats(self, rows):
        self.team_stats_saved.extend(rows)

    def save_game_lineups(self, game_id, lineups):
        self.lineups_saved.append((game_id, lineups))

    def save_injury_snapshot(self, records, game_id=None, source=None):
        self.injury_snapshots.extend(records)
        return records

    def save_game_boxscore(self, game_id, payload):
        self.boxscores_saved.append((game_id, payload))


def _connector_none(monkeypatch):
    """Connector cuyo _paced_json siempre devuelve None (como ante un 401)."""
    db = FakeDB()
    connector = DataConnector(db)
    monkeypatch.setattr(connector, "_paced_json", lambda *a, **k: None)
    return connector, db


def _today_game(**overrides):
    game = {
        "game_id": "401910115",
        "source_game_id": "401910115",
        "game_date": local_today().isoformat(),
        "home_abbr": "CLE",
        "away_abbr": "SAS",
        "status": "Scheduled",
    }
    game.update(overrides)
    return game


class TestNonePayloadComplementaryRefresh:
    def test_injuries_none_payload_no_exception(self, monkeypatch):
        monkeypatch.setattr(dc, "fetch_game_injuries_espn", lambda gid: [])
        connector, db = _connector_none(monkeypatch)
        connector._refresh_injuries([_today_game()])  # no debe lanzar
        assert db.injury_snapshots == []

    def test_lineups_none_payload_no_exception(self, monkeypatch):
        connector, db = _connector_none(monkeypatch)
        connector._refresh_lineups([_today_game()])  # no debe lanzar
        assert len(db.lineups_saved) == 1
        _gid, lineups = db.lineups_saved[0]
        assert lineups["confirmed"] is False
        assert lineups["home"] == []
        assert lineups["away"] == []

    def test_team_stats_none_payload_no_exception(self, monkeypatch):
        connector, db = _connector_none(monkeypatch)
        connector._refresh_team_stats([_today_game()])  # no debe lanzar
        assert db.team_stats_saved == []

    def test_final_boxscores_none_summary_no_exception(self, monkeypatch):
        class FakeLive:
            def summary(self, espn_id):
                return None

        monkeypatch.setattr(dc, "LiveConnector", FakeLive)
        connector, db = _connector_none(monkeypatch)
        saved = connector._capture_final_boxscores([_today_game(status="Final")])
        assert saved == 0
        assert db.boxscores_saved == []

    def test_parsers_tolerate_none(self):
        assert _parse_injuries(None) == []
        assert _parse_confirmed_lineup(None, "CLE") == []
        assert _parse_roster_preview(None) == []
        assert _parse_espn_team_stats(None, "CLE") is None


class TestFetchBackoff401:
    @pytest.mark.parametrize("code", [401, 403])
    def test_401_403_fails_controlled_without_retries(self, monkeypatch, code):
        calls = {"n": 0}

        def fake_urlopen(request, timeout=None):
            calls["n"] += 1
            raise HTTPError(request.full_url, code, "Unauthorized", {}, None)

        monkeypatch.setattr(dc, "urlopen", fake_urlopen)
        result = fetch_json_backoff(
            "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard",
            source=f"test-espn-{code}-controlled",
            max_attempts=3,
        )
        assert result is None
        assert calls["n"] == 1  # sin reintentos ante bloqueo de acceso

    def test_sends_browser_user_agent_and_accept_json(self, monkeypatch):
        captured = {}

        class FakeResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b'{"ok": true}'

        def fake_urlopen(request, timeout=None):
            captured["headers"] = {k.lower(): v for k, v in request.headers.items()}
            return FakeResponse()

        monkeypatch.setattr(dc, "urlopen", fake_urlopen)
        result = fetch_json_backoff(
            "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard",
            source="test-espn-headers",
        )
        assert result == {"ok": True}
        assert "Mozilla/5.0" in captured["headers"].get("user-agent", "")
        assert captured["headers"].get("accept") == "application/json"


class TestComplementarySequential:
    def test_runs_sequentially_and_isolates_failures(self, monkeypatch):
        connector, _db = _connector_none(monkeypatch)
        state = {"active": 0, "max_active": 0, "calls": []}
        lock = threading.Lock()

        def make(name, fail=False):
            def _fn(games):
                with lock:
                    state["active"] += 1
                    state["max_active"] = max(state["max_active"], state["active"])
                try:
                    time.sleep(0.02)
                    if fail:
                        raise RuntimeError("boom simulado")
                finally:
                    with lock:
                        state["active"] -= 1
                        state["calls"].append(name)

            return _fn

        connector._refresh_injuries = make("injuries", fail=True)
        connector._refresh_lineups = make("lineups")
        connector._refresh_team_stats = make("team_stats")
        connector._capture_final_boxscores = make("boxscores")

        # No debe propagar la excepción de injuries al resto del refresh.
        connector._refresh_complementary([_today_game()])

        assert state["calls"] == ["injuries", "lineups", "team_stats", "boxscores"]
        assert state["max_active"] == 1  # secuencial: sin ráfagas paralelas
