"""Tests Bloque 1 y 2 — MAVERICKS 3.0
Valida: canonicalización equipos, devig, EV, Brier/Murphy.
"""
import sys
from pathlib import Path
import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "scripts"))

from team_canonical import canonicalize_abbr, validate_spread, CANONICAL_TEAMS  # noqa: E402
from calibration_ev import (  # noqa: E402
    devig_multiplicative, devig_power, calc_ev, brier_score,
    murphy_decomposition, audit_calibration,
)


class TestTeamCanonical:
    def test_30_teams(self):
        assert len(CANONICAL_TEAMS) == 30

    def test_canonicalize_espn(self):
        assert canonicalize_abbr("WSH") == "WAS"
        assert canonicalize_abbr("GS") == "GSW"
        assert canonicalize_abbr("UTAH") == "UTA"
        assert canonicalize_abbr("SA") == "SAS"
        assert canonicalize_abbr("NO") == "NOP"
        assert canonicalize_abbr("NY") == "NYK"

    def test_canonicalize_already_canonical(self):
        assert canonicalize_abbr("BOS") == "BOS"
        assert canonicalize_abbr("LAL") == "LAL"

    def test_canonicalize_invalid(self):
        assert canonicalize_abbr("XYZ") is None
        assert canonicalize_abbr("") is None

    def test_validate_spread_home_fav(self):
        r = validate_spread("BOS", "DET", -5.5)
        assert r["valid"] is True
        assert r["home_fav"] is True

    def test_validate_spread_away_fav(self):
        r = validate_spread("BOS", "DET", 5.5)
        assert r["valid"] is True
        assert r["away_fav"] is True

    def test_validate_spread_invalid(self):
        r = validate_spread("XYZ", "DET", -5.5)
        assert r["valid"] is False


class TestDevig:
    def test_multiplicative_balanced(self):
        h, a = devig_multiplicative(1.91, 1.91)
        assert abs(h - 0.5) < 0.01
        assert abs(a - 0.5) < 0.01
        assert abs(h + a - 1.0) < 0.001

    def test_multiplicative_skewed(self):
        h, a = devig_multiplicative(1.50, 2.50)
        assert h > a
        assert abs(h + a - 1.0) < 0.001

    def test_power_balanced(self):
        h, a = devig_power(1.91, 1.91)
        assert abs(h - 0.5) < 0.01
        assert abs(h + a - 1.0) < 0.001

    def test_power_skewed(self):
        h, a = devig_power(1.30, 3.50)
        assert h > a
        assert abs(h + a - 1.0) < 0.001


class TestEV:
    def test_ev_positive(self):
        ev = calc_ev(0.65, 1.91)
        assert ev > 0

    def test_ev_negative(self):
        ev = calc_ev(0.40, 1.91)
        assert ev < 0

    def test_ev_with_push(self):
        ev = calc_ev(0.60, 1.91, push_prob=0.05)
        assert ev is not None

    def test_ev_invalid(self):
        assert calc_ev(0.5, 0.5) == 0.0
        assert calc_ev(None, 1.91) == 0.0


class TestCalibration:
    def test_brier_range(self):
        assert brier_score(1.0, 1) == 0.0
        assert brier_score(0.0, 1) == 1.0
        assert brier_score(0.5, 1) == 0.25

    def test_murphy(self):
        m = murphy_decomposition(0.7, 1)
        assert "brier" in m
        assert "reliability" in m
        assert m["uncertainty"] > 0

    def test_audit_empty(self):
        r = audit_calibration([])
        assert r["n"] == 0

    def test_audit_perfect(self):
        preds = [{"prob": 1.0, "outcome": 1, "market": "ml"}] * 5
        r = audit_calibration(preds)
        assert r["accuracy"] == 1.0
        assert r["brier"] == 0.0


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))