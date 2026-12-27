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
        assert [pick["market"] for pick in a["two_picks"]] == ["total", "ml"]
        assert all(pick["informational"] for pick in a["two_picks"])

    def test_secondary_value_cannot_replace_total_pick(self):
        a = analyze_nhl(
            HOME_STRONG, AWAY_WEAK,
            lines={"spread_home": -1.5},
            odds={"ml:home": 2.0, "ml:away": 1.7},
            home_abbr="BOS", away_abbr="FLA",
        )
        assert [pick["market"] for pick in a["two_picks"]] == ["total", "ml"]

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
            away_goalie={"name": "Elite", "save_pct": 0.925, "confirmed": True})
        assert shielded["exp_home_goals"] < base["exp_home_goals"]
        assert shielded["goalie_delta_away"] < 0
        weak = expected_goals(
            HOME_STRONG, AWAY_WEAK,
            away_goalie={"name": "Weak", "save_pct": 0.885, "confirmed": True})
        assert weak["exp_home_goals"] > base["exp_home_goals"]
        assert weak["goalie_delta_away"] > 0
        # Sin confirmar: el delta se encoge 50% (incertidumbre de titular).
        unconfirmed = expected_goals(
            HOME_STRONG, AWAY_WEAK,
            away_goalie={"name": "Maybe", "save_pct": 0.925})
        assert unconfirmed["goalie_delta_away"] == pytest.approx(shielded["goalie_delta_away"] * 0.5)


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
        assert game["game_date_local"] == "2026-12-15"  # 2026-12-16T00:00Z en Caracas
        assert state["today_local"]
        assert game["metrics_source"] in ("proxy", "external", "base")
        assert game["goalies"]["home"]["goalie_delta"] is not None
        assert game["odds_stale"] is False  # síntesis en vivo: cuota fresca
        assert state["top_picks"] and state["top_picks"][0]["matchup"] == "FLA @ BOS"
        assert game["injuries"][0]["name"] == game["injuries"][0]["player_name"]
        assert state["audit"]["synthesized"] is True
        assert "venue" in game  # sede/contexto para la tarjeta expandida
        # Parley NHL v1.3.1: juegos distintos o aviso de correlación + combinadas
        parley = state["parley_3"]
        assert {"combined_odds", "combined_prob", "combined_ev_pct", "correlated", "note"} <= set(parley)
        leg_games = [leg["game_id"] for leg in parley["legs"]]
        assert len(set(leg_games)) == len(leg_games) or parley["correlated"] is True
        assert not db_path.exists()  # un GET READ_ONLY no crea ni escribe la BD


