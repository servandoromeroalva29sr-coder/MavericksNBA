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


class TestUiV202ScheduledScoreBadgeCompact:
    def test_scheduled_scores_not_written_by_polling(self):
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        # El polling ya no escribe el 0 de BD en programados.
        assert "g.away_score != null) awayScoreEl.textContent = String(g.away_score)" not in js
        assert "_kindLiveFinal" in js
        assert "stateEl.textContent = g.start_time_label || clockText(g)" in js

    def test_picks_badge_coherent_server_and_js(self):
        html = (BASE_DIR / "web" / "index.html").read_text(encoding="utf-8")
        seg = html[html.index('class="expand-btn"'):html.index('class="expand-btn"') + 600]
        assert "Sin picks" in seg and "disabled" in seg
        js = (BASE_DIR / "web" / "app.js").read_text(encoding="utf-8")
        assert "${twoPicks.length} pick" in js  # conteo real, no "2 picks" fijo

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
