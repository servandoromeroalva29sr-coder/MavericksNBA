"""Regresión snapshot oficial 2026-12-17 (nba_slim con stored_prediction).

Cubre:
- juegos in/post usan stored_prediction (selección, línea, cuota y EV exactos);
- formato de cuota sin doble conversión (+149 nunca se vuelve +14800);
- cabecera SPREAD coherente con ML (visitante con signo invertido).
"""
import sys
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import web_app  # noqa: E402
from analytics_service import analyze_game  # noqa: E402
from database import Database  # noqa: E402
from web_app import _game_card, get_games_for_date  # noqa: E402

GAME_DATE = "2026-12-17"


def _team_stats(abbr, wins, losses):
    return {
        "team_abbr": abbr, "as_of_date": "2026-12-16", "season": "2026-27",
        "gp": wins + losses, "wins": wins, "losses": losses,
        "pts_pg": 114.0, "pace": 100.0, "ortg": 114.0, "drtg": 112.0,
        "efg_pct": 53.0, "tov_pct": 13.5, "source": "espn-public",
        "l5_wins": 3, "l5_losses": 2,
    }


def _seed(db: Database):
    db.execute(
        "CREATE TABLE IF NOT EXISTS market_lines_history "
        "(game_id TEXT, market TEXT, selection TEXT, line REAL, odds REAL, snapshot_ts TEXT)"
    )
    teams = [
        (1, "IND", "Indiana Pacers", "Indiana"),
        (2, "POR", "Portland Trail Blazers", "Portland"),
        (3, "PHI", "Philadelphia 76ers", "Philadelphia"),
        (4, "DAL", "Dallas Mavericks", "Dallas"),
        (5, "DEN", "Denver Nuggets", "Denver"),
        (6, "ATL", "Atlanta Hawks", "Atlanta"),
    ]
    for tid, abbr, full_name, city in teams:
        db.execute(
            "INSERT OR IGNORE INTO teams(team_id, abbreviation, full_name, city) "
            "VALUES (?, ?, ?, ?)",
            (tid, abbr, full_name, city),
        )
    db.save_team_stats([
        _team_stats("IND", 15, 12), _team_stats("POR", 10, 17),
        _team_stats("PHI", 14, 13), _team_stats("DAL", 12, 15),
        _team_stats("DEN", 19, 8), _team_stats("ATL", 13, 14),
    ])
    db.upsert_games([
        {
            "game_id": "401910130", "game_date": GAME_DATE,
            "start_time": f"{GAME_DATE}T20:00:00", "status": "In Progress",
            "home_abbr": "IND", "away_abbr": "POR", "source": "espn",
            "home_score": 26, "away_score": 40, "period": 2, "clock": "7:24",
        },
        {
            "game_id": "401910131", "game_date": GAME_DATE,
            "start_time": f"{GAME_DATE}T20:00:00", "status": "In Progress",
            "home_abbr": "PHI", "away_abbr": "DAL", "source": "espn",
            "home_score": 31, "away_score": 33, "period": 2, "clock": "7:31",
        },
        {
            "game_id": "401910132", "game_date": GAME_DATE,
            "start_time": f"{GAME_DATE}T22:00:00", "status": "Scheduled",
            "home_abbr": "DEN", "away_abbr": "ATL", "source": "espn",
        },
    ])

    # Snapshot oficial (mismos valores que nba_analytics.db del 2026-12-17).
    # 401910130 POR@IND: Under 227.5 -5.4%; ML home IND 2.04 +25.1%.
    db.upsert_prediction({
        "game_id": "401910130",
        "created_at": "2026-12-17 20:03:01-04:00",
        "exp_margin": 18.87, "exp_total": 221.18,
        "spread_line": 1.5, "total_line": 227.5,
        "prob_home_ml": 0.8771678661044634, "prob_away_ml": 0.1228321338955366,
        "prob_home_spread": 0.8949389877821149, "prob_away_spread": 0.10506101221788511,
        "prob_over": 0.44611220810893804, "prob_under": 0.553887791891062,
        "odds": {
            "ml:home": {"odds": 2.04, "odds_input": "+104"},
            "ml:away": {"odds": 1.8130081300813008, "odds_input": "-123"},
            "spread:home": {"odds": 1.9433962264150944, "odds_input": "-106"},
            "spread:away": {"odds": 1.8771929824561404, "odds_input": "-114"},
            "total:over": {"odds": 1.925925925925926, "odds_input": "-108"},
            "total:under": {"odds": 1.8928571428571428, "odds_input": "-112"},
        },
        "ev": {
            "ml:home": 0.2509224635008209, "ml:away": -0.3247343175667665,
            "spread:home": 0.24648508010881787, "spread:away": -0.35538157420227456,
            "total:over": -0.06983518188390453, "total:under": -0.05406095777722336,
        },
    })
    # 401910131 DAL@PHI: Under 226.5 -3.2%; DAL +7.5 1.95 +11.3%.
    db.upsert_prediction({
        "game_id": "401910131",
        "created_at": "2026-12-17 20:03:01-04:00",
        "exp_margin": -1.7, "exp_total": 217.95,
        "spread_line": -7.5, "total_line": 226.5,
        "prob_home_ml": 0.45563324128510674, "prob_away_ml": 0.5443667587148933,
        "prob_home_spread": 0.27322320923383925, "prob_away_spread": 0.7267767907661608,
        "prob_over": 0.42684711996111013, "prob_under": 0.5731528800388899,
        "odds": {
            "ml:home": {"odds": 1.3246753246753247, "odds_input": "-308"},
            "ml:away": {"odds": 3.5, "odds_input": "+250"},
            "spread:home": {"odds": 1.8695652173913042, "odds_input": "-115"},
            "spread:away": {"odds": 1.9523809523809523, "odds_input": "-105"},
            "total:over": {"odds": 1.9345794392523366, "odds_input": "-107"},
            "total:under": {"odds": 1.8849557522123894, "odds_input": "-113"},
        },
        "ev": {
            "ml:home": -0.12706398939883204, "ml:away": 0.08138153649351898,
            "spread:home": -0.22654392465054551, "spread:away": 0.113399116472098,
            "total:over": -0.09125017911726074, "total:under": -0.032439307922936866,
        },
    })
    # 401910132 ATL@DEN (Scheduled): Under 234.5 +9.5%; ML away ATL 2.49 +1.5%.
    db.upsert_prediction({
        "game_id": "401910132",
        "created_at": "2026-12-17 20:03:01-04:00",
        "exp_margin": 2.09, "exp_total": 223.47,
        "spread_line": -4.5, "total_line": 234.5,
        "prob_home_ml": 0.5543212559674257, "prob_away_ml": 0.44567874403257435,
        "prob_home_spread": 0.4374256014532325, "prob_away_spread": 0.5625743985467675,
        "prob_over": 0.41255422618488236, "prob_under": 0.5874457738151176,
        "odds": {
            "ml:home": {"odds": 1.5617977528089888, "odds_input": "-178"},
            "ml:away": {"odds": 2.49, "odds_input": "+149"},
            "spread:home": {"odds": 1.925925925925926, "odds_input": "-108"},
            "spread:away": {"odds": 1.8928571428571428, "odds_input": "-112"},
            "total:over": {"odds": 1.9090909090909092, "odds_input": "-110"},
            "total:under": {"odds": 1.9090909090909092, "odds_input": "-110"},
        },
        "ev": {
            "ml:home": -0.08432736751209358, "ml:away": 0.014778512664477716,
            "spread:home": -0.03814434965060959, "spread:away": -0.08520832933802985,
            "total:over": -0.11492862284004612, "total:under": 0.0947712722626114,
        },
    })
    for gid, spread_home, total, odds_override in (
        ("401910130", 1.5, 227.5, None),
        ("401910131", -7.5, 226.5, None),
        ("401910132", -4.5, 234.5, None),
    ):
        pred = db.get_prediction(gid) or {}
        odds_map = pred.get("odds") or {}
        spread_sel = "away" if gid == "401910130" else "home"
        for key, (market, selection, line) in {
            "spread:home": ("spread", "home", spread_home),
            "spread:away": ("spread", "away", -spread_home),
            "total:over": ("total", "over", total),
            "total:under": ("total", "under", total),
            "ml:home": ("ml", "home", None),
            "ml:away": ("ml", "away", None),
        }.items():
            meta = odds_map.get(key) or {}
            db.save_market_line(
                gid, market, selection, line, meta.get("odds"),
                odds_input=meta.get("odds_input"), source="espn", is_frozen=True,
            )


