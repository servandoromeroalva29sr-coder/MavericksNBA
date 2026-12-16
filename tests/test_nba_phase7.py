"""Tests Fase 7 — start_time ISO en origen, compatibilidad y consumidores."""
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))


class TestIsoLocalDatetime:
    def test_utc_input_becomes_full_local_iso(self):
        from data_connectors import _iso_local_datetime, _iso_local_time
        raw = "2026-12-15T02:00:00Z"
        expected = datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%dT%H:%M:%S")
        assert _iso_local_datetime(raw) == expected
        assert len(expected) == 19 and expected[10] == "T"
        # Compatibilidad: el helper viejo sigue devolviendo HH:MM.
        assert _iso_local_time(raw) == expected[11:16]

    def test_naive_and_garbage(self):
        from data_connectors import _iso_local_datetime, _iso_local_time
        assert _iso_local_datetime("2026-12-14T22:00:00") == "2026-12-14T22:00:00"
        assert _iso_local_datetime(None) is None
        assert _iso_local_datetime("garbage") is None
        assert _iso_local_time(None) is None

    def test_espn_event_parser_stores_full_iso(self):
        from data_connectors import _parse_espn_event
        event = {
            "id": "401910999", "date": "2026-12-15T02:00:00Z", "season": {"year": 2026},
            "status": {"type": {"state": "pre", "name": "STATUS_SCHEDULED"}, "period": 0, "displayClock": ""},
            "competitions": [{"competitors": [
                {"homeAway": "home", "team": {"id": 15, "abbreviation": "MIL"}, "score": "0"},
                {"homeAway": "away", "team": {"id": 20, "abbreviation": "PHI"}, "score": "0"},
            ], "venue": {}}],
        }
        game, _odds = _parse_espn_event(event, "2026-12-14")
        expected = datetime.fromisoformat("2026-12-15T02:00:00+00:00").astimezone().strftime("%Y-%m-%dT%H:%M:%S")
        assert game["start_time"] == expected
        assert game["game_date"] == "2026-12-14"


class TestFreezeConsumer:
    def _connector(self):
        import data_connectors as dc

        class FakeDB:
            def __init__(self):
                self.frozen = []

            def freeze_market_lines(self, gid):
                self.frozen.append(gid)
                return 1

        conn = dc.DataConnector(FakeDB())
        return conn

    def test_freezes_new_iso_and_old_time_only_formats(self):
        conn = self._connector()
        soon_dt = datetime.now() + timedelta(hours=1)
        soon_iso = soon_dt.strftime("%Y-%m-%dT%H:%M:%S")
        today = datetime.now().date().isoformat()
        soon_time = soon_dt.strftime("%H:%M")
        far_iso = (datetime.now() + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%S")
        conn._freeze_upcoming_games([
            {"game_id": "new_iso", "status": "Scheduled", "game_date": today, "start_time": soon_iso},
            {"game_id": "old_fmt", "status": "Scheduled", "game_date": soon_dt.date().isoformat(), "start_time": soon_time},
            {"game_id": "far_away", "status": "Scheduled", "game_date": today, "start_time": far_iso},
            {"game_id": "no_time", "status": "Scheduled", "game_date": today, "start_time": None},
        ])
        assert conn.db.frozen == ["new_iso", "old_fmt"]


class TestUiTimeOnly:
    def test_time_only_handles_both_formats(self):
        from web_app import _time_only
        assert _time_only("2026-12-14T22:00:00") == "22:00"
        assert _time_only("22:00") == "22:00"
        assert _time_only("") == ""


class TestBackfillEligibilityFallback:
    def test_uses_game_id_as_espn_id_when_source_missing(self, monkeypatch):
        import data_connectors as dc

        class FakeDB:
            def __init__(self):
                self.saved = {}
                self.sql = ""

            def query(self, sql, args=()):
                self.sql = sql
                return [{"game_id": "401909050", "espn_id": "401909050"}]

            def save_game_boxscore(self, gid, payload):
                self.saved[gid] = payload

        seen = []

        class FakeLive:
            def summary(self, espn_id):
                seen.append(espn_id)
                return {"team_totals": [{"team": {"abbreviation": "MIL"}}],
                        "players_raw": [{"team": {"abbreviation": "MIL"}}]}

        monkeypatch.setattr(dc, "LiveConnector", FakeLive)
        conn = dc.DataConnector(FakeDB())
        res = conn.backfill_final_boxscores(limit=5)
        assert "GLOB" in conn.db.sql  # elegibilidad numerica ESPN en SQL
        assert seen == ["401909050"] and res["saved"] == 1


class TestCaptureClosingWithIsoStored:
    def test_full_iso_start_time_captured_in_window(self, tmp_path):
        from config import local_now
        from database import Database
        db = Database(tmp_path / "mini.db")
        try:
            start = (local_now() + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")
            db.upsert_games([{"game_id": "gciso", "game_date": start[:10], "start_time": start,
                              "home_abbr": "MIL", "away_abbr": "PHI", "status": "Scheduled",
                              "source": "espn"}])
            db.save_market_line("gciso", "spread", "home", -5.5, 1.91, source="espn_core")
            assert db.capture_closing_for_scheduled() >= 1
            assert "spread:home_closing" in db.get_market_lines("gciso")
        finally:
            db.close()
