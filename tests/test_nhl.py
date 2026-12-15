"""Tests NHL: conector ESPN (válido/None/401), motor Poisson/EV y
/api/state?sport=NHL con fallback READ_ONLY sin BD horneada."""
import sys
from pathlib import Path
from urllib.error import HTTPError

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import data_connectors as dc  # noqa: E402
import web_app  # noqa: E402
from data_connectors import (  # noqa: E402
    NHLConnector,
    _nhl_paced_json,
    _parse_nhl_event,
    _parse_nhl_goalies,
    _parse_nhl_injuries,
    _parse_nhl_team_stats,
)
from nhl_engine import analyze_nhl, expected_goals, poisson_pmf  # noqa: E402

DATE = "2026-12-15"


def _espn_event():
    return {
        "id": "401892931",
        "date": "2026-12-16T00:00:00Z",
        "season": {"year": 2026},
        "status": {"type": {"state": "pre", "name": "STATUS_SCHEDULED"}, "period": 0},
        "competitions": [{
            "competitors": [
                {"homeAway": "away", "team": {"id": "26", "abbreviation": "FLA",
                                              "displayName": "Florida Panthers"}, "score": "0"},
                {"homeAway": "home", "team": {"id": "1", "abbreviation": "BOS",
                                              "displayName": "Boston Bruins"}, "score": "0"},
            ],
            "odds": [{
                "spread": 1.5, "overUnder": 6.5,
                "homeTeamOdds": {"moneyLine": 130, "spreadOdds": -110},
                "awayTeamOdds": {"moneyLine": -150, "spreadOdds": -110},
                "pointSpread": {
                    "home": {"close": {"line": 1.5, "odds": -110}},
                    "away": {"close": {"line": -1.5, "odds": -110}},
                },
                "total": {
                    "over": {"close": {"line": 6.5, "odds": -115}},
                    "under": {"close": {"line": 6.5, "odds": -105}},
                },
            }],
        }],
    }