def _mini_db(tmp_path, monkeypatch):
    path = tmp_path / "snapshot.db"
    db = Database(path)
    _seed(db)
    # Forzar formato JSON texto como en la slim real (odds_json/ev_json).
    import json
    for gid in ("401910130", "401910131", "401910132"):
        pred = db.get_prediction(gid)
        db.execute(
            "UPDATE predictions SET odds_json=?, ev_json=? WHERE game_id=?",
            (json.dumps(pred.get("odds") or {}), json.dumps(pred.get("ev") or {}), gid),
        )
    monkeypatch.setattr(web_app, "DB_PATH", path)
    return db, path


class TestOddsFormatRegression:
    def test_already_formatted_american_is_not_double_converted(self):
        assert web_app._format_odds("+149") == "+149"
        assert web_app._format_odds("-110") == "-110"
        assert web_app._format_odds(2.49) == "+149"
        assert web_app._format_odds(1.9090909090909092) == "-110"
        assert "+14800" not in web_app._format_odds("+149")


class TestStoredSnapshotLiveGames:
    def test_live_stored_prediction_picks_lines_odds_ev_exact(self, tmp_path, monkeypatch):
        db, path = _mini_db(tmp_path, monkeypatch)
        try:
            games = get_games_for_date(db, GAME_DATE)
            dal = next(g for g in games if g["game_id"] == "401910131")
            assert dal["spread_line_num"] == -7.5
            assert dal["away_spread_line_num"] == 7.5
            assert dal["total_pick"]["side"] == "Under"
            assert dal["spread_odds"] == "-105"
            assert dal["total_odds"] == "-113"
            assert dal["ml_home_odds"] == "-308"
            assert dal["ml_away_odds"] == "+250"
            picks = dal["two_picks"]
            assert len(picks) == 2
            total_p = next(p for p in picks if p["market"] == "total")
            side_p = next(p for p in picks if p["market"] == "spread")
            assert total_p["selection"] == "under"
            assert total_p["line"] == 226.5
            assert total_p["odds"] == pytest.approx(1.88)
            assert total_p["ev_pct"] == pytest.approx(-1.4)
            assert total_p["odds"] is not None and total_p["ev_pct"] is not None
            assert side_p["selection"] == "away"
            assert side_p["line"] == 7.5
            assert side_p["odds"] == pytest.approx(1.95)
            assert side_p["ev_pct"] == pytest.approx(14.5)
            assert side_p["frozen_source"] == "stored_prediction"
            assert side_p["informational"] is False

            # La API (/api/state -> analyze_game + _game_card) sirve lo mismo.
            game_row = db.get_game("401910131")
            analysis = analyze_game(
                db, game_row, ro_adapter=Database.readonly_adapter(path)
            )
            card = _game_card(game_row, analysis, db.get_prediction("401910131"))
            assert card["spread_line"] == pytest.approx(-7.5)
            assert card["total_line"] == pytest.approx(226.5)
            assert card["spread_away_odds"] == pytest.approx(1.95)
            assert card["total_odds"] == pytest.approx(1.88)
            assert card["total_pick"]["side"] == "Under"
            assert card["pick_label"] == "DAL +7.5"
            apicks = card["two_picks"]
            atotal = next(p for p in apicks if p["market"] == "total")
            aside = next(p for p in apicks if p["market"] == "spread")
            assert atotal["line"] == 226.5
            assert atotal["odds"] == pytest.approx(1.88)
            assert atotal["ev_pct"] == pytest.approx(-1.4)
            assert aside["line"] == 7.5
            assert aside["odds"] == pytest.approx(1.95)
            assert aside["ev_pct"] == pytest.approx(14.5)
            assert all(p["odds"] is not None and p["ev_pct"] is not None for p in apicks)
        finally:
            db.close()

    def test_live_por_ind_stored_snapshot_exact(self, tmp_path, monkeypatch):
        db, _ = _mini_db(tmp_path, monkeypatch)
        try:
            games = get_games_for_date(db, GAME_DATE)
            por = next(g for g in games if g["game_id"] == "401910130")
            assert por["spread_line_num"] == 1.5
            assert por["away_spread_line_num"] == -1.5
            assert por["total_pick"]["side"] == "Under"
            assert por["spread_odds"] == "-114"
            assert por["total_odds"] == "-112"
            assert por["ml_home_odds"] == "+104"
            picks = {p["market"]: p for p in por["two_picks"]}
            total_p = picks["total"]
            side_p = picks["spread"]
            assert total_p["selection"] == "under"
            assert total_p["line"] == 227.5
            assert total_p["odds"] == pytest.approx(1.89)
            assert total_p["ev_pct"] == pytest.approx(-2.2)
            assert side_p["selection"] == "home"
            assert side_p["label"] == "IND +1.5 · EV atípico / Revisión"
            assert side_p["line"] == 1.5
            assert side_p["odds"] == pytest.approx(1.94)
            assert side_p["ev_pct"] == pytest.approx(15.0)
            assert side_p["frozen_source"] == "stored_prediction"
            assert all(
                p["odds"] is not None and p["ev_pct"] is not None
                for p in (total_p, side_p)
            )
        finally:
            db.close()

    def test_scheduled_stored_snapshot_uses_official_ev_and_ml_atl(self, tmp_path, monkeypatch):
        db, path = _mini_db(tmp_path, monkeypatch)
        try:
            games = get_games_for_date(db, GAME_DATE)
            atl = next(g for g in games if g["game_id"] == "401910132")
            assert atl["spread_line_num"] == -4.5
            assert atl["away_spread_line_num"] == 4.5
            assert atl["total_pick"]["side"] == "Under"
            assert atl["total_odds"] == "-110"
            assert atl["best_side"]["odds"] == "+149"
            assert atl["data_complete"] is False
            assert atl["best_side"]["ev_pct"] is None
            assert atl["best_side"]["pick_status"].startswith("Sin base")
            picks = {p["market"]: p for p in atl["two_picks"]}
            total_p = picks["total"]
            side_p = picks["ml"]
            assert total_p["selection"] == "under"
            assert total_p["line"] == 234.5
            assert total_p["odds"] == pytest.approx(1.91)
            assert total_p["ev_pct"] is None
            assert total_p["pick_status"].startswith("Sin base")
            assert side_p["selection"] == "away"
            assert side_p["line"] is None
            assert side_p["odds"] == pytest.approx(2.49)
            assert side_p["ev_pct"] is None
            assert side_p["pick_status"].startswith("Sin base")
            assert side_p["label"] == "ATL"

            game_row = db.get_game("401910132")
            analysis = analyze_game(
                db, game_row, ro_adapter=Database.readonly_adapter(path)
            )
            card = _game_card(game_row, analysis, db.get_prediction("401910132"))
            assert card["total_pick"]["side"] == "Under"
            assert card["total_odds"] == pytest.approx(1.91)
            assert card["spread_away_odds"] == pytest.approx(1.89)
            assert card["data_complete"] is False
            assert all(p["ev_pct"] is None for p in card["two_picks"])
            assert all(p["pick_status"].startswith("Sin base") for p in card["two_picks"])
        finally:
            db.close()


