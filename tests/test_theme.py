"""Tests del tema visual índigo y del logo nuevo (desde 976d33aa…)."""
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

ASSETS = BASE_DIR / "web" / "assets"


class TestNewLogoAssets:
    def test_standardized_logo_and_favicon_exist(self):
        logo = ASSETS / "mavericks-logo.png"
        favicon = ASSETS / "favicon.png"
        svg = ASSETS / "mavericks-logo.svg"
        assert logo.exists() and logo.stat().st_size > 10_000
        assert favicon.exists() and favicon.stat().st_size > 1_000
        assert svg.exists() and "<svg" in svg.read_text(encoding="utf-8")
        # Fuente original conservada en web/assets como respaldo.
        assert list(ASSETS.glob("976d33aa-2c9d-400d-b867-e821c3c19258.*"))

    def test_index_uses_new_logo_with_fallback_and_favicon(self):
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        assert "/assets/mavericks-logo.png" in html
        assert "onerror=" in html and "/assets/mavericks-logo.svg" in html
        assert "/assets/favicon.png" in html
        assert "mavericks-icon" not in html  # logo viejo fuera de referencias activas
        assert 'class="logo-img"' in html
        # Sidebar: NHL sigue justo tras Fútbol.
        assert html.index('data-side-view="nhl"') > html.index('data-side-view="football"')

    def test_theme_palette_and_logo_css(self):
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        assert "#080617" in css  # fondo app
        assert "#100b29" in css  # sidebar
        assert "--brand-gradient" in css
        assert "#ffd93d" in css and "#ff2a85" in css and "#6a4cff" in css
        assert "#8be86b" in css  # verde menta (EV+)
        assert ".logo-img" in css and "border-radius: 50%" in css
        assert "::-webkit-scrollbar-thumb" in css

class TestUiV201NbaHoursAndPills:
    def test_nba_card_start_time_label_caracas(self, tmp_path, monkeypatch):
        import web_app
        from database import Database

        monkeypatch.delenv("MAVERICKS_TZ", raising=False)  # default America/Caracas
        path = tmp_path / "mini.db"
        db = Database(path)
        try:
            db.execute(
                "INSERT OR IGNORE INTO teams(team_id, abbreviation, full_name, city) "
                "VALUES (1, 'CLE', 'Cleveland Cavaliers', 'Cleveland'), "
                "(2, 'SAS', 'San Antonio Spurs', 'San Antonio')"
            )
            db.save_team_stats([
                {"team_abbr": "CLE", "as_of_date": "2026-12-14", "season": "2026-27",
                 "gp": 25, "wins": 10, "losses": 15, "pts_pg": 112.0, "pace": 101.0,
                 "ortg": 112.0, "drtg": 114.0, "efg_pct": 52.0, "tov_pct": 14.0,
                 "source": "espn-public", "l5_wins": 2, "l5_losses": 3},
                {"team_abbr": "SAS", "as_of_date": "2026-12-14", "season": "2026-27",
                 "gp": 26, "wins": 21, "losses": 5, "pts_pg": 116.0, "pace": 101.0,
                 "ortg": 116.0, "drtg": 110.0, "efg_pct": 54.0, "tov_pct": 13.0,
                 "source": "espn-public", "l5_wins": 4, "l5_losses": 1},
            ])
            db.upsert_games([{
                "game_id": "401910115", "game_date": "2026-12-15",
                # naive = hora pared del servidor de sync (Caracas): 8:00 p.m.
                "start_time": "2026-12-15T20:00:00",
                "home_abbr": "CLE", "away_abbr": "SAS", "status": "Scheduled",
                "source": "espn",
            }])
            monkeypatch.setattr(web_app, "DB_PATH", path)
            games = web_app.get_games_for_date(db, "2026-12-15")
            assert games and games[0]["start_time_label"] == "8:00 p.m. (UTC-4)"
            assert "00:00" not in games[0]["start_time_label"]
        finally:
            db.close()

    def test_pills_active_calendar_and_compact_markets(self):
        import re

        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        assert "Hora por confirmar" in js and "Hora por confirmar" in html
        assert js.count('classList.toggle("active"') >= 2  # NBA + NHL sync de píldoras
        assert "syncNhlDatePills" in js
        assert ".date-pill.active" in css
        picker_rule = re.search(r"#date-picker\s*\{([^}]*)\}", css)
        assert picker_rule and "display: none" not in picker_rule.group(1)  # calendario visible
        assert 'body[data-density-nba="compact"] .odds-row' in css
        assert 'body[data-density-nba="compact"] .odds-cell' in css