class TestNhlConnectorParsing:
    def test_parse_event_valid_with_puck_line_and_total(self):
        game, lines = _parse_nhl_event(_espn_event(), DATE)
        assert game["sport"] == "NHL"
        assert game["game_id"] == "401892931"
        assert game["home_abbr"] == "BOS" and game["away_abbr"] == "FLA"
        assert game["status"] == "Scheduled"
        by_key = {f"{ln['market']}:{ln['selection']}": ln for ln in lines}
        assert by_key["spread:home"]["line"] == 1.5
        assert by_key["spread:away"]["line"] == -1.5
        assert by_key["total:over"]["line"] == 6.5
        assert by_key["ml:home"]["odds"] == pytest.approx(2.3)
        assert by_key["ml:away"]["odds"] == pytest.approx(1.6667, abs=1e-3)

    def test_parse_team_stats_valid(self):
        payload = {"results": {"stats": {"categories": [
            {"name": "general", "stats": [
                {"name": "games", "value": 30}, {"name": "wins", "value": 20},
                {"name": "losses", "value": 10}]},
            {"name": "offensive", "stats": [{"name": "goals", "value": 96}]},
            {"name": "defensive", "stats": [
                {"name": "avgGoalsAgainst", "value": 2.7},
                {"name": "savePct", "value": 0.91}]},
        ]}}}
        row = _parse_nhl_team_stats(payload, "BOS")
        assert row["gp"] == 30
        assert row["goals_for_pg"] == pytest.approx(3.2)
        assert row["goals_against_pg"] == pytest.approx(2.7)
        assert row["save_pct"] == pytest.approx(0.91)

    def test_parse_goalies_from_boxscore(self):
        payload = {"boxscore": {"players": [
            {"team": {"abbreviation": "BOS"}, "statistics": [
                {"name": "goalies", "keys": ["minutesPlayed", "saves", "shotsAgainst", "savePct"],
                 "athletes": [
                     {"athlete": {"displayName": "Jeremy Swayman",
                                  "position": {"abbreviation": "G"}},
                      "starter": True, "stats": ["3600", "540", "590", "0.915"]},
                 ]}]},
        ]}}
        goalies = _parse_nhl_goalies(payload, "BOS", "FLA")
        assert goalies["home"]["name"] == "Jeremy Swayman"
        assert goalies["home"]["confirmed"] is True
        assert goalies["home"]["save_pct"] == pytest.approx(0.915)
        assert goalies["away"] is None

    def test_parse_injuries_enriches_position(self):
        payload = {"injuries": [
            {"team": {"abbreviation": "BOS"}, "injuries": [
                {"athlete": {"displayName": "Goalie One",
                             "position": {"abbreviation": "G"}},
                 "status": "Out", "description": "lower body"}]},
        ]}
        records = _parse_nhl_injuries(payload)
        assert records and records[0]["position"] == "G"
        assert records[0]["is_goalie"] is True

    def test_goals_dict_shape_from_live_summary(self):
        payload = {"goalies": {
            "homeTeam": {"teamId": "1", "athletes": [
                {"displayName": "Jeremy Swayman"}, {"displayName": "Backup One"}]},
            "awayTeam": {"teamId": "26", "athletes": [{"displayName": "Sergei Bobrovsky"}]},
        }}
        goalies = _parse_nhl_goalies(payload, "BOS", "FLA")
        assert goalies["home"]["name"] == "Jeremy Swayman"
        assert goalies["home"]["confirmed"] is False  # probable: hay lista de candidatos
        assert goalies["away"]["name"] == "Sergei Bobrovsky"

    def test_injuries_real_nhl_shape(self):
        payload = {"injuries": [
            {"id": "25", "displayName": "Anaheim Ducks", "injuries": [
                {"status": "Out", "athlete": {
                    "displayName": "Troy Terry",
                    "position": {"abbreviation": "RW"}}}]},
            {"id": "1", "displayName": "Boston Bruins", "injuries": [
                {"status": "Out", "athlete": {
                    "displayName": "Some Goalie",
                    "position": {"abbreviation": "G"}}}]},
        ]}
        records = _parse_nhl_injuries(payload)
        assert records[0]["team_abbr"] == "ANA"
        assert records[1]["team_abbr"] == "BOS"
        assert records[1]["is_goalie"] is True

    def test_none_payloads_are_safe(self):
        assert _parse_nhl_team_stats(None, "BOS") is None
        assert _parse_nhl_goalies(None, "BOS", "FLA") == {"home": None, "away": None}
        assert _parse_nhl_injuries(None) == []
        connector = NHLConnector()
        connector._get = lambda url, ttl_sec=300: None  # noqa: SLF001 - seam de test
        assert connector.fetch_scoreboard(DATE) == []
        assert connector.fetch_team_stats("1", "BOS") is None

    def test_401_fails_controlled_without_retries(self, monkeypatch):
        calls = {"n": 0}

        def fake_urlopen(request, timeout=None):
            calls["n"] += 1
            raise HTTPError(request.full_url, 401, "Unauthorized", {}, None)

        monkeypatch.setattr(dc, "urlopen", fake_urlopen)
        assert _nhl_paced_json("https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/scoreboard") is None
        assert calls["n"] == 1


HOME_STRONG = {"gp": 30, "goals_for_pg": 3.6, "goals_against_pg": 2.5, "save_pct": 0.915}
AWAY_WEAK = {"gp": 30, "goals_for_pg": 2.6, "goals_against_pg": 3.3, "save_pct": 0.89}


