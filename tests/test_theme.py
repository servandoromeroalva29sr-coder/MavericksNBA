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

    def test_dockerignore_includes_logo_assets_and_nhl_slim(self):
        text = (BASE_DIR / ".dockerignore").read_text(encoding="utf-8")
        assert "!nhl_slim.db" in text
        assert "!web/assets/mavericks-logo.png" in text
        assert "!web/assets/favicon.png" in text