class TestNhlStateDbPath:
    def test_db_path_state_computes_odds_age(self, tmp_path, monkeypatch):
        """Regresión: la rama DB (slim horneada) no debe explotar al
        calcular odds_age_min desde captured_at."""
        import nhl_db

        db_path = tmp_path / "nhl_dbpath.db"
        conn = nhl_db.connect(path=db_path, readonly=False)
        try:
            nhl_db.upsert_games(conn, [{
                "game_id": "401892931", "game_date": "2026-12-15",
                "game_date_local": "2026-12-15",
                "start_time": "2026-12-15T20:00:00", "start_time_utc": "2026-12-16T00:00:00Z",
                "home_abbr": "BOS", "away_abbr": "FLA", "status": "Scheduled", "source": "espn-nhl",
            }])
            nhl_db.save_market_line(conn, "401892931", "ml", "home", None, 2.3)
            nhl_db.save_team_stats(conn, [
                {"team_abbr": "BOS", "as_of_date": "2026-12-14", "gp": 30,
                 "goals_for_pg": 3.4, "goals_against_pg": 3.0, "save_pct": 0.905},
                {"team_abbr": "FLA", "as_of_date": "2026-12-14", "gp": 30,
                 "goals_for_pg": 3.1, "goals_against_pg": 2.9, "save_pct": 0.91},
            ])
        finally:
            conn.close()
        monkeypatch.setenv("MAVERICKS_NHL_DB", str(db_path))
        monkeypatch.setattr(web_app, "READ_ONLY", True)
        monkeypatch.setattr(web_app, "_NHL_STATE_CACHE", {})
        state = web_app.get_nhl_state({"date": [DATE]}, connector=_FakeNhlConnector())
        assert state["synthesized"] is False
        assert len(state["games"]) == 1
        assert state["games"][0]["odds_age_min"] is not None
        assert state["games"][0]["game_date_local"] == "2026-12-15"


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
        # v1.3: Top picks, ajuste de portero, Total 60/full y correlación.
        for needle in ("Top picks NHL", "Ajuste portero", "Total 60:", "Correlación", "nhl-top-picks"):
            assert needle in js or needle in (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8"), needle


class TestTimezoneCaracas:
    def test_utc_midnight_is_previous_evening_caracas(self, monkeypatch):
        import tzutil

        monkeypatch.setenv("MAVERICKS_TZ", "America/Caracas")
        assert tzutil.format_start_label("2026-12-16T00:00:00Z") == "8:00 p.m. (UTC-4)"
        assert tzutil.local_date_of("2026-12-16T00:00:00Z").isoformat() == "2026-12-15"

    def test_default_fallback_is_caracas_not_utc(self, monkeypatch):
        import tzutil

        monkeypatch.delenv("MAVERICKS_TZ", raising=False)
        assert tzutil.format_start_label("2026-12-16T00:00:00Z") == "8:00 p.m. (UTC-4)"

    def test_invalid_tz_falls_back_to_utc_minus_4(self, monkeypatch):
        import tzutil

        monkeypatch.setenv("MAVERICKS_TZ", "MARTE/Olympus")
        assert tzutil.format_start_label("2026-12-16T00:00:00Z") == "8:00 p.m. (UTC-4)"


class TestNhlEngineV13:
    def test_regulation_and_2way_probabilities_sum_to_one(self):
        a = analyze_nhl(HOME_STRONG, AWAY_WEAK, home_abbr="BOS", away_abbr="FLA")
        p = a["probabilities"]
        assert p["p_home_reg"] + p["p_draw_reg"] + p["p_away_reg"] == pytest.approx(1.0, abs=1e-6)
        assert p["p_home_2way"] + p["p_away_2way"] == pytest.approx(1.0, abs=1e-6)
        assert p["over_60"] + p["under_60"] + p["push_60"] == pytest.approx(1.0, abs=1e-6)
        assert p["over_full"] + p["under_full"] + p["push_full"] == pytest.approx(1.0, abs=1e-6)
        assert p["total_60"] <= p["total_full"]  # full suma gol OT, nunca SO
        assert a["settlement"]["total_full_includes_ot_goal_not_so"] is True
        assert a["settlement"]["ml_3way_regulation_only"] is True

    def test_shrinkage_toward_league_on_extreme_stats(self):
        extreme = {"gp": 6, "goals_for_pg": 6.0, "goals_against_pg": 1.0, "save_pct": 0.93}
        neutral = {"gp": 30, "goals_for_pg": 3.0, "goals_against_pg": 3.0, "save_pct": 0.905}
        a = analyze_nhl(extreme, neutral, home_abbr="BOS", away_abbr="FLA")
        lam = a["projection"]["exp_home_goals"]
        assert 3.0 < lam < 6.0  # encogido desde el crudo (GF 6.0) hacia la liga

    def test_no_vig_balanced_market(self):
        a = analyze_nhl(
            {"gp": 30, "goals_for_pg": 3.0, "goals_against_pg": 3.0, "save_pct": 0.905},
            {"gp": 30, "goals_for_pg": 3.0, "goals_against_pg": 3.0, "save_pct": 0.905},
            odds={"ml:home": 1.91, "ml:away": 1.91},
            home_abbr="BOS", away_abbr="FLA")
        ml_home = next(m for m in a["markets"] if m["key"] == "ml:home")
        assert ml_home["no_vig_prob"] == pytest.approx(0.5, abs=1e-6)
        assert ml_home["ev_basis"] == "offered"
        assert ml_home["implied_prob"] == pytest.approx(1 / 1.91)

    def test_stale_odds_flag(self):
        fresh = analyze_nhl(HOME_STRONG, AWAY_WEAK, odds={"ml:home": 2.0}, odds_age_min=10)
        stale = analyze_nhl(HOME_STRONG, AWAY_WEAK, odds={"ml:home": 2.0}, odds_age_min=200)
        assert fresh["markets"][0]["odds_stale"] is False
        assert stale["markets"][0]["odds_stale"] is True
        assert stale["odds_stale"] is True

    def test_goalie_delta_applied_to_lambda(self):
        e = expected_goals(HOME_STRONG, AWAY_WEAK,
                           away_goalie={"name": "Elite", "save_pct": 0.925, "confirmed": True})
        assert e["exp_home_goals"] == pytest.approx(
            e["lambda_before_goalie_home"] + e["goalie_delta_away"], abs=1e-9)

    def test_pdo_extreme_shrinks_attack(self):
        from nhl_engine import team_metrics_profile

        hot = team_metrics_profile({"gp": 30, "goals_for_pg": 3.6, "goals_against_pg": 2.8,
                                    "save_pct": 0.90, "sog_pg": 24.0, "shooting_pct": 0.18})
        assert hot["pdo"] > 105


class TestNhlSnapshotsBacktest:
    def test_settle_and_metrics_synthetic(self, tmp_path):
        import nhl_db

        conn = nhl_db.connect(path=tmp_path / "nhl_bt.db", readonly=False)
        try:
            assert nhl_db.backtest_metrics(conn)["message"] == "Sin snapshots liquidados para NHL"
            nhl_db.upsert_games(conn, [{
                "game_id": "g-bt", "game_date": "2026-12-15", "game_date_local": "2026-12-15",
                "start_time": "2026-12-15T20:00:00", "start_time_utc": "2026-12-16T00:00:00Z",
                "home_abbr": "BOS", "away_abbr": "FLA", "status": "Final",
                "home_score": 3, "away_score": 2,
            }])
            analysis = analyze_nhl(HOME_STRONG, AWAY_WEAK, lines={"total": 6.5},
                                   odds={"ml:home": 2.0, "total:over": 1.91})
            game = nhl_db.get_games(conn, "2026-12-15")[0]
            assert nhl_db.save_snapshots(conn, game, analysis, frozen=True) == len(analysis["markets"])
            assert nhl_db.settle_finished(conn) >= 1
            m = nhl_db.backtest_metrics(conn)
            assert m["n_settled"] >= 1
            assert m["brier"] is not None and 0.0 <= m["brier"] <= 1.0
            assert m["log_loss"] is not None and m["log_loss"] > 0
            assert m["roi_per_unit"] is not None
            assert m["by_state"]["frozen"]["n"] >= 1
            assert m["calibration"]
            slim_path = tmp_path / "nhl_slim_test.db"
            nhl_db.export_slim(conn, slim_path)
            assert slim_path.exists()
            ro = nhl_db.connect(path=slim_path, readonly=True)
            try:
                assert nhl_db.get_games(ro, "2026-12-15")
            finally:
                ro.close()
        finally:
            conn.close()


class TestNhlSlimDeployment:
    def test_dockerignore_allows_baked_nhl_slim(self):
        # Sin esta excepción, *.db excluye la slim del contexto de build
        # y Render queda siempre en síntesis en vivo (audit.synthesized).
        text = (BASE_DIR / ".dockerignore").read_text(encoding="utf-8")
        assert "!nhl_slim.db" in text
        assert (BASE_DIR / "nhl_slim.db").exists()


class TestNhlPolish131:
    def test_top_header_uses_new_logo_not_monogram(self):
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        assert html.count("mavericks-logo.png") >= 2  # sidebar + header superior
        assert 'class="brand-mark"' not in html

    def test_global_bar_hidden_only_in_nhl_view(self):
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        assert 'classList.toggle("view-nhl"' in js
        assert "body.view-nhl .date-filter-bar" in css
        assert "display: none" in css

    def test_expanded_header_uses_same_start_label(self):
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        detail = js[js.index("function nhlDetailHtml"):js.index("function nhlRowHtml")]
        assert "g.start_time_label" in detail
        assert "game_date_local" in detail
        assert "footballDateTimeLabel(g.start_time)" not in js

    def test_parley_and_audit_ui_strings(self):
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        assert "Cuota combinada:" in js
        assert "EV combinado aprox.:" in js
        assert "En recopilación (n=0" in js
        assert "nhl-performance-badge" in js


class TestNhlLiveParserV14:
    def test_live_event_fields_and_shots(self):
        import copy

        ev = copy.deepcopy(_espn_event())
        ev["status"] = {"type": {"state": "in", "name": "STATUS_IN_PROGRESS",
                                 "shortDetail": "2nd - 12:34"}, "period": 2, "displayClock": "12:34"}
        comps = ev["competitions"][0]["competitors"]
        comps[0]["score"] = "1"  # FLA away
        comps[1]["score"] = "2"  # BOS home
        comps[0]["statistics"] = [{"name": "saves", "displayValue": "25"}]
        comps[1]["statistics"] = [{"name": "saves", "displayValue": "28"}]
        comps[0]["linescores"] = [{"value": 0}, {"value": 1}, {"value": 0}]
        comps[1]["linescores"] = [{"value": 1}, {"value": 1}, {"value": 0}]
        comps[1]["probables"] = [{
            "name": "probableStartingGoalie",
            "athlete": {"displayName": "Jeremy Swayman", "position": "G"},
            "status": {"type": "confirmed", "name": "Confirmed"},
        }]
        game, _lines = _parse_nhl_event(ev, DATE)
        assert game["status"] == "In Progress"
        assert game["status_state"] == "in"
        assert game["period"] == 2 and game["clock"] == "12:34"
        assert game["home_score"] == 2 and game["away_score"] == 1
        assert game["shots_home"] == 27 and game["shots_away"] == 29
        assert game["linescores_home"] == [1, 1, 0]
        assert game["goalies"]["home"]["name"] == "Jeremy Swayman"
        assert game["goalies"]["home"]["confirmed"] is True

    def test_schedule_shape_score_dict_and_inferred_final(self):
        import copy

        ev = copy.deepcopy(_espn_event())
        ev.pop("status", None)
        ev["date"] = "2026-10-15T23:00:00Z"  # pasado -> Final inferido
        comps = ev["competitions"][0]["competitors"]
        comps[0]["score"] = {"value": 0.0, "displayValue": "0"}  # FLA away
        comps[1]["score"] = {"value": 3.0, "displayValue": "3"}  # BOS home
        game, _lines = _parse_nhl_event(ev, DATE)
        assert game["status"] == "Final"
        assert game["status_state"] == "post"
        assert game["home_score"] == 3 and game["away_score"] == 0

    def test_parse_event_none_safe(self):
        game, lines = _parse_nhl_event(None, DATE)  # type: ignore[arg-type]
        assert game["game_id"] == ""
        assert lines == []


class TestNhlStandingsV14:
    def test_build_rows_playoff_cutoff(self):
        from data_connectors import _build_nhl_standings_rows

        east = ["BOS", "BUF", "DET", "FLA", "MTL", "OTT", "TB", "TOR", "CAR", "CBJ"]
        stats = [
            {"team_abbr": a, "gp": 30, "wins": 20 - i, "losses": 8, "otl": 2,
             "goals_for_total": 90, "goals_against_total": 80}
            for i, a in enumerate(east)
        ]
        rows = _build_nhl_standings_rows(stats)
        by_team = {r["team_abbr"]: r for r in rows}
        assert by_team["BOS"]["pts"] == 42
        assert by_team["BOS"]["playoff"] is True
        assert by_team["CBJ"]["conf_rank"] == 10
        assert by_team["CBJ"]["playoff"] is False
        assert by_team["BOS"]["conference"] == "Eastern"

    def test_fetch_standings_fallback_when_site_web_empty(self):
        conn = NHLConnector()
        conn._get = lambda url, ttl_sec=300: {}  # noqa: SLF001 - seam de test
        conn.fetch_teams = lambda: {"BOS": "1", "FLA": "26"}  # noqa: SLF001
        conn.fetch_team_stats = lambda espn_id, abbr: {  # noqa: SLF001
            "team_abbr": abbr, "gp": 30, "wins": 18, "losses": 10, "otl": 2,
            "goals_for_pg": 3.2, "goals_against_pg": 2.9,
            "goals_for_total": 96, "goals_against_total": 87,
        }
        out = conn.fetch_standings()
        assert out["source"] == "espn-stats-fallback"
        assert {r["team_abbr"] for r in out["rows"]} == {"BOS", "FLA"}
        assert out["rows"][0]["pts"] == 38


class TestNhlH2hV14:
    def _fake_connector(self):
        conn = NHLConnector()
        conn.fetch_teams = lambda: {"BOS": "1", "FLA": "26"}  # noqa: SLF001
        games_bos = [
            {"game_id": "g1", "game_date_local": "2026-11-01", "start_time_utc": "2026-11-02T00:00:00Z",
             "home_abbr": "BOS", "away_abbr": "FLA", "home_score": 3, "away_score": 2, "status": "Final"},
            {"game_id": "g2", "game_date_local": "2026-10-01", "start_time_utc": "2026-10-02T00:00:00Z",
             "home_abbr": "FLA", "away_abbr": "BOS", "home_score": 4, "away_score": 1, "status": "Final"},
            {"game_id": "g3", "game_date_local": "2026-12-15", "start_time_utc": "2026-12-16T00:00:00Z",
             "home_abbr": "BOS", "away_abbr": "FLA", "home_score": None, "away_score": None, "status": "Scheduled"},
        ]
        conn.fetch_team_schedule = lambda espn_id, season=None: list(games_bos)  # noqa: SLF001
        return conn

    def test_h2h_summary(self):
        out = self._fake_connector().fetch_h2h("BOS", "FLA")
        assert out["summary"]["played"] == 2
        assert out["summary"]["home_wins"] == 1 and out["summary"]["away_wins"] == 1
        assert out["summary"]["avg_total"] == pytest.approx(5.0)
        assert out["summary"]["current_streak"] == "BOS x1"

    def test_h2h_empty(self):
        conn = NHLConnector()
        conn.fetch_teams = lambda: {"BOS": "1", "FLA": "26"}  # noqa: SLF001
        conn.fetch_team_schedule = lambda espn_id, season=None: []  # noqa: SLF001
        out = conn.fetch_h2h("BOS", "FLA")
        assert out["games"] == [] and out["summary"]["played"] == 0


class TestNhlAdvancedAdapter:
    def test_none_source_uses_proxy(self, monkeypatch):
        import nhl_advanced

        monkeypatch.setenv("MAVERICKS_NHL_ADVANCED_SOURCE", "none")
        assert nhl_advanced.get_advanced_metrics("BOS") is None

    def test_custom_source_external_and_failure_fallback(self, monkeypatch):
        import nhl_advanced

        monkeypatch.setenv("MAVERICKS_NHL_ADVANCED_SOURCE", "custom")
        monkeypatch.setenv("MAVERICKS_NHL_ADVANCED_URL", "https://example.invalid/adv.json")
        nhl_advanced._CACHE.clear()  # noqa: SLF001
        payload = {"BOS": {"xgf_pg": 3.4, "xga_pg": 2.8, "corsi_pct": 0.53,
                           "goalies": {"Jeremy Swayman": {"gsax": 0.5}}}}
        adv = nhl_advanced.get_advanced_metrics("BOS", fetcher=lambda url: payload)
        assert adv["xgf_pg"] == 3.4
        assert nhl_advanced.goalie_gsax_from_advanced(adv, "Jeremy Swayman") == 0.5
        nhl_advanced._CACHE.clear()  # noqa: SLF001

        def boom(url):
            raise RuntimeError("fuente caída")

        assert nhl_advanced.get_advanced_metrics("BOS", fetcher=boom) is None

    def test_engine_external_source_overrides_proxy(self):
        a = analyze_nhl(HOME_STRONG, AWAY_WEAK,
                        advanced_home={"xgf_pg": 4.5, "xga_pg": 2.2},
                        home_abbr="BOS", away_abbr="FLA")
        assert a["metrics_source"] == "external"
        assert a["metrics_home"]["xgf_proxy"] == 4.5
        assert a["metrics_home"]["source"] == "external"


class TestNhlV14Ui:
    def test_live_and_sport_selector_strings(self):
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        for needle in ("nhlShouldAutoRefresh", "wireSportSelector", "loadLiveNhl",
                       "loadNhlStandings", "loadNhlMatchups", "loadNhlLearning",
                       "data-sport-scope", "document.visibilityState"):
            assert needle in js, needle
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        assert 'id="live-view"' in html
        assert html.count("data-sport-scope=") >= 6


class TestNhlFrozenRecovery:
    def _seed_final_game(self, path, gid="rec-1"):
        import nhl_db

        conn = nhl_db.connect(path=path, readonly=False)
        nhl_db.upsert_games(conn, [{
            "game_id": gid, "game_date": "2026-12-15", "game_date_local": "2026-12-15",
            "start_time": "2026-12-15T20:00:00", "start_time_utc": "2026-12-16T00:00:00Z",
            "home_abbr": "BOS", "away_abbr": "FLA", "status": "Final",
            "home_score": 3, "away_score": 2, "source": "espn-nhl",
        }])
        nhl_db.save_team_stats(conn, [
            {"team_abbr": "BOS", "as_of_date": "2026-12-14", "gp": 30,
             "goals_for_pg": 3.4, "goals_against_pg": 2.9, "save_pct": 0.91},
            {"team_abbr": "FLA", "as_of_date": "2026-12-14", "gp": 30,
             "goals_for_pg": 3.1, "goals_against_pg": 3.0, "save_pct": 0.905},
        ])
        return conn

    def test_snapshot_recovery_restores_over_pick(self, tmp_path, monkeypatch):
        import nhl_db

        path = tmp_path / "nhl_rec.db"
        conn = self._seed_final_game(path)
        try:
            analysis = {"markets": [
                {"key": "total:over", "market": "total", "selection": "over", "label": "Over 6.5",
                 "prob": 0.60, "odds": 1.91, "ev_pct": 14.6, "line": 6.5},
                {"key": "total:under", "market": "total", "selection": "under", "label": "Under 6.5",
                 "prob": 0.40, "odds": 1.91, "ev_pct": -10.0, "line": 6.5},
                {"key": "ml:home", "market": "ml", "selection": "home", "label": "BOS Moneyline",
                 "prob": 0.58, "odds": 1.80, "ev_pct": 4.4, "line": None},
                {"key": "ml:away", "market": "ml", "selection": "away", "label": "FLA Moneyline",
                 "prob": 0.42, "odds": 2.10, "ev_pct": -11.8, "line": None},
            ], "odds_timestamp": "2026-12-15T22:00:00+00:00"}
            nhl_db.save_snapshots(conn, {"game_id": "rec-1", "game_date": "2026-12-15"}, analysis, frozen=False)
            stats = nhl_db.recover_frozen_from_snapshots(conn)
            assert stats["recovered_snapshot"] == 1
            pred = nhl_db.get_prediction(conn, "rec-1")
            assert pred["is_frozen"] == 1 and pred["frozen_source"] == "recovered_snapshot"
        finally:
            conn.close()
        monkeypatch.setenv("MAVERICKS_NHL_DB", str(path))
        monkeypatch.setattr(web_app, "READ_ONLY", True)
        monkeypatch.setattr(web_app, "_NHL_STATE_CACHE", {})
        state = web_app.get_nhl_state({"date": ["2026-12-15"]}, connector=_FakeNhlConnector())
        game = state["games"][0]
        assert game["frozen_missing"] is False
        by_market = {p["market"]: p for p in game["two_picks"]}
        assert by_market["total"]["selection"] == "over" and by_market["total"]["line"] == 6.5
        assert by_market["total"]["result_label"] == "Perdido"  # final 3-2: Over 6.5 no entra
        assert by_market["total"]["settlement_status"] == "lost"
        assert all(p.get("frozen") for p in game["two_picks"])

    def test_git_previous_slim_recovery(self, tmp_path):
        import nhl_db

        prev_path = tmp_path / "prev.db"
        prev = nhl_db.connect(path=prev_path, readonly=False)
        nhl_db.upsert_games(prev, [{
            "game_id": "rec-1", "game_date": "2026-12-15", "start_time_utc": "2026-12-16T00:00:00Z",
            "home_abbr": "BOS", "away_abbr": "FLA", "status": "Final", "home_score": 3, "away_score": 2,
        }])
        nhl_db.save_prediction(prev, {
            "game_id": "rec-1",
            "features": {"two_picks": [
                {"market": "total", "selection": "over", "label": "Over 6.5", "line": 6.5,
                 "prob": 0.60, "odds": 1.91, "ev_pct": 14.6},
            ]},
        })
        prev.close()

        cur_path = tmp_path / "cur.db"
        conn = self._seed_final_game(cur_path)
        try:
            nhl_db.save_prediction(conn, {
                "game_id": "rec-1",
                "features": {"two_picks": [
                    {"market": "ml", "selection": "away", "label": "FLA", "prob": 0.42, "odds": 2.10, "ev_pct": -11.8},
                ]},
            })
            stats = nhl_db.recover_frozen_from_previous_slim(conn, prev_path)
            assert stats["recovered_git"] == 1
            pred = nhl_db.get_prediction(conn, "rec-1")
            assert pred["is_frozen"] == 1 and pred["frozen_source"] == "recovered_git"
            import json as _json

            picks = (_json.loads(pred["features_json"] or "{}") or {}).get("two_picks") or []
            assert picks[0]["market"] == "total" and picks[0]["selection"] == "over"
        finally:
            conn.close()

    def test_no_source_marks_frozen_missing(self, tmp_path, monkeypatch):
        import nhl_db  # noqa: F401

        path = tmp_path / "nhl_missing_src.db"
        conn = self._seed_final_game(path)
        conn.close()
        monkeypatch.setenv("MAVERICKS_NHL_DB", str(path))
        monkeypatch.setattr(web_app, "READ_ONLY", True)
        monkeypatch.setattr(web_app, "_NHL_STATE_CACHE", {})
        state = web_app.get_nhl_state({"date": ["2026-12-15"]}, connector=_FakeNhlConnector())
        game = state["games"][0]
        assert game["frozen_missing"] is True
        assert game["frozen_reason"] == "Sin pick congelado pre-partido"
        assert game["two_picks"] == []  # no se recalcula en vivo sin fuente congelada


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


class TestNhlLiveReanalyzePicks:
    """Regresión: partidos NHL en vivo (live_reanalyze) deben traer
    2 picks en payload y renderizar tarjetas en la UI (no lista vacía)."""

    @staticmethod
    def _seed_live_reanalyze_db(tmp_path: Path) -> Path:
        import json
        import sqlite3
        import nhl_db

        db_path = tmp_path / "nhl_live_reanalyze.db"
        conn = sqlite3.connect(db_path)
        try:
            conn.executescript(nhl_db.SCHEMA)
            teams = [
                ("BOS", "FLA"), ("NYR", "NJD"), ("TOR", "MTL"), ("EDM", "CGY"),
                ("COL", "DAL"), ("VGK", "LAK"), ("CAR", "WSH"), ("TBL", "DET"),
            ]
            for idx, (home, away) in enumerate(teams):
                gid = f"40189294{idx}"
                conn.execute(
                    """
                    INSERT INTO nhl_games(
                        game_id, sport, game_date, start_time, start_time_utc,
                        home_abbr, away_abbr, home_name, away_name,
                        status, status_detail, home_score, away_score,
                        period, clock, source
                    ) VALUES (?, 'NHL', '2026-12-17', '2026-12-17T20:00:00-04:00',
                              '2026-12-18T00:00:00+00:00', ?, ?, ?, ?,
                              'In Progress', '2nd 10:00', 2, 1, 2, '10:00', 'espn')
                    """,
                    (gid, home, away, home, away),
                )
                two_picks = [
                    {
                        "market": "total",
                        "selection": "over",
                        "label": "Over 6.5",
                        "prob": 0.56,
                        "odds": 1.91,
                        "line": 6.5,
                        "ev_pct": 6.9,
                        "market_line": True,
                        "no_vig_prob": 0.50,
                        "ev_basis": "offered",
                        "odds_stale": False,
                        "informational": True,
                        "pick_status": None,
                        "odds_pending": False,
                        "ev_pending": False,
                        "frozen": False,
                        "frozen_source": "live_reanalyze",
                        "frozen_at": None,
                    },
                    {
                        "market": "ml",
                        "selection": "home",
                        "label": f"{home} Moneyline",
                        "prob": 0.54,
                        "odds": 2.05,
                        "line": None,
                        "ev_pct": 10.7,
                        "market_line": True,
                        "no_vig_prob": 0.51,
                        "ev_basis": "offered",
                        "odds_stale": False,
                        "informational": True,
                        "pick_status": None,
                        "odds_pending": False,
                        "ev_pending": False,
                        "frozen": False,
                        "frozen_source": "live_reanalyze",
                        "frozen_at": None,
                    },
                ]
                conn.execute(
                    """
                    INSERT INTO nhl_predictions(
                        game_id, sport, created_at, updated_at,
                        exp_home_goals, exp_away_goals, exp_total, exp_diff,
                        prob_home_ml, prob_away_ml, prob_home_puck, prob_away_puck,
                        prob_over, prob_under, spread_line, total_line,
                        odds_json, features_json, lambda_home, lambda_away,
                        p_home_reg, p_draw_reg, p_away_reg, p_home_2way, p_away_2way,
                        total_60, total_full, metrics_source, model_version,
                        is_frozen, frozen_source, frozen_at
                    ) VALUES (?, 'NHL', '2026-12-17T21:00:00+00:00', '2026-12-17T21:00:00+00:00',
                              3.2, 2.8, 6.0, 0.4,
                              0.54, 0.46, 0.30, 0.70,
                              0.56, 0.44, -1.5, 6.5,
                              '{}', ?, 3.2, 2.8,
                              0.44, 0.18, 0.38, 0.54, 0.46,
                              5.9, 6.0, 'proxy', 'nhl-poisson-v1.3',
                              1, 'live_reanalyze', NULL)
                    """,
                    (gid, json.dumps({"two_picks": two_picks})),
                )
            conn.commit()
        finally:
            conn.close()
        return db_path

    def test_live_reanalyze_games_have_picks_in_payload(self, tmp_path, monkeypatch):
        import nhl_db

        db_path = self._seed_live_reanalyze_db(tmp_path)
        monkeypatch.setattr(nhl_db, "resolve_db_path", lambda: db_path)
        web_app._NHL_STATE_CACHE.clear()

        state = web_app.get_nhl_state({"date": ["2026-12-17"], "fresh": ["1"]})
        games = state.get("games", [])
        assert len(games) == 8, f"esperaba 8 juegos, obtuvo {len(games)}"
        for g in games:
            gid = g["game_id"]
            tp = g.get("two_picks", [])
            picks = g.get("picks", [])
            assert len(tp) == 2, f"{gid}: two_picks={len(tp)} (esperado 2)"
            assert len(picks) == 2, f"{gid}: picks={len(picks)} (esperado 2)"
            assert g.get("frozen_missing") is False, f"{gid}: frozen_missing={g.get('frozen_missing')}"
            for p in tp:
                assert p.get("frozen") is False, f"{gid}: pick.frozen={p.get('frozen')} (esperado False)"
                assert p.get("frozen_source") == "live_reanalyze", f"{gid}: pick.frozen_source={p.get('frozen_source')} (esperado live_reanalyze)"
                assert p.get("informational") is True, f"{gid}: pick.informational={p.get('informational')} (esperado True)"

    def test_live_reanalyze_picks_render_in_js(self, tmp_path, monkeypatch):
        """Verifica que nhlDetailHtml real renderiza 2 pick-cards para
        un juego live_reanalyze (sin congelar). Se salta si no hay node."""
        import shutil, subprocess, json, tempfile, os
        import nhl_db

        if not shutil.which("node"):
            pytest.skip("node no disponible, test JS omitido")
        script = BASE_DIR / "test_nhl_render_node.js"
        if not script.exists():
            pytest.skip("test_nhl_render_node.js no encontrado")

        db_path = self._seed_live_reanalyze_db(tmp_path)
        monkeypatch.setattr(nhl_db, "resolve_db_path", lambda: db_path)
        web_app._NHL_STATE_CACHE.clear()

        state = web_app.get_nhl_state({"date": ["2026-12-17"], "fresh": ["1"]})
        game = state["games"][0]
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump(game, f)
            tmp_json = f.name
        try:
            result = subprocess.run(
                ["node", str(script), tmp_json],
                capture_output=True, text=True, timeout=30, cwd=BASE_DIR
            )
        finally:
            try:
                os.unlink(tmp_json)
            except OSError:
                pass
        assert result.returncode == 0, f"Node render falló: {result.stderr}"
        assert "Pick cards (football-pick-card) found: 2" in result.stdout
