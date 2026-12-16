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