class TestV207SnapshotPreference:
    def test_game_card_live_prefers_memory_snapshot_over_recomputed(self, monkeypatch):
        import web_app

        monkeypatch.delenv("MAVERICKS_TZ", raising=False)
        gid = "401910777"
        web_app._nba_snapshot_store(
            {"game_id": gid, "game_date": "2026-12-15"},
            [
                {"market": "total", "selection": "over", "label": "Over 225.5", "line": 225.5,
                 "prob": 0.58, "odds": 1.91, "ev_pct": 10.8, "reason": "pre"},
                {"market": "spread", "selection": "home", "label": "CLE +5.5", "line": 5.5,
                 "prob": 0.55, "odds": 1.91, "ev_pct": 5.0, "reason": "pre"},
            ],
        )
        try:
            def _row(market, selection, prob, odds, line=None):
                return {"market": market, "selection": selection, "key": f"{market}:{selection}",
                        "label": f"{market} {selection}", "prob": prob, "odds": odds,
                        "ev_pct": None, "line": line, "market_line": line, "edge_novig": None,
                        "model_delta": None, "push": 0.0}

            markets = [
                _row("ml", "away", 0.57, 1.45), _row("ml", "home", 0.43, 2.83),
                _row("spread", "away", 0.46, 1.91, -5.5), _row("spread", "home", 0.54, 1.91, 5.5),
                _row("total", "over", 0.42, None, 223.5), _row("total", "under", 0.58, 1.93, 223.5),
            ]
            game = {"game_id": gid, "game_date": "2026-12-15",
                    "start_time": "2026-12-15T20:00:00", "status": "In Progress",
                    "home_abbr": "CLE", "away_abbr": "SAS", "home_score": 90,
                    "away_score": 95, "period": 4, "clock": "5:00", "source": "espn"}
            analysis = {
                "projection": {"exp_margin": -2.9, "exp_total": 221.7, "home_pts": 109.4, "away_pts": 112.3},
                "probabilities": {"ml_home": 0.43, "ml_away": 0.57, "over": 0.42, "under": 0.58},
                "markets": markets, "market_lines": {},
                "features": {"home": {"wins": 10, "losses": 15}, "away": {"wins": 21, "losses": 5}},
                "injuries": [], "picks": markets,
                "two_picks": [{"market": "ml", "selection": "away", "label": "SAS",
                               "prob": 0.57, "odds": 1.45, "ev_pct": None}],
            }
            card = web_app._game_card(game, analysis, None)
            markets_out = {p.get("market") for p in card["two_picks"]}
            assert markets_out == {"total", "spread"}  # manda el snapshot, no el ML recalculado
            assert all(p.get("frozen") for p in card["two_picks"])
        finally:
            web_app._NBA_PREGAME_SNAPSHOTS.pop(gid, None)

    def test_total_chip_never_renders_dash_line(self):
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        assert "game.total_line != '—'" in html


