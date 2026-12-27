"""Tests Fase 4 — players persistido/backfill, prob. cruda vs encogida, cierre/CLV, shadow sin fuga."""
import sys
from datetime import timedelta
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from model_engine import build_market_rows, ev_per_unit, kelly_fraction, market_probabilities  # noqa: E402


class FakeDB:
    def __init__(self):
        self.saved = {}

    def save_game_boxscore(self, game_id, payload):
        self.saved[game_id] = payload


def _connector(monkeypatch, summaries):
    import data_connectors as dc

    class FakeLive:
        def summary(self, espn_id):
            out = summaries[espn_id]
            if isinstance(out, Exception):
                raise out
            return out

    monkeypatch.setattr(dc, "LiveConnector", FakeLive)
    return dc.DataConnector(FakeDB())


class TestPlayersPersistence:
    def test_capture_stores_teams_and_players(self, monkeypatch):
        summaries = {"401000001": {
            "team_totals": [{"team": {"abbreviation": "MIL"}, "statistics": [{"name": "turnovers", "displayValue": "8"}]}],
            "players_raw": [{"team": {"abbreviation": "MIL"}, "statistics": [{"keys": ["minutes"], "athletes": []}]}],
        }}
        conn = _connector(monkeypatch, summaries)
        games = [{"game_id": "g1", "status": "Final", "source_game_id": "401000001", "boxscore": None}]
        assert conn._capture_final_boxscores(games) == 1
        payload = conn.db.saved["g1"]
        assert payload["teams"] and payload["players"]

    def test_capture_teams_only_legacy_compatible(self, monkeypatch):
        summaries = {"401000002": {"team_totals": [{"team": {"abbreviation": "MIL"}, "statistics": []}]}}
        conn = _connector(monkeypatch, summaries)
        games = [{"game_id": "g2", "status": "Final", "source_game_id": "401000002"}]
        assert conn._capture_final_boxscores(games) == 1
        assert "players" not in conn.db.saved["g2"]  # sin players en origen: no se inventa

    def test_backfill_bounded_with_error_isolation(self, monkeypatch):
        summaries = {
            "e1": {"team_totals": [{"team": {"abbreviation": "MIL"}}], "players_raw": [{"team": {}}]},
            "e2": RuntimeError("boom"),
            "e3": {"team_totals": [{"team": {"abbreviation": "MIL"}}]},
        }
        conn = _connector(monkeypatch, summaries)
        rows = [{"game_id": "g1", "source_game_id": "e1"},
                {"game_id": "g2", "source_game_id": "e2"},
                {"game_id": "g3", "source_game_id": "e3"}]

        def fake_query(sql, args=()):
            if "json_extract" in sql:
                raise RuntimeError("no json1")
            return rows[: int(args[-1])]

        conn.db.query = fake_query
        res = conn.backfill_final_boxscores(limit=2)
        assert res["attempted"] == 2 and res["saved"] == 1 and len(res["errors"]) == 1
        res3 = conn.backfill_final_boxscores(limit=3)
        assert res3["attempted"] == 3 and res3["saved"] == 2


class TestClosingMarking:
    def _offer(self, explicit_close=False):
        home = {"open": {"pointSpread": {"alternateDisplayValue": "-5.5"}, "moneyLine": {"value": 1.91}},
                "current": {"pointSpread": {"alternateDisplayValue": "-6.5"}, "moneyLine": {"value": 1.95}}}
        away = {"open": {"pointSpread": {"alternateDisplayValue": "5.5"}, "moneyLine": {"value": 1.91}},
                "current": {"pointSpread": {"alternateDisplayValue": "6.5"}, "moneyLine": {"value": 1.87}}}
        offer = {"provider": {"id": "100", "name": "DraftKings"},
                 "open": {"total": {"alternateDisplayValue": "224.5"}},
                 "current": {"total": {"alternateDisplayValue": "226.5"}},
                 "homeTeamOdds": home, "awayTeamOdds": away}
        if explicit_close:
            offer["closing"] = {"total": {"alternateDisplayValue": "228.5"}}
            home["closing"] = {"pointSpread": {"alternateDisplayValue": "-7.5"}, "moneyLine": {"value": 2.05}}
            away["closing"] = {"pointSpread": {"alternateDisplayValue": "7.5"}, "moneyLine": {"value": 1.80}}
        return offer

    def _fetch(self, monkeypatch, explicit_close):
        import data_connectors as dc
        payload = {"items": [self._offer(explicit_close)]}
        monkeypatch.setattr(dc, "fetch_json_backoff", lambda *a, **k: payload)
        conn = dc.DataConnector(FakeDB())
        conn._disk_cache_get = lambda *a, **k: None
        conn._disk_cache_set = lambda *a, **k: None
        return conn.fetch_espn_core_odds_for_game("401000009")[0]

    def test_current_only_is_approximate_closing(self, monkeypatch):
        best = self._fetch(monkeypatch, explicit_close=False)
        assert best["closing_verified"] is False
        assert best["closing"]["spread_home"] == best["current"]["spread_home"] == -6.5

    def test_explicit_closing_block_is_verified(self, monkeypatch):
        best = self._fetch(monkeypatch, explicit_close=True)
        assert best["closing_verified"] is True
        assert best["closing"]["spread_home"] == -7.5
        assert best["closing"]["total"] == 228.5

    def test_capture_closing_copies_with_suffix_and_updates_prediction(self, tmp_path):
        from config import local_now
        from database import Database
        db = Database(tmp_path / "mini.db")
        try:
            start = (local_now() + timedelta(minutes=15)).isoformat()
            db.upsert_games([{"game_id": "gc1", "game_date": start[:10], "start_time": start,
                              "home_abbr": "MIL", "away_abbr": "PHI", "status": "Scheduled",
                              "source": "espn"}])
            db.save_market_line("gc1", "spread", "home", -5.5, 1.91, source="espn_core")
            db.save_market_line("gc1", "ml", "home", None, 1.91, source="espn_core")
            db.save_market_line("gc1", "total", "over", 224.5, 1.91, source="espn_core")
            db.execute("INSERT INTO predictions(game_id) VALUES ('gc1')")
            captured = db.capture_closing_for_scheduled()
            assert captured >= 3
            lines = db.get_market_lines("gc1")
            assert lines["spread:home_closing"]["is_closing"] == 1
            assert lines["spread:home_closing"]["source"].endswith("+closing_capture")
            pred = db.query_one("SELECT closing_spread, closing_ml_home FROM predictions WHERE game_id='gc1'")
            assert pred["closing_spread"] == -5.5 and pred["closing_ml_home"] == 1.91
            assert db.capture_closing_for_scheduled() == 0  # idempotente
        finally:
            db.close()


