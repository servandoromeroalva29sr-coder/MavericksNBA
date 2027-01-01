"""Tests for preparing the evaluated Capacitor web directory."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.prepare_mobile_web import prepare_mobile_web


def test_prepare_mobile_web_renders_template_and_preserves_desktop_source(
    tmp_path: Path,
) -> None:
    source = ROOT / "web"
    original_index = (source / "index.html").read_bytes()
    snapshot = tmp_path / "mobile-snapshot.json"
    snapshot.write_text(
        json.dumps(
            {
                "date": "2027-01-01",
                "nba": {"games": [{"game_id": "test-game"}]},
            }
        ),
        encoding="utf-8",
    )
    output = tmp_path / "capacitor-web"

    index_path = prepare_mobile_web(source, snapshot, output)

    rendered = index_path.read_text(encoding="utf-8")
    assert "{%" not in rendered
    assert "{{" not in rendered
    assert 'id="date-label"' in rendered
    assert ">2027-01-01</button>" in rendered
    assert (output / "assets" / "mobile-snapshot.json").exists()
    assert (source / "index.html").read_bytes() == original_index


def test_prepare_mobile_web_rejects_snapshot_without_date(
    tmp_path: Path,
) -> None:
    snapshot = tmp_path / "mobile-snapshot.json"
    snapshot.write_text(json.dumps({"nba": {"games": []}}), encoding="utf-8")

    with pytest.raises(ValueError, match="Snapshot móvil inválido"):
        prepare_mobile_web(ROOT / "web", snapshot, tmp_path / "capacitor-web")
