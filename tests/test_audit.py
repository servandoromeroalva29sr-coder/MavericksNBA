"""Tests de auditoría técnica (Fase 1 v2.2.0): coherencia de motores,
redondeo de cuotas, integridad de slims, READ_ONLY y bake diario."""
import importlib.util
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))


def _load_audit():
    spec = importlib.util.spec_from_file_location(
        "audit_mavericks", BASE_DIR / "scripts" / "audit_mavericks.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestAuditScript:
    def test_audit_has_no_failures(self):
        mod = _load_audit()
        checks = mod.run_checks()
        fails = [c for c in checks if c["status"] == "FAIL"]
        assert len(checks) >= 25
        assert fails == [], fails

    def test_audit_covers_all_areas(self):
        mod = _load_audit()
        areas = {c["area"] for c in mod.run_checks()}
        assert {"DB/Slim", "Motor NHL", "Motor Fútbol", "API NBA", "READ_ONLY", "Bake/CI"} <= areas

    def test_odds_rounded_everywhere(self):
        from football_engine import analyze_match
        from nhl_engine import analyze_nhl

        nhl = analyze_nhl({"gp": 30, "goals_for_pg": 3.2, "goals_against_pg": 2.8, "save_pct": 0.91},
                          {"gp": 30, "goals_for_pg": 2.9, "goals_against_pg": 3.1, "save_pct": 0.90},
                          odds={"ml:home": 1.9090909090909092, "total:over": 1.9259259259259258})
        for row in nhl["markets"]:
            if row.get("odds") is not None:
                assert round(float(row["odds"]), 2) == float(row["odds"]), row["key"]
        fb = analyze_match(1.6, 1.1, odds_map={"1": 1.9090909090909092})
        for row in fb["rows"]:
            if row.get("odds") is not None:
                assert round(float(row["odds"]), 2) == float(row["odds"]), row.get("key")

    def test_nhl_probability_coherence(self):
        from nhl_engine import analyze_nhl

        a = analyze_nhl({"gp": 30, "goals_for_pg": 3.6, "goals_against_pg": 2.5, "save_pct": 0.915},
                        {"gp": 30, "goals_for_pg": 2.6, "goals_against_pg": 3.3, "save_pct": 0.89})
        p = a["probabilities"]
        assert abs(p["p_home_reg"] + p["p_draw_reg"] + p["p_away_reg"] - 1.0) < 1e-6
        assert abs(p["p_home_2way"] + p["p_away_2way"] - 1.0) < 1e-6
        assert p["total_60"] <= p["total_full"] + 1e-9
        assert len(a["two_picks"]) <= 2