class TestNhlEngine:
    def test_poisson_sums_to_one(self):
        assert sum(poisson_pmf(k, 3.1) for k in range(0, 25)) == pytest.approx(1.0, abs=1e-9)

    def test_probabilities_consistent_without_odds(self):
        a = analyze_nhl(HOME_STRONG, AWAY_WEAK, home_abbr="BOS", away_abbr="FLA")
        p = a["probabilities"]
        assert p["ml_home"] + p["ml_away"] == pytest.approx(1.0, abs=1e-6)
        assert p["reg_home_win"] + p["reg_draw"] + p["reg_away_win"] == pytest.approx(1.0, abs=1e-6)
        assert p["ml_home"] > p["reg_home_win"]  # OT/SO reparte el empate
        assert p["ml_home"] > 0.6
        # Cubrir -1.5 es más difícil que ganar el partido.
        assert p["puck_home"] < p["ml_home"]
        assert p["over"] + p["under"] + p["total_push"] == pytest.approx(1.0, abs=1e-6)
        assert all(m["ev_pct"] is None for m in a["markets"])  # sin cuotas, sin EV inventado
        assert 1 <= len(a["two_picks"]) <= 2
        assert all(pk["market"] in ("ml", "puck_line", "total") for pk in a["two_picks"])

    def test_total_probability_rises_with_expected_goals(self):
        low = analyze_nhl(
            {"goals_for_pg": 2.2, "goals_against_pg": 3.4},
            {"goals_for_pg": 2.2, "goals_against_pg": 3.4},
            lines={"total": 6.5}, home_abbr="BOS", away_abbr="FLA")
        assert low["probabilities"]["over"] < 0.45
        high = analyze_nhl(HOME_STRONG, AWAY_WEAK, lines={"total": 6.5},
                           home_abbr="BOS", away_abbr="FLA")
        assert high["probabilities"]["over"] > low["probabilities"]["over"]

    def test_ev_with_odds_and_none_guard(self):
        a = analyze_nhl(
            HOME_STRONG, AWAY_WEAK, lines={"spread_home": -1.5, "total": 6.5},
            odds={"ml:home": 2.0, "total:over": 1.91, "total:under": 1.91},
            home_abbr="BOS", away_abbr="FLA")
        ml_home = next(m for m in a["markets"] if m["key"] == "ml:home")
        assert ml_home["ev_pct"] == pytest.approx((a["probabilities"]["ml_home"] * 1.0 - (1 - a["probabilities"]["ml_home"])) * 100, abs=0.2)
        assert ml_home["market_line"] is True
        puck = next(m for m in a["markets"] if m["market"] == "puck_line")
        assert puck["ev_pct"] is None  # sin cuota puck: None controlado

    def test_elite_goalie_lowers_opponent_expected_goals(self):
        base = expected_goals(HOME_STRONG, AWAY_WEAK)
        shielded = expected_goals(
            HOME_STRONG, AWAY_WEAK,
            away_goalie={"name": "Elite", "save_pct": 0.925})
        assert shielded["exp_home_goals"] < base["exp_home_goals"]
        weak = expected_goals(
            HOME_STRONG, AWAY_WEAK,
            away_goalie={"name": "Weak", "save_pct": 0.885})
        assert weak["exp_home_goals"] > base["exp_home_goals"]


class _FakeNhlConnector:
    def fetch_scoreboard(self, day):
        from data_connectors import _parse_nhl_event

        return [_parse_nhl_event(_espn_event(), day)]

    def fetch_team_stats(self, espn_id, abbr):
        base = dict(HOME_STRONG) if abbr == "BOS" else dict(AWAY_WEAK)
        base.update({"team_abbr": abbr, "as_of_date": "2026-12-14", "gp": 30})
        return base

    def fetch_injuries(self):
        return [{"team_abbr": "BOS", "player_name": "Goalie One", "status": "Out",
                 "position": "G", "is_goalie": True}]

    def fetch_goalies_for_game(self, game):
        return {
            "home": {"name": "Jeremy Swayman", "confirmed": True, "save_pct": 0.915},
            "away": {"name": "Sergei Bobrovsky", "confirmed": False, "save_pct": 0.908},
        }


class TestNhlStateReadOnlyFallback:
    def test_state_synthesizes_without_db_file(self, tmp_path, monkeypatch):
        db_path = tmp_path / "nhl_missing.db"
        monkeypatch.setenv("MAVERICKS_NHL_DB", str(db_path))
        monkeypatch.setattr(web_app, "READ_ONLY", True)
        state = web_app.get_nhl_state({"date": [DATE]}, connector=_FakeNhlConnector())
        assert state["sport"] == "NHL"
        assert state["read_only"] is True
        assert state["synthesized"] is True
        assert len(state["games"]) == 1
        game = state["games"][0]
        assert game["home_abbr"] == "BOS" and game["away_abbr"] == "FLA"
        assert 1 <= len(game["two_picks"]) <= 2
        assert game["goalies"]["home"]["name"] == "Jeremy Swayman"
        assert game["goalies"]["home"]["confidence"] == "Confirmado"
        assert game["goalies"]["away"]["confidence"] == "Probable"
        assert game["goalies"]["home"]["updated_at"]  # timestamp de actualización del portero
        assert game["injuries"][0]["is_goalie"] is True
        assert ("a.m." in game["start_time_label"] or "p.m." in game["start_time_label"])
        assert game["settlement"]["total_includes_ot"] is True
        assert game["settlement"]["ml_3way_regulation_only"] is True
        assert game["probabilities"]["reg_draw"] is not None  # ML 3 vías (60 min)
        # Payload estilo tarjeta Fútbol: lambda, alias 2 vías/regulación, logos
        assert game["expected_goals"]["lambda_home"] == pytest.approx(game["projection"]["exp_home_goals"])
        assert game["expected_goals"]["lambda_away"] == pytest.approx(game["projection"]["exp_away_goals"])
        assert game["prob_home"] == pytest.approx(game["probabilities"]["ml_home"])
        assert game["prob_draw_reg"] == pytest.approx(game["probabilities"]["reg_draw"])
        assert "espncdn.com/i/teamlogos/nhl/500/bos.png" in game["home_logo_url"]
        # Picks enriquecidos para la caja de pick (sintetizado: no congelado)
        pick0 = game["picks"][0]
        assert pick0["market_label"] in ("RESULTADO", "TOTAL", "PUCK LINE", "TEAM TOTAL")
        assert pick0["selection_label"]
        assert pick0["prob_pct"] is not None
        assert pick0["frozen"] is False
        assert pick0["status"] == "En análisis"
        assert game["goalies"]["home"]["status"] == game["goalies"]["home"]["confidence"]
        assert game["injuries"][0]["name"] == game["injuries"][0]["player_name"]
        assert state["audit"]["synthesized"] is True
        assert not db_path.exists()  # un GET READ_ONLY no crea ni escribe la BD