class TestRawVsShrunkProbabilities:
    def test_market_probabilities_exposes_raw_keys(self):
        proj = {"exp_margin": 0.5, "exp_total": 220.0, "home_pts": 110.25,
                "away_pts": 109.75, "possessions": 100.0}
        probs = market_probabilities(proj, lines={"ml_home": -120, "ml_away": 100})
        assert probs["ml_home_raw"] != probs["ml_home"]
        # La cruda se aleja mas del mercado (0.545 impl.) que la encogida.
        assert abs(probs["ml_home_raw"] - 0.545) > abs(probs["ml_home"] - 0.545)
        assert probs["spread_home_raw"] == probs["spread_home"]

    def test_ev_matches_displayed_shrunk_probability_and_kelly(self):
        proj = {"exp_margin": 2.0, "exp_total": 220.0, "home_pts": 111.0, "away_pts": 109.0}
        probs = {
            "ml_home": 0.56, "ml_home_raw": 0.62,
            "ml_away": 0.44, "ml_away_raw": 0.38,
            "lines": {"spread_home": -2.5, "total": 220.5, "home_tt": 110.5, "away_tt": 109.5},
            "push": {},
        }
        odds = {"ml:home": {"odds": 1.91}, "ml:away": {"odds": 1.91}}
        rows = build_market_rows(proj, probs, odds=odds)
        row = next(r for r in rows if r["key"] == "ml:home")
        assert row["prob_raw"] == pytest.approx(0.62)
        assert row["prob_shrunk"] < row["prob_raw"]
        assert row["prob"] == pytest.approx(row["prob_shrunk"], abs=1e-3)
        assert row["ev"] == pytest.approx(ev_per_unit(row["prob"], 1.91, 0.0))
        assert row["kelly"] == pytest.approx(kelly_fraction(row["prob"], 1.91, 0.0))

    def test_negative_ev_is_reported_when_price_is_available(self):
        proj = {"exp_margin": 0.0, "exp_total": 220.0, "home_pts": 110.0, "away_pts": 110.0}
        probs = {
            "ml_home": 0.50, "ml_home_raw": 0.51,
            "ml_away": 0.50, "ml_away_raw": 0.49,
            "lines": {"spread_home": -0.5, "total": 220.5, "home_tt": 110.5, "away_tt": 109.5},
            "push": {},
        }
        odds = {"ml:home": {"odds": 1.91}, "ml:away": {"odds": 1.91}}
        rows = build_market_rows(proj, probs, odds=odds)
        row = next(r for r in rows if r["key"] == "ml:home")
        assert row["ev"] is not None and row["ev"] < 0
        assert row["ev"] == pytest.approx(ev_per_unit(row["prob"], 1.91, 0.0))


class TestShadowBootstrapNoLeakage:
    def test_bootstrap_samples_asof_and_chronological_split(self, tmp_path):
        from database import Database
        from training_engine import _chronological_split, _recompute_metrics, bootstrap_samples
        db = Database(tmp_path / "shadow.db")
        try:
            games = []
            for day in range(1, 41):
                home, away = ("BOS", "NYK") if day % 2 else ("NYK", "BOS")
                hs = 108 + (day % 7)
                as_ = 104 + (day % 5)
                games.append({
                    "game_id": f"2026-10-{day:02d}:{away}@{home}", "game_date": f"2026-10-{day:02d}",
                    "home_abbr": home, "away_abbr": away, "status": "Final",
                    "home_score": hs, "away_score": as_, "source": "espn",
                })
            db.upsert_games(games)
            result = bootstrap_samples(db, days=90, max_games=100)
            assert result["created"] > 0
            samples = db.get_training_samples(500)
            assert samples
            for s in samples:
                assert s["features"]["meta"]["stats_as_of"] < s["game_date"]
            metrics = _recompute_metrics(samples, db.get_active_weights())
            assert metrics["n"] > 0 and metrics["mae_margin"] is not None
            split = _chronological_split(sorted(samples, key=lambda s: (s["game_date"], s["game_id"])), 8)
            assert split is not None
            train, val = split
            assert max(s["game_date"] for s in train) < min(s["game_date"] for s in val)
        finally:
            db.close()