class TestV203FrozenPicksAndBake:
    def test_live_game_keeps_frozen_pregame_pick_without_current_lines(self, tmp_path, monkeypatch):
        import web_app
        from database import Database

        monkeypatch.delenv("MAVERICKS_TZ", raising=False)
        path = tmp_path / "mini.db"
        db = Database(path)
        try:
            db.execute(
                "INSERT OR IGNORE INTO teams(team_id, abbreviation, full_name, city) "
                "VALUES (1, 'CLE', 'Cleveland Cavaliers', 'Cleveland'), "
                "(2, 'SAS', 'San Antonio Spurs', 'San Antonio')"
            )
            db.save_team_stats([
                {"team_abbr": "CLE", "as_of_date": "2026-12-14", "season": "2026-27",
                 "gp": 25, "wins": 10, "losses": 15, "pts_pg": 112.0, "pace": 101.0,
                 "ortg": 112.0, "drtg": 114.0, "efg_pct": 52.0, "tov_pct": 14.0,
                 "source": "espn-public", "l5_wins": 2, "l5_losses": 3},
                {"team_abbr": "SAS", "as_of_date": "2026-12-14", "season": "2026-27",
                 "gp": 26, "wins": 21, "losses": 5, "pts_pg": 116.0, "pace": 101.0,
                 "ortg": 116.0, "drtg": 110.0, "efg_pct": 54.0, "tov_pct": 13.0,
                 "source": "espn-public", "l5_wins": 4, "l5_losses": 1},
            ])
            db.upsert_games([{
                "game_id": "401910115", "game_date": "2026-12-15",
                "start_time": "2026-12-15T20:00:00",
                "home_abbr": "CLE", "away_abbr": "SAS", "status": "In Progress",
                "home_score": 50, "away_score": 45, "source": "espn",
            }])
            db.upsert_prediction({
                "game_id": "401910115", "exp_margin": -2.0, "exp_total": 224.0,
                "home_pts": 111.0, "away_pts": 113.0, "home_poss": 100.0, "away_poss": 100.0,
                "prob_home_ml": 0.40, "prob_away_ml": 0.60,
                "prob_home_spread": 0.45, "prob_away_spread": 0.55,
                "prob_over": 0.58, "prob_under": 0.42,
                "prob_home_tt_over": 0.5, "prob_home_tt_under": 0.5,
                "prob_away_tt_over": 0.52, "prob_away_tt_under": 0.48,
                "spread_line": 4.5, "total_line": 225.5,
                "home_tt_line": 110.5, "away_tt_line": 112.5,
                "odds": {"total:over": 1.91, "total:under": 1.91, "ml:home": 2.62,
                         "ml:away": 1.515, "spread:home": 1.95, "spread:away": 1.87},
                "ev": {},
            })
            monkeypatch.setattr(web_app, "DB_PATH", path)
            games = web_app.get_games_for_date(db, "2026-12-15")
            picks = games[0]["two_picks"]
            assert picks, "en vivo sin líneas actuales no debe vaciar los picks"
            assert any(p.get("frozen") for p in picks)  # pick pre-partido congelado
            assert any(p.get("odds") for p in picks)  # cuota del snapshot, no inventada
        finally:
            db.close()

    def test_memory_snapshot_fills_live_game_without_stored_pred(self, tmp_path, monkeypatch):
        import web_app
        from database import Database

        monkeypatch.delenv("MAVERICKS_TZ", raising=False)
        path = tmp_path / "mini2.db"
        db = Database(path)
        gid = "401910999"
        try:
            db.execute(
                "INSERT OR IGNORE INTO teams(team_id, abbreviation, full_name, city) "
                "VALUES (1, 'CLE', 'Cleveland Cavaliers', 'Cleveland'), "
                "(2, 'SAS', 'San Antonio Spurs', 'San Antonio')"
            )
            db.upsert_games([{
                "game_id": gid, "game_date": "2026-12-15",
                "start_time": "2026-12-15T20:00:00",
                "home_abbr": "CLE", "away_abbr": "SAS", "status": "In Progress",
                "home_score": 50, "away_score": 45, "source": "espn",
            }])
            # Snapshot pre-partido en memoria (sin fila en predictions ni líneas).
            web_app._nba_snapshot_store(
                {"game_id": gid, "game_date": "2026-12-15"},
                [
                    {"market": "total", "selection": "over", "label": "Over 232.5", "line": 232.5,
                     "prob": 0.58, "odds": 1.91, "ev_pct": 10.8, "reason": "pre"},
                    {"market": "spread", "selection": "home", "label": "CLE +5.5", "line": 5.5,
                     "prob": 0.55, "odds": 1.91, "ev_pct": 5.0, "reason": "pre"},
                ],
            )
            monkeypatch.setattr(web_app, "DB_PATH", path)
            games = web_app.get_games_for_date(db, "2026-12-15")
            picks = games[0]["two_picks"]
            assert picks and all(p.get("frozen") for p in picks)
            assert {p["market"] for p in picks} == {"total", "spread"}
            by_market = {p["market"]: p for p in picks}
            assert by_market["total"]["line"] == 232.5 and by_market["total"]["selection"] == "over"
            assert by_market["spread"]["line"] == 5.5 and by_market["spread"]["selection"] == "home"
        finally:
            web_app._NBA_PREGAME_SNAPSHOTS.pop(gid, None)
            db.close()

    def test_memory_snapshot_ttl_purges_old_entries(self):
        import web_app
        from datetime import datetime, timedelta

        old_ts = (datetime.now().astimezone() - timedelta(hours=25)).isoformat(timespec="minutes")
        web_app._NBA_PREGAME_SNAPSHOTS["old-game"] = {"date": "2026-12-14", "picks": [], "ts": old_ts}
        try:
            web_app._nba_snapshot_store(
                {"game_id": "new-game", "game_date": "2026-12-15"},
                [{"market": "total", "selection": "over", "label": "Over 232.5", "line": 232.5,
                  "prob": 0.58, "odds": 1.91, "ev_pct": 10.8}],
            )
            assert "old-game" not in web_app._NBA_PREGAME_SNAPSHOTS  # >24h purgado
            assert web_app._NBA_PREGAME_SNAPSHOTS["new-game"]["ts"]
        finally:
            web_app._NBA_PREGAME_SNAPSHOTS.pop("new-game", None)
            web_app._NBA_PREGAME_SNAPSHOTS.pop("old-game", None)

    def test_template_pending_lines_and_compact_injuries(self):
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        assert "Línea pendiente" in html
        assert "injuries-compact" in html and "Ver detalle" in html
        assert "odds-pending" in html

    def test_daily_bake_script_and_workflow(self, capsys):
        import importlib.util
        from datetime import date

        spec = importlib.util.spec_from_file_location(
            "nhl_daily_bake", BASE_DIR / "scripts" / "nhl_daily_bake.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        dates = mod.dates_for(date(2026, 12, 16))
        assert dates["ayer"].isoformat() == "2026-12-15"
        assert dates["hoy"].isoformat() == "2026-12-16"
        assert dates["manana"].isoformat() == "2026-12-17"
        cmds = mod.build_commands(dates)
        assert len(cmds) == 5 and cmds[0][-2] == "2026-12-15" and "--slim" in cmds[0]
        assert any("refresh_scores" in " ".join(c) for c in cmds)  # sync NBA previo al bake
        assert any(c[1] == "run_engine.py" and "nhl" not in c and c[-2] == "2026-12-16" for c in cmds)
        assert len(mod.build_commands(dates, include_tomorrow=True)) == 7
        assert mod.main(["--dry-run", "--date", "2026-12-16"]) == 0
        assert "[dry-run]" in capsys.readouterr().out
        wf = (BASE_DIR / ".github" / "workflows" / "nhl-daily-bake.yml").read_text(encoding="utf-8")
        assert "contents: write" in wf
        assert "0 7 * * *" in wf and "workflow_dispatch" in wf
        assert "nhl_daily_bake.py" in wf and "[skip ci]" in wf


class TestV204DashesBannerSidebar:
    def test_no_dash_per_missing_odds_side(self):
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        assert "ml_home_odds or '—'" not in html
        assert "game.ml_home_odds and game.ml_away_odds" in html  # ML solo si ambos lados
        assert "Línea pendiente" in html

    def test_no_picks_one_line_banner(self):
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        assert "no-picks-banner" in html and "no-picks-banner" in css
        assert "Sin picks disponibles para este partido" not in html  # caja grande eliminada
        assert "gc-no-picks" in js

    def test_sidebar_single_active_sync(self):
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        assert 'querySelectorAll(".sidebar-left .nav-item")' in js
        assert 'classList.remove("active")' in js


class TestV205GcRouteParity:
    def test_gc_odds_cells_no_dash_per_missing_side(self):
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        assert js.count("Línea pendiente") >= 4  # ML away/home + TOTAL away/home
        assert "hasMl ? american" not in js  # patrón viejo que pintaba el otro lado con —
        assert "EV pendiente" in js

    def test_no_picks_banner_own_row_and_no_duplicate_panel(self):
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        assert ".gc-no-picks { grid-column: 1 / -1; width: 100%;" in css
        assert "flex-basis: 100%" in css
        assert ".expand-btn:disabled" in css and "pointer-events: none" in css
        # El panel servidor solo se renderiza si realmente hay picks.
        assert '{% if game.two_picks %}<div class="picks-panel"' in html
        assert "EV pendiente" in html


class TestUiV21PortalFloat:
    def test_portal_asset_and_layer_present(self):
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        assert "dashboard-portal-layer" in html
        assert "/assets/dashboard-portal.png" in html
        assert "/assets/dashboard-portal.svg" in html  # fallback onerror
        svg = BASE_DIR / "web" / "assets" / "dashboard-portal.svg"
        assert svg.exists() and svg.stat().st_size > 1_000
        assert "games-section dashboard-float" in html
        assert 'id="nba-audit-panel"' in html
        dockerignore = (BASE_DIR / ".dockerignore").read_text(encoding="utf-8")
        assert "!web/assets/dashboard-portal.png" in dockerignore
        assert "!web/assets/dashboard-portal.svg" in dockerignore

    def test_portal_animations_bento_and_reduced_motion(self):
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        for needle in ("@keyframes portal-spin", "@keyframes portal-pulse",
                       "@keyframes portal-counter-spin", "prefers-reduced-motion",
                       ".dashboard-float", ".dashboard-portal-layer",
                       "minmax(0, 1.55fr)", "animation: none !important"):
            assert needle in css, needle

    def test_parallax_js_present(self):
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        assert "--portal-x" in js and "prefers-reduced-motion" in js
        assert "nba-audit-panel" in js


class TestUiV211FloatSidebarBento:
    def test_float_panel_glass_without_brand_fill(self):
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        assert "background-clip: padding-box" not in css  # sin relleno gradiente de fondo
        assert "var(--glass-bg)" in css and "rgba(6, 12, 26, 0.24)" in css  # glass portal del float
        assert "0 0 0 1px rgba(125,249,255,.20)" in css  # borde fino cian portal

    def test_sidebar_collapsed_rail_and_mobile_drawer(self):
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        assert "body.sidebar-collapsed" in css and "--sidebar-w-collapsed" in css
        assert ".sidebar-backdrop" in css
        assert 'id="sidebar-toggle"' in html and 'id="sidebar-backdrop"' in html
        assert "mavericks-sidebar-collapsed" in js and "toggleSidebar" in js
        assert "closeMobileDrawer" in js

    def test_bento_single_column_fallback(self):
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        assert "bento-single" in css and "bento-single" in js
        assert "minmax(0, 1.55fr) minmax(300px, 0.85fr)" in css


class TestUiV212PortalPaleta:
    def test_glass_tokens_and_float_transparency(self):
        import re

        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        assert "--glass-bg: rgba(6, 12, 26, 0.24)" in css
        assert "--portal-cyan: #7df9ff" in css and "--portal-ice: #9ad8ff" in css
        assert "154, 216, 255" in css or "154,216,255" in css
        float_rule = re.search(r"\.dashboard-float\s*\{([^}]*)\}", css)
        assert float_rule and "blur(3px)" not in float_rule.group(1)
        assert "rgba(14, 10, 38, 0.78)" not in css  # fondo opaco anterior reemplazado

    def test_portal_anchored_to_content_offset(self):
        import re

        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        assert "--content-offset: var(--sidebar-w)" in css
        assert "--content-offset: var(--sidebar-w-collapsed)" in css
        layer_rules = re.findall(r"\.dashboard-portal-layer\s*\{([^}]*)\}", css)
        assert any("left: var(--content-offset)" in r for r in layer_rules)
        assert any("right: 0" in r for r in layer_rules)


class TestUiV213PortalAndTopPicks:
    def test_portal_svg_layers_and_palette(self):
        svg = (BASE_DIR / "web" / "assets" / "dashboard-portal.svg").read_text(encoding="utf-8")
        for needle in ("portal-outer-gear", "portal-mid-rings", "portal-inner-core",
                       "portal-particles", "portal-seg", "#7df9ff", "#9ad8ff",
                       "#dbe7ff", "#6a4cff", "#ff2a85", "#ffd93d"):
            assert needle in svg, needle

    def test_portal_animations_css(self):
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        for needle in ("@keyframes portal-breathe", "@keyframes portal-assemble",
                       "@keyframes portal-gather", "portal-counter-spin",
                       ".portal-particles circle", "conic-gradient"):
            assert needle in css, needle
        assert css.count("portal-breathe") >= 2  # definición reducida también se detiene

    def test_top_picks_fallback_and_strip_without_0_0(self):
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        assert "fromGames" in js  # Top Picks construidos desde two_picks si daily_top3 vacío
        assert "picks disponibles" in js
        assert "data-nba-open" in js and "_hasRealScore" in js
        assert "Informativo (-EV)" in js
        assert js.count("Informativo (-EV)") >= 2  # gc NBA + caja NHL

    def test_server_chips_not_duplicated(self):
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        assert "_bs.get('market') == 'spread'" in html
        assert "_bs.get('market') == 'total'" in html
        assert "_bs.get('market') == 'ml'" in html


class TestV214StripTopInformativoYGuiones:
    def test_strip_abbr_helper_and_no_zero_zero(self):
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        assert "abbrOf" in js and "_hasRealScore" in js
        assert "data-nba-open" in js

    def test_server_plus_ev_rule_and_informativo_tags(self):
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        assert html.count("Informativo (-EV)") >= 2  # total + side en template
        assert "_bs.get('odds') != '—'" in html  # métricas sin guion de cuota

    def test_strip_scrollbar_and_footer_clearance_css(self):
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        assert ".combo-strip::-webkit-scrollbar" in css
        assert "scrollbar-width: thin" in css
        assert ".dashboard-float { padding-bottom" not in css  # sin reglas rotas de padding


class TestUiV215StripsInicioResponsive:
    def test_server_strips_visible_on_first_paint(self):
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        seg = html[html.index('id="nba-matchup-strip"'):html.index('id="nba-matchup-strip"') + 700]
        assert "data-nba-open" in seg and " vs " in seg  # píldoras con equipos desde servidor
        assert "id=\"nba-top-picks\"" in html and "_toppicks" in html

    def test_inicio_inminente_logic_present(self):
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        assert js.count("Inicio inminente") >= 2  # gc render + polling servidor

    def test_zero_dash_guards_and_mobile_css(self):
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        assert "_bs.get('odds') != '—'" in html
        assert "viewport-fit=cover" in html
        assert "min(84vw, 300px)" in css
        assert "scroll-snap-type: x mandatory" in css
        assert "88dvh" in css  # bottom-sheet de modal en móvil
        assert "overflow-x: clip" in css


class TestUiV216MobileReal:
    def test_single_menu_toggle_and_no_top_gap(self):
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        assert "#menu-toggle { display: none !important; }" in css  # solo queda #sidebar-toggle
        assert 'id="sidebar-toggle"' in html
        assert "padding-top: env(safe-area-inset-top) !important" in css

    def test_date_pills_single_scroll_row_no_overlap(self):
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        assert ".date-filter-bar { flex-wrap: nowrap !important; overflow-x: auto;" in css
        assert ".date-center { display: flex; gap: 8px;" in css
        assert ".chip-group { display: flex; flex-wrap: nowrap;" in css

    def test_compact_mobile_horizontal_rows(self):
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        assert 'body[data-density-nba="compact"] .team-row' in css
        assert "grid-template-columns: auto 1fr auto auto !important" in css
        assert 'body[data-density-nba="compact"] .quarters-table' in css  # detalle oculto en compacto

    def test_no_picks_banner_one_line_and_mobile_portal(self):
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        assert "Sin picks +EV hoy" in html and "Sin picks +EV hoy" in js
        assert ".dashboard-portal-layer::before { display: none; }" in css  # scan oculto <768px
        assert ".portal-particles { display: none; }" in css  # partículas ocultas en móvil


class TestUiV217MobileReal:
    def test_date_bar_mobile_no_overlap(self):
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        assert "#date-picker { display: none !important; }" in css  # pill de fecha compacta en móvil
        assert "new Date(Date.UTC(parts[0], parts[1] - 1, parts[2]))" in js
        assert 'timeZone: "UTC"' in js and "window.innerWidth < 900" in js

    def test_filters_grid_2x2_mobile(self):
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        assert "grid-template-columns: repeat(2, minmax(110px, 1fr))" in css

    def test_compact_mobile_horizontal_rows(self):
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        assert "grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr)" in css
        assert 'body[data-density-nba="compact"] .side-home' in css
        assert 'body[data-density-nba="compact"] .no-picks-banner { display: none !important; }' in css
        assert 'body[data-density-nba="compact"] .gc-no-picks { display: none !important; }' in css


class TestUiV218PortalCentradoFechaTrends:
    def test_portal_centered_in_viewport(self):
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        assert "place-items: center" in css
        assert ".dashboard-portal-layer" in css

    def test_clean_date_row_and_trends_modules(self):
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        assert 'id="date-today-pill"' in html
        assert "#date-label { display: none; }" in css  # desktop: solo input pill
        assert 'id="nba-trends"' in html and 'data-nav-view="standings"' in html
        assert "renderNbaTrends" in js and "date-today-pill" in js
        assert 'body[data-density-nba="compact"] .quarters-table' in css

    def test_nba_final_without_snapshot_marks_frozen_missing(self, tmp_path, monkeypatch):
        import web_app
        from database import Database

        monkeypatch.delenv("MAVERICKS_TZ", raising=False)
        path = tmp_path / "mini218.db"
        db = Database(path)
        gid = "401910218"
        try:
            db.execute(
                "INSERT OR IGNORE INTO teams(team_id, abbreviation, full_name, city) "
                "VALUES (1, 'CLE', 'Cleveland Cavaliers', 'Cleveland'), "
                "(2, 'SAS', 'San Antonio Spurs', 'San Antonio')"
            )
            db.upsert_games([{
                "game_id": gid, "game_date": "2026-12-15",
                "start_time": "2026-12-15T20:00:00",
                "home_abbr": "CLE", "away_abbr": "SAS", "status": "Final",
                "home_score": 113, "away_score": 117, "source": "espn",
            }])
            web_app._NBA_PREGAME_SNAPSHOTS.pop(gid, None)
            monkeypatch.setattr(web_app, "DB_PATH", path)
            games = web_app.get_games_for_date(db, "2026-12-15")
            # Nuevo comportamiento: fallback a modelo en vivo si no hay snapshot
            assert games[0]["two_picks"], "debe devolver picks del modelo en vivo como fallback"
            assert len(games[0]["two_picks"]) == 2
            # Los picks del fallback en vivo no están congelados
            assert all(not p.get("frozen") for p in games[0]["two_picks"])
            assert games[0]["two_picks"][0].get("frozen_source") == "live_model"
            # frozen_missing ahora es False porque hay picks del modelo en vivo
            assert games[0]["frozen_missing"] is False
        finally:
            db.close()


class TestV220FrozenSettlementAdmin:
    def test_nba_final_pick_shows_settlement_labels(self, tmp_path, monkeypatch):
        import web_app
        from database import Database

        monkeypatch.delenv("MAVERICKS_TZ", raising=False)
        path = tmp_path / "mini220.db"
        db = Database(path)
        try:
            db.execute(
                "INSERT OR IGNORE INTO teams(team_id, abbreviation, full_name, city) "
                "VALUES (1, 'CLE', 'Cleveland Cavaliers', 'Cleveland'), "
                "(2, 'SAS', 'San Antonio Spurs', 'San Antonio')"
            )
            db.save_team_stats([
                {"team_abbr": "CLE", "as_of_date": "2026-12-14", "season": "2026-27",
                 "gp": 25, "wins": 10, "losses": 15, "pts_pg": 112.0, "pace": 101.0,
                 "ortg": 112.0, "drtg": 114.0, "efg_pct": 52.0, "tov_pct": 14.0,
                 "source": "espn-public", "l5_wins": 2, "l5_losses": 3},
                {"team_abbr": "SAS", "as_of_date": "2026-12-14", "season": "2026-27",
                 "gp": 26, "wins": 21, "losses": 5, "pts_pg": 116.0, "pace": 101.0,
                 "ortg": 116.0, "drtg": 110.0, "efg_pct": 54.0, "tov_pct": 13.0,
                 "source": "espn-public", "l5_wins": 4, "l5_losses": 1},
            ])
            db.upsert_games([{
                "game_id": "401910220", "game_date": "2026-12-15",
                "start_time": "2026-12-15T20:00:00",
                "home_abbr": "CLE", "away_abbr": "SAS", "status": "Final",
                "home_score": 113, "away_score": 117, "source": "espn",
            }])
            db.upsert_prediction({
                "game_id": "401910220", "exp_margin": -2.0, "exp_total": 224.0,
                "home_pts": 111.0, "away_pts": 113.0, "home_poss": 100.0, "away_poss": 100.0,
                "prob_home_ml": 0.40, "prob_away_ml": 0.60,
                "prob_home_spread": 0.55, "prob_away_spread": 0.45,
                "prob_over": 0.42, "prob_under": 0.58,
                "prob_home_tt_over": 0.5, "prob_home_tt_under": 0.5,
                "prob_away_tt_over": 0.52, "prob_away_tt_under": 0.48,
                "spread_line": 4.5, "total_line": 225.5,
                "home_tt_line": 110.5, "away_tt_line": 112.5,
                "odds": {"total:over": 1.91, "total:under": 1.91, "ml:home": 2.62,
                         "ml:away": 1.515, "spread:home": 1.95, "spread:away": 1.87},
                "ev": {},
            })
            monkeypatch.setattr(web_app, "DB_PATH", path)
            games = web_app.get_games_for_date(db, "2026-12-15")
            by_market = {p["market"]: p for p in games[0]["two_picks"]}
            assert by_market["total"]["result_label"] == "Perdido"  # Under 225.5 vs 230 final
            assert by_market["spread"]["result_label"] == "Ganado"  # CLE +4.5 cubre perdiendo por 4
        finally:
            db.close()

    def test_admin_auth_and_no_public_reanalyze_button(self, monkeypatch):
        import web_app

        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        assert "Re-analizar" not in html and "Re-analizar" not in js  # sin botón público
        assert "/api/admin/reanalyze" not in js and "/api/admin/reanalyze" not in html
        monkeypatch.delenv("MAVERICKS_ADMIN_TOKEN", raising=False)
        monkeypatch.delenv("MAVERICKS_SYNC_TOKEN", raising=False)
        ok, code, _reason = web_app._admin_reanalyze_authorized({})
        assert (ok, code) == (False, 403)  # deshabilitado sin token configurado
        monkeypatch.setenv("MAVERICKS_ADMIN_TOKEN", "s3cret-admin")
        ok2, code2, _ = web_app._admin_reanalyze_authorized({"X-Admin-Token": "wrong"})
        assert (ok2, code2) == (False, 401)
        ok3, code3, _ = web_app._admin_reanalyze_authorized({"X-Admin-Token": "s3cret-admin"})
        assert ok3 and code3 == 200

    def test_reanalyze_diff_helper(self):
        import run_engine

        prev = [{"market": "total", "selection": "over", "line": 225.5, "odds": 1.91, "prob": 0.58, "ev_pct": 10.8}]
        new = [{"market": "total", "selection": "over", "line": 225.5, "odds": 1.95, "prob": 0.58, "ev_pct": 10.8}]
        diff = run_engine._reanalyze_diff(prev, new)
        assert diff == [{"market": "total", "selection": "over", "field": "odds", "old": 1.91, "new": 1.95}]

    def test_glass_transparency_and_portal_opacity(self):
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        assert "--glass-bg: rgba(6, 12, 26, 0.24)" in css
        assert "blur(3px) saturate(135%)" not in css
        assert "@keyframes portal-pulse { 0%, 100% { opacity: .78; } 50% { opacity: .9; } }" in css


class TestUiV202ScheduledScoreBadgeCompact:
    def test_scheduled_scores_not_written_by_polling(self):
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        # El polling ya no escribe el 0 de BD en programados.
        assert "g.away_score != null) awayScoreEl.textContent = String(g.away_score)" not in js
        assert "_kindLiveFinal" in js
        assert "g.start_time_label || clockText(g)" in js

    def test_picks_badge_coherent_server_and_js(self):
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        seg = html[html.index('class="expand-btn"'):html.index('class="expand-btn"') + 900]
        assert "Sin picks" in seg and "disabled" in seg
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        assert "${orderedPicks.length} pick" in js  # conteo real mostrado, no "2 picks" fijo

    def test_hidden_panels_respected_and_compact_no_autoexpand(self):
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        assert ".picks-panel[hidden]" in css and ".gc-picks-panel[hidden]" in css
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        assert 'densityState.nhl === "expanded"' in js


class TestUiV2DensityAndStrips:
    def test_date_pills_and_density_toggles_present(self):
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        assert html.count("Ayer") >= 3 and html.count("Mañana") >= 3
        assert html.count("data-density-scope=") >= 4  # nba, nhl, football, live
        assert "Expandido" in html and "Compacto" in html
        for marker in ('id="nhl-matchup-strip"', 'id="nhl-trends"', 'id="nhl-audit-panel"',
                       'id="nba-matchup-strip"', 'id="live-view"'):
            assert marker in html, marker

    def test_density_persistence_and_scorecard_rendering(self):
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        assert "mavericks-density-" in js and "applyDensity" in js and "densityState" in js
        assert "renderNhlStrip" in js and "renderNhlTrends" in js and "renderNhlAuditPanel" in js
        assert "nhl-linescores" in js and "Sede:" in js and "nhl-live-detail" in js
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        for needle in ("--bg-app", ".view-toggle", ".trend-card", ".combo-strip",
                       ".audit-badge", 'body[data-density-live="expanded"]'):
            assert needle in css, needle

    def test_no_duplicate_date_bar_in_nhl(self):
        # La barra global se oculta en vista NHL (regla v1.3.1 se mantiene).
        css = (BASE_DIR / "web" / "style.css").read_text(encoding="utf-8")
        assert "body.view-nhl .date-filter-bar" in css

    def test_dockerignore_includes_logo_assets_and_nhl_slim(self):
        text = (BASE_DIR / ".dockerignore").read_text(encoding="utf-8")
        assert "!nhl_slim.db" in text
        assert "!web/assets/mavericks-logo.png" in text
        assert "!web/assets/favicon.png" in text