class TestHeaderSpreadCoherentWithMl:
    def test_underdog_spread_positive_and_header_shows_inverted_away(self, tmp_path, monkeypatch):
        db, _ = _mini_db(tmp_path, monkeypatch)
        try:
            games = get_games_for_date(db, GAME_DATE)
            by_id = {g["game_id"]: g for g in games}
            # DAL +7.5 (underdog visitante) y ATL +4.5 (underdog visitante).
            dal = by_id["401910131"]
            atl = by_id["401910132"]
            # DAL: Total Under + Spread Away (DAL) por EV máximo
            dal_side = next(p for p in dal["two_picks"] if p["market"] != "total")
            assert dal_side["market"] == "spread"
            assert dal_side["selection"] == "away"
            assert dal_side["label"] == "DAL +7.5"
            atl_side = next(p for p in atl["two_picks"] if p["market"] != "total")
            assert atl_side["label"] == "ATL"
            # Signo de cabecera: visitante = -spread_line_num (home-perspectiva).
            assert dal["away_spread_line_num"] == -dal["spread_line_num"] == 7.5
            assert atl["away_spread_line_num"] == -atl["spread_line_num"] == 4.5

            html = web_app._JINJA_ENV.get_template("index.html").render(
                games=games, live_games=[], parley_3=[], parley_6=[],
                standings=[], standings_full=[], stats_table=[],
                perf_history={"hits": 0, "misses": 0, "accuracy": 0.0},
                learning=[], line_movement=[], today=GAME_DATE, yesterday="2026-12-16",
            )
            assert "+14800" not in html
            assert "UNDER 226.5" in html
            assert "UNDER 234.5" in html
            assert "+149" in html
            assert "pendiente" not in html.lower()
            assert "DAL" in html
            assert "ATL" in html
            assert "POR -1.5" in html
        finally:
            db.close()


class TestPick1TotalRule:
    def test_pick1_is_total_when_total_available(self, tmp_path, monkeypatch):
        """Regla de negocio: Pick 1 es Total obligatorio si hay total_line,
        aunque el EV sea negativo (nunca el lado/ML sube a Pick 1)."""
        db, _ = _mini_db(tmp_path, monkeypatch)
        try:
            games = get_games_for_date(db, GAME_DATE)
            for g in games:
                two_picks = g.get("two_picks") or []
                assert len(two_picks) <= 2, f"{g['game_id']}: {len(two_picks)} picks (maximo 2)"
                if g.get("total_line") is not None:
                    assert len(two_picks) >= 1, f"{g['game_id']}: sin picks a pesar de tener total"
                    assert two_picks[0]["market"] == "total", (
                        f"{g['game_id']}: Pick 1 es {two_picks[0]['market']}, esperaba total")
                    assert float(two_picks[0]["line"]) == float(g["total_line"])
        finally:
            db.close()