class _CountingNhlConnector(_FakeNhlConnector):
    def __init__(self):
        self.scoreboard_calls = 0

    def fetch_scoreboard(self, day):
        self.scoreboard_calls += 1
        return super().fetch_scoreboard(day)


class TestNhlStateCache:
    def test_second_call_uses_ttl_cache_and_fresh_bypasses(self, tmp_path, monkeypatch):
        db_path = tmp_path / "nhl_cache_missing.db"
        monkeypatch.setenv("MAVERICKS_NHL_DB", str(db_path))
        monkeypatch.setattr(web_app, "READ_ONLY", True)
        monkeypatch.setattr(web_app, "_NHL_STATE_CACHE", {})
        fake = _CountingNhlConnector()
        monkeypatch.setattr(web_app, "_nhl_connector", lambda: fake)
        first = web_app.get_nhl_state({"date": [DATE]})
        second = web_app.get_nhl_state({"date": [DATE]})
        assert first["games"] and second["games"]
        assert fake.scoreboard_calls == 1  # la 2ª llamada salió de la caché TTL
        web_app.get_nhl_state({"date": [DATE], "fresh": ["1"]})
        assert fake.scoreboard_calls == 2  # fresh=1 salta la caché


class TestNhlSyncAuth:
    def test_disabled_without_token_configured(self, monkeypatch):
        monkeypatch.delenv("MAVERICKS_SYNC_TOKEN", raising=False)
        ok, reason = web_app._nhl_sync_authorized({}, {})
        assert not ok
        assert "MAVERICKS_SYNC_TOKEN" in reason

    def test_header_and_query_token(self, monkeypatch):
        monkeypatch.setenv("MAVERICKS_SYNC_TOKEN", "s3cret")
        assert web_app._nhl_sync_authorized({}, {"X-Sync-Token": "s3cret"})[0]
        assert web_app._nhl_sync_authorized({"token": ["s3cret"]}, {})[0]
        assert not web_app._nhl_sync_authorized({}, {"X-Sync-Token": "bad"})[0]
        assert not web_app._nhl_sync_authorized({}, {})[0]


class TestNhlFootballStyleUi:
    def test_app_js_nhl_uses_football_card_structure(self):
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        for needle in (
            "Goles esperados λ",
            "football-probbar",
            "fb-home",
            "Ver picks",
            "data-nhl-toggle",
            "Auditoría NHL",
            "Portero:",
            "nhl-settlement-note",
            "football-pick-card",
            "RESULTADO",
        ):
            assert needle in js, needle
        # La barra es de regulación (3 vías): local / empate / visita.
        assert "reg_home_win" in js and "reg_draw" in js and "reg_away_win" in js


class TestNhlSidebar:
    def test_nhl_item_after_football(self):
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        football_idx = html.index('data-side-view="football"')
        nhl_idx = html.index('data-side-view="nhl"')
        assert nhl_idx > football_idx
        snippet = html[max(0, nhl_idx - 80):nhl_idx + 200]
        assert 'class="nav-item"' in snippet
        assert ">NHL<" in snippet
        assert 'id="nhl-view"' in html
        assert 'data-nhl-filter="edge"' in html
        assert 'data-nhl-filter="tt"' in html
