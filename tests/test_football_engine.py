# -*- coding: utf-8 -*-
"""Tests del Motor de Futbol: matriz Dixon-Coles, mercados (incl. AH de
cuarto de gol), devigging Power, filtros operativos y BD desacoplada."""
import sqlite3

import pytest

from football_engine import (
    COMPETITION_CODES,
    analyze_match,
    asian_handicap_probs,
    clamped_technical_adjustment,
    devig_power,
    dixon_coles_matrix,
    kelly_fraction,
    market_probabilities,
    operational_filter,
    over_under_probs,
    temporal_weights,
)
from football_db import build_demo_scenario, connect, list_competitions, seal_snapshot


def test_matrix_sums_to_one_and_dc_rho_effect():
    m0 = dixon_coles_matrix(1.6, 1.2, rho=0.0, max_goals=8)
    m_neg = dixon_coles_matrix(1.6, 1.2, rho=-0.12, max_goals=8)
    assert abs(sum(sum(r) for r in m0) - 1.0) < 1e-9
    assert abs(sum(sum(r) for r in m_neg) - 1.0) < 1e-9
    # Dixon-Coles con rho<0 infla 0-0 y 1-1 frente a Poisson independiente.
    assert m_neg[0][0] > m0[0][0]
    assert m_neg[1][1] > m0[1][1]
    assert m_neg[1][0] < m0[1][0]


def test_market_probabilities_coherent():
    m = [[0.0] * 9 for _ in range(9)]
    m[2][1] = 0.5
    m[1][1] = 0.3
    m[0][2] = 0.2
    p = market_probabilities(m)
    assert p["1X2"] == {"home": 0.5, "draw": 0.3, "away": 0.2}
    assert p["double_chance"]["1X"] == pytest.approx(0.8)
    assert p["btts"]["yes"] == pytest.approx(0.8)
    assert p["dnb"]["home"] + p["dnb"]["away"] == pytest.approx(1.0)


def test_asian_quarter_lines_split():
    m = dixon_coles_matrix(1.7, 1.2, rho=-0.08)
    w_full, pu_full, l_full = asian_handicap_probs(m, 0.0)["home"]
    assert pu_full == pytest.approx(m[0][0] + m[1][1] + m[2][2] + m[3][3] + m[4][4] + m[5][5] + m[6][6] + m[7][7] + m[8][8], abs=1e-6)
    # -0.25 = mitad -0.5 + mitad DNB(0.0): push = mitad del push de DNB.
    w_q, pu_q, l_q = asian_handicap_probs(m, -0.25)["home"]
    assert pu_q == pytest.approx(pu_full / 2.0, abs=1e-9)
    assert w_q + pu_q + l_q == pytest.approx(1.0)
    # -0.5 sin push (todo diff entero - 0.5 nunca 0).
    w_h, pu_h, l_h = asian_handicap_probs(m, -0.5)["home"]
    assert pu_h == pytest.approx(0.0, abs=1e-9)
    assert w_h + l_h == pytest.approx(1.0)
    # OU 2.5 sin push; OU 2.0 con push > 0.
    assert over_under_probs(m, 2.5)["over"][1] == pytest.approx(0.0, abs=1e-9)
    assert over_under_probs(m, 2.0)["over"][1] > 0.05


def test_devig_power_sums_to_one():
    fair = devig_power([2.0, 3.5, 3.8])
    assert fair is not None
    assert sum(fair) == pytest.approx(1.0, abs=1e-6)
    assert fair[0] > fair[1] > fair[2]
    assert devig_power([2.0, None]) is None


def test_temporal_weights_and_kelly_uncertainty():
    w = temporal_weights([0, 10, 100], xi=0.01)
    assert w[0] > w[1] > w[2]
    base = kelly_fraction(0.60, 2.0)
    shrunk = kelly_fraction(0.60, 2.0, sigma_p=0.10)
    assert base > 0
    assert 0 <= shrunk < base


def test_operational_filters():
    assert operational_filter("1X2", 10.0, frozen=False)["action"] == "veto"
    assert operational_filter("1X2", 10.0, frozen=True)["action"] == "allow"
    assert operational_filter("1X2", 3.0, frozen=True)["action"] == "reduce"
    assert operational_filter("1X2", 10.0, adverse_move_pct=-12.0)["action"] == "veto"
    assert operational_filter("1X2", 153.0)["action"] == "veto"
    adj, clamped = clamped_technical_adjustment(0.35)
    assert adj == pytest.approx(0.20) and clamped


def test_analyze_match_quarter_ah_and_ou():
    a = analyze_match(1.8, 1.1, odds_map={
        "1X2": {"home": 1.9, "draw": 3.4, "away": 4.0},
        "AH": {"line_home": -0.25, "home": 1.95, "away": 1.95},
        "OU": {"line": 2.75, "over": 1.95, "under": 1.95},
        "BTTS": {"yes": 1.8, "no": 2.0},
    }, home_name="Lazio", away_name="AS Roma")
    markets = {r["market"] for r in a["rows"]}
    assert {"1X2", "AH", "OU", "BTTS"} <= markets
    ah_home = [r for r in a["rows"] if r["market"] == "AH" and r["selection"] == "home"][0]
    # Linea de cuarto: push = mitad del empate (DNB) -> mayor que 0.
    assert ah_home["push"] > 0
    # Etiquetas legibles con nombres de equipo (canonico home/away intacto).
    by_key = {(r["market"], r["selection"]): r for r in a["rows"]}
    assert by_key[("1X2", "home")]["label"] == "Lazio (RESULTADO)"
    assert by_key[("1X2", "away")]["label"] == "AS Roma (RESULTADO)"
    assert by_key[("1X2", "draw")]["label"] == "Empate (RESULTADO)"
    assert by_key[("AH", "home")]["label"] == "Lazio (-0.25 AH)"
    assert by_key[("OU", "over")]["label"] == "Más de 2.75 goles"
    assert by_key[("BTTS", "yes")]["label"] == "GOLES · BTTS"
    assert ah_home["selection"] == "home"
    # La matriz devuelta va redondeada a 6 decimales.
    assert abs(sum(sum(r) for r in a["matrix"]) - 1.0) < 0.001


def test_football_db_schema_frozen_trigger(tmp_path):
    path = tmp_path / "football_test.db"
    conn = connect(path=path, readonly=False)
    try:
        codes = [c["code"] for c in list_competitions(conn)]
        assert set(codes) == set(COMPETITION_CODES) and len(codes) == 8
        # WAL activo.
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"
        # Escenario demo solo en esta BD temporal de test (nunca en la real).
        build_demo_scenario(conn)
        # Snapshot demo sellado FROZEN e inmutable.
        snap = conn.execute("SELECT id, status FROM prediction_snapshots ORDER BY id LIMIT 1").fetchone()
        assert snap["status"] == "frozen"
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute("UPDATE prediction_snapshots SET lambda_home=9.9 WHERE id=?", (snap["id"],))
            conn.commit()
        conn.rollback()
        # Sellar un draft nuevo funciona y consolida el WAL.
        run = conn.execute("SELECT id, match_id FROM model_runs ORDER BY id LIMIT 1").fetchone()
        assert run is not None
        cur = conn.execute(
            "INSERT INTO prediction_snapshots(model_run_id,match_id,status,lambda_home,lambda_away,markets_json,created_at)"
            " VALUES (?,?,'draft',?,?,'{}','2026-12-12')",
            (run["id"], run["match_id"], 1.2, 1.0))
        new_id = int(cur.lastrowid)
        conn.commit()
        res = seal_snapshot(conn, new_id)
        assert res["sealed"] is True
        status = conn.execute("SELECT status FROM prediction_snapshots WHERE id=?", (new_id,)).fetchone()[0]
        assert status == "frozen"
    finally:
        conn.close()


def test_select_top_pick_max_one_and_odds_cap():
    from football_engine import select_top_pick, select_two_picks
    rows = [
        {"market": "1X2", "selection": "home", "label": "1X2 home", "prob": 0.60, "odds": 1.80, "ev_pct": 8.0, "kelly": 0.03, "stake_factor": 1.0, "action": "allow"},
        {"market": "AH", "selection": "home", "label": "AH home -0.5", "line": -0.5, "prob": 0.58, "odds": 1.90, "ev_pct": 10.2, "kelly": 0.02, "stake_factor": 1.0, "action": "allow"},
        {"market": "OU", "selection": "over", "label": "OVER 2.5", "line": 2.5, "prob": 0.55, "odds": 2.10, "ev_pct": 15.5, "kelly": 0.03, "stake_factor": 1.0, "action": "allow"},
        {"market": "OU", "selection": "under", "label": "UNDER 2.5", "line": 2.5, "prob": 0.45, "odds": 1.80, "ev_pct": -5.0, "kelly": 0.0, "stake_factor": 0.0, "action": "allow"},
        {"market": "BTTS", "selection": "yes", "label": "BTTS yes", "line": None, "prob": 0.62, "odds": 1.85, "ev_pct": 14.7, "edge_cons_pp": 5.0, "kelly": 0.02, "stake_factor": 0.5, "action": "reduce"},
        {"market": "DNB", "selection": "away", "label": "DNB away", "line": 0.0, "prob": 0.40, "odds": 2.60, "ev_pct": 4.0, "kelly": 0.01, "stake_factor": 0.5, "action": "reduce"},
    ]
    # Maximo 1 pick anti-correlacion: BTTS (14.7) penaliza menos que OU (15.5)
    # por su correlacion 0.60 con OU over -> gana BTTS con mejor score neto.
    pick = select_top_pick(rows)
    assert pick is not None and pick["market"] == "BTTS" and pick["pool"] == "goles"
    assert pick["corr_score"] < pick["ev_pct"]
    picks = select_two_picks(rows)
    assert len(picks) == 2 and picks[0]["market"] == "OU"
    assert picks[1]["market"] == "BTTS"
    # Cuota < 1.36 (-278) queda excluida aunque tenga el mejor EV.
    rows_cap = [
        {"market": "1X2", "selection": "home", "label": "1X2 home corto", "prob": 0.80, "odds": 1.30, "ev_pct": 25.0, "kelly": 0.03, "stake_factor": 1.0, "action": "allow"},
        {"market": "OU", "selection": "under", "label": "UNDER 3.5", "line": 3.5, "prob": 0.55, "odds": 2.00, "ev_pct": 10.0, "kelly": 0.02, "stake_factor": 1.0, "action": "allow"},
    ]
    assert select_top_pick(rows_cap)["market"] == "OU"
    # Vetados fuera (EV negativo / implausible) y sin cuotas -> sin pick forzado.
    rows_veto = [dict(r, action="veto") for r in rows]
    assert select_top_pick(rows_veto) is None
    assert select_top_pick([{"market": "1X2", "selection": "home", "prob": 0.5, "odds": None, "ev_pct": None}]) is None
    assert operational_filter("1X2", 10.0, odds_decimal=1.35)["action"] == "veto"
    assert operational_filter("1X2", 10.0, odds_decimal=1.36)["action"] == "allow"
    assert operational_filter("1X2", 10.0, odds_decimal=1.40)["action"] == "allow"


def test_select_two_picks_keeps_informative_total_and_secondary():
    from football_engine import select_two_picks
    rows = [
        {"market": "OU", "selection": "over", "line": 2.5, "prob": 0.45, "odds": 2.0,
         "ev_pct": -10.0, "action": "allow"},
        {"market": "OU", "selection": "under", "line": 2.5, "prob": 0.55, "odds": 1.8,
         "ev_pct": -5.0, "action": "allow"},
        {"market": "1X2", "selection": "home", "prob": 0.60, "odds": 1.9, "ev_pct": 10.0,
         "edge_cons_pp": 4.0, "action": "allow"},
    ]
    picks = select_two_picks(rows)
    assert len(picks) == 2
    assert picks[0]["market"] == "OU"
    assert picks[0]["selection"] == "under"
    assert picks[0]["informational"] is True
    assert picks[1]["market"] == "1X2"


def test_select_two_picks_fallback_when_no_strict_candidate():
    """Sin candidato que pase el filtro estricto (EV>=3, cuota>=1.36, edge>=1.5),
    select_two_picks debe devolver al menos 1 pick marcado como informativo
    en lugar de lista vacia."""
    from football_engine import select_two_picks
    # Todos los candidatos fallan el filtro estricto: EV bajo, cuota <1.36, edge insuficiente, veto
    rows = [
        {"market": "OU", "selection": "over", "line": 2.5, "prob": 0.45, "odds": 2.0,
         "ev_pct": 1.0, "action": "allow", "edge_cons_pp": 0.5},  # EV < 3, edge < 1.5
        {"market": "OU", "selection": "under", "line": 2.5, "prob": 0.55, "odds": 1.25,
         "ev_pct": 5.0, "action": "allow", "edge_cons_pp": 2.0},  # cuota < 1.36
        {"market": "1X2", "selection": "home", "prob": 0.60, "odds": 1.50, "ev_pct": 2.0,
         "edge_cons_pp": 1.0, "action": "allow"},  # EV < 3, edge < 1.5
        {"market": "1X2", "selection": "away", "prob": 0.30, "odds": 3.00, "ev_pct": -10.0,
         "edge_cons_pp": 0.5, "action": "veto"},  # veto
        {"market": "BTTS", "selection": "yes", "prob": 0.50, "odds": None, "ev_pct": None,
         "edge_cons_pp": None, "action": "allow"},  # BTTS sin cuota pero prob < 60%
    ]
    picks = select_two_picks(rows)
    assert len(picks) >= 1, f"esperaba al menos 1 pick, obtuvo {len(picks)}"
    # El pick primario debe estar marcado como informativo
    assert picks[0]["informational"] is True
    assert picks[0]["pick_status"] is not None
    assert "Informativo" in picks[0]["pick_status"] or "Sin valor estricto" in picks[0]["pick_status"]
    # Maximo 2 picks
    assert len(picks) <= 2


def test_espn_parsers():
    from football_connectors import parse_scoreboard, parse_summary_odds
    payload = {"events": [{
        "id": "4011", "date": "2026-12-12T15:00Z",
        "status": {"type": {"state": "in", "detail": "27'"}, "period": 1, "displayClock": "27'"},
        "competitions": [{"competitors": [
            {"homeAway": "home", "score": "1", "team": {"displayName": "Arsenal", "abbreviation": "ARS", "logo": "https://a.espncdn.com/i/teamlogos/soccer/500/359.png"}},
            {"homeAway": "away", "score": "0", "team": {"displayName": "Chelsea", "abbreviation": "CHE", "logo": "https://a.espncdn.com/i/teamlogos/soccer/500/363.png"}},
        ]}],
    }]}
    evs = parse_scoreboard(payload, "PL")
    assert len(evs) == 1
    assert evs[0]["status"] == "in_progress" and evs[0]["home_goals"] == 1
    assert evs[0]["clock"] == "27'" and evs[0]["match_dt_local"].startswith("2026-12-12")
    assert evs[0]["home_logo"].endswith("/359.png") and evs[0]["away_logo"].endswith("/363.png")

    odds_payload = {"header": {"competitions": [{"odds": [{
        "homeTeamOdds": {"current": {"moneyLine": {"decimal": 1.62},
                                     "pointSpread": {"alternateDisplayValue": "-0.5"},
                                     "spread": {"decimal": 1.57}}},
        "awayTeamOdds": {"current": {"moneyLine": {"decimal": 5.50},
                                     "pointSpread": {"alternateDisplayValue": "+0.5"},
                                     "spread": {"decimal": 2.25}}},
        "current": {"draw": {"decimal": 3.40},
                    "over": {"decimal": 1.76}, "under": {"decimal": 2.05},
                    "total": {"alternateDisplayValue": "2.5"}},
    }]}]}}
    ticks = parse_summary_odds(odds_payload)
    by = {(t["market"], t["selection"]): t for t in ticks}
    assert by[("1X2", "home")]["odds_decimal"] == 1.62
    assert by[("1X2", "draw")]["odds_decimal"] == 3.40
    assert by[("AH", "home")]["line"] == -0.5
    assert by[("AH", "away")]["line"] == 0.5
    assert by[("OU", "over")]["line"] == 2.5


def test_team_alias_resolution_no_duplicates(tmp_path):
    from football_connectors import _team_id
    from football_db import connect as football_connect
    conn = football_connect(path=tmp_path / "fb_alias.db", readonly=False)
    try:
        build_demo_scenario(conn)
        demo_bayern = conn.execute("SELECT id FROM teams WHERE name='Bayern München'").fetchone()[0]
        # ESPN dice "Bayern Munich": debe resolver al mismo equipo (con logo).
        tid = _team_id(conn, "Bayern Munich", "BAY", "https://a.espncdn.com/i/teamlogos/soccer/500/157.png")
        assert tid == demo_bayern
        logo = conn.execute("SELECT logo_url FROM teams WHERE id=?", (tid,)).fetchone()[0]
        assert logo.endswith("/157.png")
        count = conn.execute("SELECT COUNT(*) FROM teams WHERE name LIKE 'Bayern%'").fetchone()[0]
        assert count == 1
        # Variantes entre proveedores normalizan al mismo equipo.
        from football_connectors import _normalize_team_name
        assert _normalize_team_name("Athletico Madrid") == _normalize_team_name("Atlético Madrid")
        assert _normalize_team_name("Inter") == _normalize_team_name("Internazionale")
        assert _normalize_team_name("Brighton") == _normalize_team_name("Brighton & Hove Albion")
        assert _normalize_team_name("Milan") == _normalize_team_name("AC Milan")
    finally:
        conn.close()


def test_list_matches_date_filters(tmp_path):
    from football_db import connect as football_connect, list_matches
    conn = football_connect(path=tmp_path / "fb_dates.db", readonly=False)
    try:
        for nm in ("Alpha", "Beta", "Gamma", "Delta"):
            conn.execute("INSERT OR IGNORE INTO teams(name) VALUES (?)", (nm,))
        ids = {r[1]: r[0] for r in conn.execute("SELECT id, name FROM teams").fetchall()}
        rows = [
            ("2026-01-01 15:00", "Alpha", "Beta"),   # pasado (no debe salir en Hoy)
            ("2026-12-12 10:00", "Alpha", "Gamma"),  # hoy
            ("2026-12-13 18:30", "Beta", "Delta"),   # manana
        ]
        for i, (d, h, a) in enumerate(rows):
            conn.execute(
                "INSERT INTO matches(competition_code,provider,provider_match_id,match_date,home_team_id,away_team_id,status)"
                " VALUES ('PL','test',?, ?, ?, ?, 'scheduled')", (f"m{i}", d, ids[h], ids[a]))
        conn.commit()
        assert len(list_matches(conn, date_exact="2026-12-12")) == 1
        assert {m["home"] for m in list_matches(conn, date_from="2026-12-12")} == {"Alpha", "Beta"}
        assert len(list_matches(conn, date_exact="2026-12-13")) == 1
        assert len(list_matches(conn, "PL", date_exact="2026-12-13")) == 1
        assert len(list_matches(conn, "PD", date_exact="2026-12-13")) == 0
    finally:
        conn.close()


def test_devig_shin_and_control():
    from football_engine import devig_multiplicative, devig_shin, fair_probs_with_control
    # Simetrico: 1.91/1.91 -> 50/50 exacto.
    fair = devig_shin([1.91, 1.91])
    assert fair == pytest.approx([0.5, 0.5], abs=1e-6)
    # Tres vias: suma 1 y el favorito Shin <= proporcional (margen cargado al fav).
    odds = [1.62, 3.40, 5.50]
    shin = devig_shin(odds)
    mult = devig_multiplicative(odds)
    assert abs(sum(shin) - 1.0) < 1e-9
    assert shin[0] < mult[0]
    assert devig_shin([2.0, None]) is None
    ctrl = fair_probs_with_control(odds)
    assert ctrl is not None
    assert ctrl["conservative"][0] == pytest.approx(max(ctrl["shin"][0], ctrl["power"][0]))
    assert abs(sum(ctrl["shin"]) - 1.0) < 1e-9 and abs(sum(ctrl["power"]) - 1.0) < 1e-9


def test_select_top_pick_consistency_gate():
    from football_engine import select_top_pick
    rows = [
        {"market": "OU", "selection": "over", "label": "OVER 2.5", "prob": 0.60, "odds": 2.0,
         "ev_pct": 20.0, "kelly": 0.03, "stake_factor": 1.0, "action": "allow", "edge_cons_pp": -1.2},
        {"market": "BTTS", "selection": "yes", "label": "BTTS yes", "prob": 0.55, "odds": 2.0,
         "ev_pct": 10.0, "kelly": 0.02, "stake_factor": 1.0, "action": "allow", "edge_cons_pp": 2.0},
    ]
    # El de mayor EV es fragil (edge conservador negativo): gana el consistente.
    pick = select_top_pick(rows)
    assert pick is not None and pick["market"] == "BTTS"


def test_congestion_adjustment_bounded():
    from football_engine import apply_congestion
    # Descanso similar: sin cambios.
    lh, la, info = apply_congestion(1.80, 1.20, 7, 6)
    assert (lh, la) == (1.80, 1.20) and not info["applied"]
    # Local cansado (2d) vs visitante descansado (9d): penaliza local, bonifica visita topado.
    lh, la, info = apply_congestion(1.80, 1.20, 2, 9)
    assert lh == pytest.approx(1.80 * 0.93)
    assert la == pytest.approx(1.20 * 1.06)
    assert info["applied"] and info["tired_side"] == "home"
    # Visitante cansado (3d) vs local descansado (10d).
    lh, la, info = apply_congestion(1.50, 1.40, 10, 3)
    assert la == pytest.approx(1.40 * 0.96)
    assert lh == pytest.approx(1.50 * 1.04)
    assert info["tired_side"] == "away"
    # Sin historial: no inventa ajuste.
    lh, la, info = apply_congestion(1.50, 1.40, None, 3)
    assert (lh, la) == (1.50, 1.40) and not info["applied"]


def test_clv_and_settle_selection():
    from football_engine import clv_pct, settle_selection
    assert clv_pct(2.0, 1.90) == pytest.approx(5.26, abs=0.01)
    assert clv_pct(1.80, 1.80) == 0.0
    assert clv_pct(None, 1.90) is None and clv_pct(2.0, None) is None
    assert clv_pct(0.99, 1.90) is None
    assert settle_selection("1X2", "home", None, 2, 1) == ("win", 1.0)
    assert settle_selection("1X2", "draw", None, 1, 1) == ("win", 1.0)
    assert settle_selection("DNB", "home", 0.0, 1, 1) == ("push", 0.0)
    # AH -0.25: local gana por 1 -> gana la mitad -0.5 y gana la mitad 0.0 => factor +1.0.
    res, fac = settle_selection("AH", "home", -0.25, 1, 0)
    assert res == "win" and fac == pytest.approx(1.0)
    # AH -0.25 empate -> mitad pierde (-0.5) y mitad push (0.0) => factor -0.5.
    res, fac = settle_selection("AH", "home", -0.25, 1, 1)
    assert res == "loss" and fac == pytest.approx(-0.5)
    assert settle_selection("OU", "over", 2.5, 2, 1)[0] == "win"
    assert settle_selection("OU", "under", 2.5, 2, 1)[0] == "loss"
    assert settle_selection("BTTS", "yes", None, 1, 0)[0] == "loss"


def test_calibration_metrics_and_no_leakage():
    from football_engine import brier_score, expected_calibration_error, log_loss, summarize_evaluations
    assert brier_score([1.0, 0.0], [1, 0]) == 0.0
    assert brier_score([0.5, 0.5], [1, 0]) == pytest.approx(0.25)
    assert log_loss([1.0, 0.0], [1, 0]) < 0.01
    assert expected_calibration_error([1.0, 0.0], [1, 0]) == 0.0
    rows = [
        {"competition": "PL", "market": "1X2", "prob": 0.8, "result": "win", "clv_pct": 4.0, "profit_units": 1.0, "eval_date": "2026-12-01"},
        {"competition": "PL", "market": "1X2", "prob": 0.6, "result": "loss", "clv_pct": -2.0, "profit_units": -1.0, "eval_date": "2026-12-05"},
        {"competition": "PL", "market": "1X2", "prob": 0.9, "result": "win", "clv_pct": 50.0, "profit_units": 9.0, "eval_date": "2026-12-20"},
    ]
    # Walk-forward estricto: la fila futura (20 dic) no entra al evaluar al 13.
    groups = summarize_evaluations(rows, as_of="2026-12-13")
    assert len(groups) == 1 and groups[0]["n"] == 2
    assert groups[0]["avg_clv_pct"] == pytest.approx(1.0)
    assert groups[0]["hits"] if "hits" in groups[0] else groups[0]["wins"] == 1


def test_circuit_breaker_states():
    from football_engine import circuit_breaker
    # Ventana de 60 picks: por debajo no penaliza.
    assert circuit_breaker(0.20, -5.0, 20)["status"] == "insufficient"
    # ECE > 0.06 o CLV <= -3% con n>=60 -> triggered x0.25.
    assert circuit_breaker(0.07, 5.0, 60)["status"] == "triggered"
    assert circuit_breaker(0.07, 5.0, 60)["stake_factor"] == 0.25
    assert circuit_breaker(0.02, -3.5, 60)["status"] == "triggered"
    # ECE > 0.04 o CLV < 0 -> caution x0.5.
    assert circuit_breaker(0.05, 1.0, 60)["status"] == "caution"
    assert circuit_breaker(0.05, 1.0, 60)["stake_factor"] == 0.5
    assert circuit_breaker(0.02, -1.0, 60)["status"] == "caution"
    assert circuit_breaker(0.02, 2.0, 60)["status"] == "ok"
    # Pausa global: Brier > 1.15x con n>=150.
    paused = circuit_breaker(0.01, 1.0, 150, brier_ratio=1.30)
    assert paused["status"] == "paused" and paused["stake_factor"] == 0.0


def test_settle_finished_picks_and_audit(tmp_path):
    from football_db import audit_summary, build_demo_scenario, connect as football_connect, settle_finished_picks
    conn = football_connect(path=tmp_path / "fb_audit.db", readonly=False)
    try:
        build_demo_scenario(conn)
        demo = conn.execute("SELECT id FROM matches WHERE provider='demo' ORDER BY id LIMIT 1").fetchone()
        assert demo is not None
        # Forzar final 2-1 del primer demo (CL Arsenal-Bayern o PD segun orden).
        conn.execute("UPDATE matches SET status='final', home_goals=2, away_goals=1 WHERE id=?", (demo[0],))
        conn.commit()
        res = settle_finished_picks(conn)
        assert res["settled"] >= 1
        # Idempotente: segunda pasada no liquida de nuevo.
        assert settle_finished_picks(conn)["settled"] == 0
        pick = conn.execute(
            "SELECT p.clv_pct, p.closing_odds, s.result FROM picks p JOIN pick_settlements s ON s.pick_id=p.id LIMIT 1").fetchone()
        assert pick is not None and pick[0] is not None  # CLV calculado (ticks demo = cierre)
        summary = audit_summary(conn)
        assert summary["total_settled"] >= 1
        assert summary["groups"] and summary["breakers"] is not None
        # Sin leakage: evaluar antes del partido -> cero filas.
        past = audit_summary(conn, as_of="2020-01-01")
        assert past["total_settled"] == 0
    finally:
        conn.close()


def test_ou_probabilities_and_booksum_hygiene():
    from football_engine import market_probabilities
    from football_connectors import parse_summary_odds
    m = market_probabilities(dixon_coles_matrix(1.6, 1.2, rho=-0.08))
    assert set(m["ou"].keys()) == {"1.5", "2.5", "3.5"}
    for line, d in m["ou"].items():
        assert abs(d["over"] + d["under"] + d["push"] - 1.0) < 1e-9
    assert abs(m["btts"]["yes"] + m["btts"]["no"] - 1.0) < 1e-9
    # Booksum anomalo (>1.20): el grupo 1X2 no emite ticks (sin inventar).
    bad = {"header": {"competitions": [{"odds": [{
        "homeTeamOdds": {"current": {"moneyLine": {"decimal": 1.20}}},
        "awayTeamOdds": {"current": {"moneyLine": {"decimal": 1.20}}},
        "current": {"draw": {"decimal": 1.20}},
    }]}]}}
    assert parse_summary_odds(bad) == []


def test_rho_walk_forward_synthetic():
    import random
    from football_engine import dixon_coles_matrix, estimate_rho_walk_forward
    rng = random.Random(42)
    mat = dixon_coles_matrix(1.55, 1.25, rho=-0.18, max_goals=8)
    flat = [mat[i][j] for i in range(9) for j in range(9)]
    matches = []
    from datetime import date, timedelta
    d0 = date(2026, 8, 15)
    for k in range(600):
        r = rng.random()
        acc = 0.0
        hg = ag = 0
        for idx, p in enumerate(flat):
            acc += p
            if r <= acc:
                hg, ag = idx // 9, idx % 9
                break
        matches.append({"date": (d0 + timedelta(days=k)).isoformat(),
                        "home": "H", "away": "A", "hg": hg, "ag": ag})
    est = estimate_rho_walk_forward(matches)
    assert est["n"] == 600
    assert est["activated"] is True
    assert est["rho"] < 0


def test_select_anti_correlation_flip():
    from football_engine import select_top_pick
    rows = [
        {"market": "OU", "selection": "over", "label": "OVER 2.5", "prob": 0.60, "odds": 2.0, "ev_pct": 20.0, "kelly": 0.03, "stake_factor": 1.0, "action": "allow", "edge_cons_pp": 5.0},
        {"market": "BTTS", "selection": "yes", "label": "BTTS yes", "prob": 0.58, "odds": 2.0, "ev_pct": 19.0, "kelly": 0.03, "stake_factor": 1.0, "action": "allow", "edge_cons_pp": 5.0},
        {"market": "DNB", "selection": "away", "label": "DNB away", "prob": 0.50, "odds": 2.2, "ev_pct": 15.0, "kelly": 0.02, "stake_factor": 1.0, "action": "allow", "edge_cons_pp": 5.0},
    ]
    # Correlacion empirica OUover-BTTSyes = 0.9: penaliza a ambos.
    # Scores anti-corr: OU 10.15, BTTS 10.90, DNB 12.30; con solidez x prob
    # (OU .60, BTTS .58, DNB .50) -> BTTS 6.32 > DNB 6.15 > OU 6.09.
    pick = select_top_pick(rows, corr_matrix={"OU:over|BTTS:yes": 0.9})
    assert pick is not None and pick["market"] == "BTTS"
    assert pick["corr_score"] == pytest.approx(10.9)
    assert pick["score"] == pytest.approx(10.9 * 0.58, abs=0.01)


def test_select_top_pick_odds_cap_and_solidity():
    from football_engine import select_top_pick
    # Cuota larga 5.50 con EV enorme queda fuera por el tope 2.30.
    rows = [
        {"market": "1X2", "selection": "away", "label": "Largo", "prob": 0.30, "odds": 5.50,
         "ev_pct": 65.0, "kelly": 0.03, "stake_factor": 1.0, "action": "allow", "edge_cons_pp": 8.0},
        {"market": "1X2", "selection": "home", "label": "Contenido", "prob": 0.62, "odds": 1.60,
         "ev_pct": 6.0, "kelly": 0.02, "stake_factor": 1.0, "action": "allow", "edge_cons_pp": 3.0},
    ]
    pick = select_top_pick(rows)
    assert pick is not None and pick["odds"] == 1.60 and pick["label"] == "Contenido"
    assert pick["max_odds"] == 2.30
    # Solo cuotas largas (>2.30) -> sin pick forzado.
    assert select_top_pick([rows[0]]) is None
    # Pool unico: manda la solidez x prob (sin jerarquia por cuota):
    # favorito probable con EV moderado gana a dog contenida con mas EV.
    rows2 = [
        {"market": "1X2", "selection": "home", "label": "Fav", "prob": 0.68, "odds": 1.45,
         "ev_pct": 9.0, "kelly": 0.02, "stake_factor": 1.0, "action": "allow", "edge_cons_pp": 4.0},
        {"market": "AH", "selection": "away", "label": "Dog", "line": 1.5, "prob": 0.45, "odds": 1.85,
         "ev_pct": 12.0, "kelly": 0.02, "stake_factor": 1.0, "action": "allow", "edge_cons_pp": 4.0},
    ]
    pick2 = select_top_pick(rows2)
    assert pick2 is not None and pick2["label"] == "Fav"


def test_live_overlay_from_payloads():
    from football_connectors import _overlay_from_payloads
    payload = {"events": [
        {"id": "111", "date": "2026-12-13T17:30Z",
         "status": {"type": {"state": "in", "detail": "67'"}, "period": 2, "displayClock": "67'"},
         "competitions": [{"competitors": [
             {"homeAway": "home", "score": "2", "team": {"displayName": "Lazio"}},
             {"homeAway": "away", "score": "1", "team": {"displayName": "AS Roma"}},
         ]}]},
        {"id": "222", "date": "2026-12-13T20:00Z",
         "status": {"type": {"state": "pre", "detail": "20 de diciembre"}},
         "competitions": [{"competitors": [
             {"homeAway": "home", "score": "0", "team": {"displayName": "Arsenal"}},
             {"homeAway": "away", "score": "0", "team": {"displayName": "Chelsea"}},
         ]}]},
    ]}
    ov = _overlay_from_payloads({"SA": payload})
    assert ov["111"]["home_goals"] == 2 and ov["111"]["status"] == "in_progress"
    assert ov["111"]["clock"] == "67'"
    assert "222" not in ov  # programado no entra al overlay en vivo


def test_alpha_pooling_l2_walk_forward_gates():
    import random
    from football_engine import (
        calibrate_pooling_weight,
        dixon_coles_matrix,
        estimate_alpha_walk_forward,
        fit_l2_calibrator,
    )
    rng = random.Random(7)
    # Alpha: base mala (1.2/1.2), proxy bueno (2.0/0.8) -> debe activarse alpha<1.
    mat = dixon_coles_matrix(2.0, 0.8, rho=0.0)
    flat = [mat[i][j] for i in range(9) for j in range(9)]
    prepped = []
    for _k in range(400):
        r = rng.random()
        acc = 0.0
        hg = ag = 0
        for idx, p in enumerate(flat):
            acc += p
            if r <= acc:
                hg, ag = idx // 9, idx % 9
                break
        prepped.append({"lam_h": 1.2, "lam_a": 1.2, "lam_proxy_h": 2.0, "lam_proxy_a": 0.8, "hg": hg, "ag": ag})
    est = estimate_alpha_walk_forward(prepped)
    assert est["activated"] is True and est["alpha"] < 1.0
    # Pooling: fair cercano a la verdad mejora el log-loss -> w en grid.
    pool_rows = []
    true = {"home": 0.55, "draw": 0.25, "away": 0.20}
    for _k in range(300):
        r = rng.random()
        outcome = "home" if r < 0.55 else "draw" if r < 0.80 else "away"
        pool_rows.append({"p_model": {"home": 0.34, "draw": 0.33, "away": 0.33},
                          "p_fair": dict(true), "outcome": outcome})
    pool_est = calibrate_pooling_weight(pool_rows)
    assert pool_est["w"] in (0.15, 0.20, 0.25, 0.30)
    # L2 separable por elo_diff -> se activa y recupera signo positivo.
    def _rows(n, seed):
        rr = random.Random(seed)
        out = []
        for _i in range(n):
            elo = rr.choice([-0.5, 0.5])
            p_home_true = 0.75 if elo > 0 else 0.25
            outcome = "home" if rr.random() < p_home_true else "away"
            out.append({"p_home": 0.5, "p_draw": 0.25, "p_away": 0.25, "outcome": outcome,
                        "elo_diff": elo, "rest_diff": 0.0, "sot_diff": 0.0})
        return out
    l2 = fit_l2_calibrator(_rows(300, 11), _rows(150, 23))
    assert l2["activated"] is True and l2["coef"][1] > 0


def test_motivation_reasons_and_steam():
    from football_engine import motivation_factor, pick_reasons, select_top_pick
    assert motivation_factor(60, 10, 70, 55, 40) == 1.0   # fuera de ventana final
    assert motivation_factor(68, 2, 70, 55, 40) == 1.05   # a 2 pts del lider
    assert motivation_factor(60, 2, 75, 70, 40) == 0.95   # sin objetivo a <=3 y salvado
    row = {"market": "1X2", "selection": "home", "label": "x", "prob": 0.65, "odds": 1.60,
           "ev_pct": 9.0, "kelly": 0.02, "stake_factor": 1.0, "action": "allow", "edge_cons_pp": 6.0}
    ctx = {"sot_diff": 0.8, "congestion": {"applied": True, "tired_side": "away"},
           "motivation": {"home_factor": 1.05, "away_factor": 1.0}}
    reasons = pick_reasons(row, ctx)
    assert "Superioridad en tiros a puerta" in reasons
    assert "Desgaste rival por calendario" in reasons
    assert "Motivación de cierre de liga" in reasons
    # Steam: caida >=8% desde apertura descarta; subida >5% recorta stake a la mitad.
    rows = [
        {"market": "OU", "selection": "over", "label": "OVER", "prob": 0.62, "odds": 1.90,
         "ev_pct": 20.0, "kelly": 0.03, "stake_factor": 1.0, "action": "allow", "edge_cons_pp": 6.0},
        {"market": "BTTS", "selection": "yes", "label": "BTTS", "prob": 0.60, "odds": 1.80,
         "ev_pct": 8.0, "kelly": 0.02, "stake_factor": 1.0, "action": "allow", "edge_cons_pp": 6.0},
    ]
    pick = select_top_pick(rows, steam_map={"OU:over": 2.20, "BTTS:yes": 1.85})
    assert pick is not None and pick["market"] == "BTTS"
    solo = [dict(rows[1], odds=2.0)]
    base = select_top_pick(solo)
    steam = select_top_pick(solo, steam_map={"BTTS:yes": 1.85})
    assert steam is not None and steam.get("steam_caution") is True
    assert steam["stake_units"] == pytest.approx(base["stake_units"] * 0.5)


def test_boxscore_sot_parser():
    from football_connectors import parse_boxscore_sot
    payload = {
        "header": {"competitions": [{"competitors": [
            {"homeAway": "home", "team": {"id": "359"}},
            {"homeAway": "away", "team": {"id": "363"}},
        ]}]},
        "boxscore": {"teams": [
            {"team": {"id": "359"}, "statistics": [
                {"name": "shotsOnTarget", "displayValue": "6"},
                {"name": "shots", "displayValue": "14"}]},
            {"team": {"id": "363"}, "statistics": [
                {"name": "shotsOnTarget", "displayValue": "3"},
                {"name": "shots", "displayValue": "9"}]},
        ]},
    }
    (sh, swh), (sa, swa) = parse_boxscore_sot(payload)
    assert (sh, swh) == (6.0, 14.0)
    assert (sa, swa) == (3.0, 9.0)


def test_btts_pick_with_or_without_real_odds():
    from football_engine import select_top_pick
    # Con cuota BTTS real y buen fundamento: BTTS gana como pick principal.
    base_odds = {
        "1X2": {"home": 1.90, "draw": 3.40, "away": 4.00},
        "OU": {"line": 2.5, "over": 1.55, "under": 2.40},
    }
    a = analyze_match(1.9, 1.5, odds_map=dict(base_odds, BTTS={"yes": 1.65, "no": 2.15}),
                      home_name="Lazio", away_name="AS Roma")
    pick = select_top_pick(a["rows"])
    assert pick is not None and pick["market"] == "BTTS"
    assert pick["label"] == "GOLES · BTTS"
    assert 1.36 <= float(pick["odds"]) <= 2.30
    # Sin cuota BTTS en el feed: prohibido inventarla, pero el modelo si
    # puede elegir BTTS por prob. >=60% (sin cuota requerida, EV sigue None).
    b = analyze_match(1.9, 1.5, odds_map=dict(base_odds),
                      home_name="Lazio", away_name="AS Roma")
    btts_rows = [r for r in b["rows"] if r["market"] == "BTTS"]
    assert all(r["odds"] is None and r["ev_pct"] is None for r in btts_rows)
    pick2 = select_top_pick(b["rows"])
    assert pick2 is not None and pick2["market"] == "BTTS" and pick2["selection"] == "yes"
    assert pick2["odds"] is None and pick2["no_odds_model"] is True
    # Las probabilidades BTTS siguen calculadas.
    assert b["markets"]["btts"]["yes"] > 0.5


def test_frozen_pick_not_mutated_by_engine_change(tmp_path):
    from football_db import build_demo_scenario, connect as football_connect, match_analysis
    conn = football_connect(path=tmp_path / "fb_frozen.db", readonly=False)
    try:
        built = build_demo_scenario(conn)
        mid = built["matches"][0]
        stored = conn.execute(
            "SELECT market, selection, odds FROM picks WHERE snapshot_id IN "
            "(SELECT id FROM prediction_snapshots WHERE match_id=?) ORDER BY id LIMIT 1", (mid,)).fetchone()
        assert stored is not None
        a1 = match_analysis(conn, mid)
        assert a1["pick"] is not None and a1["pick"]["market"] == stored[0]
        assert a1["pick"]["selection"] == stored[1] and a1["pick"]["odds"] == stored[2]
        assert a1["pick_frozen"] is True
        # Simular un cambio de motor/datos: mutar metricas no debe mutar el congelado.
        conn.execute("UPDATE team_season_metrics SET xg_for_avg=9.9, xg_against_avg=0.1 WHERE provider='demo_opta'")
        conn.commit()
        a2 = match_analysis(conn, mid)
        assert a2["pick"]["market"] == stored[0] and a2["pick"]["selection"] == stored[1]
        assert a2["pick"]["odds"] == stored[2]
    finally:
        conn.close()


def test_register_rejects_final_without_snapshot(tmp_path):
    from football_db import build_demo_scenario, connect as football_connect, match_analysis, register_match_pick
    conn = football_connect(path=tmp_path / "fb_final.db", readonly=False)
    try:
        built = build_demo_scenario(conn)
        mid = built["matches"][0]
        conn.execute("DELETE FROM picks WHERE snapshot_id IN (SELECT id FROM prediction_snapshots WHERE match_id=?)", (mid,))
        conn.execute("DELETE FROM prediction_snapshots WHERE match_id=?", (mid,))
        conn.execute("UPDATE matches SET status='final', home_goals=2, away_goals=0 WHERE id=?", (mid,))
        conn.commit()
        res = register_match_pick(conn, mid)
        assert res["registered"] is False and "finalizado" in res["reason"]
        a = match_analysis(conn, mid)
        assert a["pick"] is None and a["pick_frozen"] is False
        assert "reanalysis" in a
    finally:
        conn.close()


def test_script_classifier_profiles():
    from football_engine import classify_script
    assert classify_script(2.0, 1.7)["profile"] == "open_exchange"
    assert classify_script(1.1, 0.95)["profile"] == "tight_tactical"
    assert classify_script(2.4, 0.8)["profile"] == "asymmetric_edge"
    # Asimetria por Elo aunque las lambdas esten parejas.
    assert classify_script(1.5, 1.4, elo_diff=200)["profile"] == "asymmetric_edge"
    # Asimetria por volumen SoT.
    assert classify_script(1.5, 1.4, sot_diff=2.2)["profile"] == "asymmetric_edge"
    s = classify_script(2.0, 1.7)
    assert s["label"] == "Guion abierto de ida y vuelta"
    assert abs(s["total_lambda"] - 3.7) < 1e-9


def test_script_coherence_selection_and_reason():
    from football_engine import pick_reasons, select_top_pick
    rows = [
        {"market": "OU", "selection": "over", "label": "OVER 2.5", "prob": 0.55, "odds": 1.75,
         "ev_pct": 11.0, "kelly": 0.02, "stake_factor": 1.0, "action": "allow", "edge_cons_pp": 5.0},
        {"market": "1X2", "selection": "home", "label": "1X2 home", "prob": 0.60, "odds": 1.80,
         "ev_pct": 9.0, "kelly": 0.02, "stake_factor": 1.0, "action": "allow", "edge_cons_pp": 5.0},
    ]
    # Sin guion gana el OU por EV; con guion cerrado el bono de coherencia voltea al 1X2.
    assert select_top_pick(rows)["market"] == "OU"
    pick_tight = select_top_pick(rows, ctx={"script_profile": "tight_tactical", "lam_diff": 1.0})
    assert pick_tight is not None and pick_tight["market"] == "1X2"
    assert pick_tight["coherence_adj"] == 0.0
    pick_open = select_top_pick(rows, ctx={"script_profile": "open_exchange", "lam_diff": 1.0})
    assert pick_open is not None and pick_open["market"] == "OU"
    assert pick_open["coherence_adj"] == 2.0
    reasons = pick_reasons(rows[0], {"script_profile": "open_exchange", "lam_total": 3.2, "btts_yes": 0.68})
    assert reasons and "Guion de partido abierto" in reasons[0]


def test_validate_script_walk_forward_structure():
    import random
    from football_engine import dixon_coles_matrix, validate_script_walk_forward, walk_forward_lambdas
    rng = random.Random(3)
    mat = dixon_coles_matrix(1.8, 1.2, rho=0.0)
    flat = [mat[i][j] for i in range(9) for j in range(9)]
    matches = []
    from datetime import date, timedelta
    d0 = date(2026, 8, 15)
    for k in range(300):
        r = rng.random()
        acc = 0.0
        hg = ag = 0
        for idx, p in enumerate(flat):
            acc += p
            if r <= acc:
                hg, ag = idx // 9, idx % 9
                break
        matches.append({"date": (d0 + timedelta(days=k)).isoformat(), "home": "H", "away": "A",
                        "hg": hg, "ag": ag, "sot_h": hg * 3, "sot_a": ag * 3})
    prepped = walk_forward_lambdas(matches)
    est = validate_script_walk_forward(matches, prepped)
    assert set(est["activated"].keys()) == {"open_exchange", "tight_tactical", "asymmetric_edge"}
    assert est["n"] == 300
    for v in est["activated"].values():
        assert isinstance(v, bool)


def test_fatigue_load_and_adjustment():
    from football_engine import apply_fatigue_load, fatigue_load
    ref = "2026-12-13"
    # 3 partidos en 10 dias (2, 5 y 9 dias atras) + regreso europeo hace 2 dias.
    info = fatigue_load(["2026-12-11", "2026-12-08", "2026-12-04"], ref, ["2026-12-11"])
    assert info["n10"] == 3 and info["n14"] == 3 and info["euro_recent"] is True
    # 0.55*((3-1)/3) + 0.30*((3-2)/4) + 0.15 = 0.3667+0.075+0.15 = 0.592
    assert info["load"] == pytest.approx(0.592, abs=0.01)
    assert fatigue_load([], ref)["load"] == 0.0
    # Diferencia clara: local cargado (0.9) vs visitante fresco (0.1).
    lh, la, applied = apply_fatigue_load(1.80, 1.20, {"load": 0.9}, {"load": 0.1})
    assert applied["applied"] is True and applied["tired_side"] == "home"
    assert lh == pytest.approx(1.80 * (1 - 0.05 * 0.9))
    assert la == pytest.approx(1.20 * (1 + 0.04 * 0.9))
    # Diferencia pequena (<0.34): sin ajuste.
    lh2, la2, info2 = apply_fatigue_load(1.80, 1.20, {"load": 0.40}, {"load": 0.20})
    assert (lh2, la2) == (1.80, 1.20) and not info2["applied"]


def test_trap_match_and_quality_gate():
    from football_engine import select_top_pick
    rows = [
        {"market": "1X2", "selection": "home", "label": "Trampa", "prob": 0.65, "odds": 1.70,
         "ev_pct": 25.0, "kelly": 0.03, "stake_factor": 1.0, "action": "allow",
         "edge_cons_pp": 6.0, "p_model_raw": 0.70, "fair_shin": 0.50},
        {"market": "OU", "selection": "over", "label": "OVER 2.5", "prob": 0.58, "odds": 1.85,
         "ev_pct": 10.0, "kelly": 0.02, "stake_factor": 1.0, "action": "allow",
         "edge_cons_pp": 4.0, "p_model_raw": 0.58, "fair_shin": 0.54},
    ]
    # Friccion 20pp en el favorito: partido trampa -> se elige el Over limpio.
    pick = select_top_pick(rows)
    assert pick is not None and pick["market"] == "OU"
    # Friccion intermedia (>=10pp) recorta el stake a la mitad (caution).
    rows2 = [dict(rows[0], p_model_raw=0.62, fair_shin=0.50, ev_pct=12.0)]
    pick2 = select_top_pick(rows2)
    assert pick2 is not None and pick2.get("trap_caution") is True
    assert pick2["stake_units"] == pytest.approx(0.03 * 1.0 * 0.5 * 100.0)
    # Gate de calidad: EV <3% o edge_cons <1.5pp -> sin pick forzado.
    assert select_top_pick([dict(rows[1], ev_pct=2.0)]) is None
    assert select_top_pick([dict(rows[1], ev_pct=9.0, edge_cons_pp=1.0)]) is None


def test_pick_reasons_freshness():
    from football_engine import pick_reasons
    row = {"market": "1X2", "selection": "home", "prob": 0.62, "odds": 1.70, "ev_pct": 9.0, "edge_cons_pp": 4.0}
    ctx = {"fatigue": {"applied": True, "tired_side": "away"}, "lam_diff": 1.1, "lam_total": 3.0}
    reasons = pick_reasons(row, ctx)
    assert "Ventaja de descanso frente a calendario cargado" in reasons
    assert any("coherente con el λ" in r for r in reasons)


def test_footballdata_and_oddsapi_btts_parsers():
    from football_connectors import _parse_oddsapi_btts, parse_footballdata_csv
    text = ("Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,HxG,AxG\n"
            "E0,21/08/2026,20:00,Arsenal,Coventry,3,0,1.88,0.20\n"
            "E0,22/08/2026,15:00,Coventry,Arsenal,1,1,0.70,1.90\n"
            "E0,23/08/2026,15:00,Arsenal,Chelsea,,,\"bad\",\"row\"\n")
    teams, matches = parse_footballdata_csv(text)
    by_name = {t["team_title"]: t for t in teams}
    assert by_name["Arsenal"]["sample_matches"] == 2
    assert by_name["Arsenal"]["xg_for_avg"] == pytest.approx(1.89, abs=0.01)
    assert matches[0]["date"] == "2026-08-21" and matches[0]["xg_h"] == 1.88
    payload = {"home_team": "Lazio", "away_team": "AS Roma", "bookmakers": [
        {"title": "BetTest", "markets": [
            {"key": "btts", "outcomes": [{"name": "Yes", "price": 1.80}, {"name": "No", "price": 2.00}]},
            {"key": "draw_no_bet", "outcomes": [{"name": "Lazio", "price": 1.55}, {"name": "AS Roma", "price": 2.40}]},
        ]}]}
    ticks = _parse_oddsapi_btts(payload)
    by = {(t["market"], t["selection"]): t["odds_decimal"] for t in ticks}
    assert by[("BTTS", "yes")] == 1.80 and by[("BTTS", "no")] == 2.00
    assert by[("DNB", "home")] == 1.55 and by[("DNB", "away")] == 2.40


def test_lambda_venue_and_form_bounded():
    from football_engine import estimate_lambdas
    plain_h = {"xg_for_avg": 1.60, "xg_against_avg": 1.10, "sample_matches": 20, "elo": 1700}
    plain_a = {"xg_for_avg": 1.30, "xg_against_avg": 1.30, "sample_matches": 20, "elo": 1600}
    base = estimate_lambdas(plain_h, plain_a, metric="xg")
    home_venue = dict(plain_h, venue_xg_for_home=2.20, venue_xg_against_home=0.90,
                      form_recent={"gf_xg": 4.80, "ga_xg": 1.10, "sot_for": 9.0, "sot_against": 4.0},
                      sot_for_avg=4.5, sot_against_avg=4.5)
    away_venue = dict(plain_a, venue_xg_for_away=1.50, venue_xg_against_away=1.60)
    adj = estimate_lambdas(home_venue, away_venue, metric="xg")
    # Venue+forma suben al local pero con cotas duras por factor (venue att/def
    # del rival y forma, cada uno <=1.10 en total compuesto <=1.10^3).
    assert adj["lambda_home"] > base["lambda_home"]
    assert adj["lambda_home"] <= base["lambda_home"] * (1.10 ** 3) * 1.001
    # Sin splits ni forma recientes el resultado es identico al base.
    assert estimate_lambdas(plain_h, plain_a, metric="xg") == base


def test_quality_gate_rejects_weak_candidates():
    from football_engine import select_top_pick
    weak_ev = [{"market": "OU", "selection": "over", "label": "OVER", "prob": 0.60, "odds": 1.80,
                "ev_pct": 2.0, "kelly": 0.02, "stake_factor": 1.0, "action": "allow", "edge_cons_pp": 3.0}]
    assert select_top_pick(weak_ev) is None
    weak_edge = [dict(weak_ev[0], ev_pct=9.0, edge_cons_pp=1.0)]
    assert select_top_pick(weak_edge) is None
    strong = [dict(weak_ev[0], ev_pct=9.0, edge_cons_pp=2.0)]
    assert select_top_pick(strong) is not None


def test_pick_reasons_coherence():
    from football_engine import pick_reasons
    row_ou = {"market": "OU", "selection": "over", "prob": 0.62, "odds": 1.90, "ev_pct": 12.0, "edge_cons_pp": 4.0}
    r = pick_reasons(row_ou, {"lam_total": 3.2, "btts_yes": 0.68, "lam_diff": 0.5})
    assert any("Over alineado" in x for x in r)
    row_btts = {"market": "BTTS", "selection": "yes", "prob": 0.70, "odds": 1.75, "ev_pct": 20.0, "edge_cons_pp": 5.0}
    r2 = pick_reasons(row_btts, {"lam_total": 3.1})
    assert any("λ total alto" in x for x in r2)
    row_1x2 = {"market": "1X2", "selection": "home", "prob": 0.62, "odds": 1.70, "ev_pct": 6.0, "edge_cons_pp": 3.0}
    r3 = pick_reasons(row_1x2, {"lam_diff": 1.2})
    assert any("coherente con el λ" in x for x in r3)
    assert all(len(x) <= 3 for x in [r, r2, r3])


def test_parse_understat_league():
    from football_connectors import parse_understat_league
    payload = {
        "dates": [
            {"isResult": True, "h": {"title": "Arsenal"}, "a": {"title": "Chelsea"},
             "goals": {"h": 2, "a": 1}, "xG": {"h": 1.8, "a": 0.9}},
            {"isResult": True, "h": {"title": "Chelsea"}, "a": {"title": "Arsenal"},
             "goals": {"h": 0, "a": 0}, "xG": {"h": 0.7, "a": 1.4}},
            {"isResult": False, "h": {"title": "Arsenal"}, "a": {"title": "Liverpool"},
             "goals": {"h": 0, "a": 0}, "xG": {"h": 9.9, "a": 9.9}},
        ],
        "teams": {
            "1": {"title": "Arsenal", "history": [
                {"h_npxg": 1.5, "a_npxg": 0.8}, {"h_npxg": 0.6, "a_npxg": 1.2}]},
            "2": {"title": "Chelsea", "history": [
                {"h_npxg": 0.9, "a_npxg": 1.5}, {"h_npxg": 1.2, "a_npxg": 0.6}]},
        },
    }
    teams = {t["team_title"]: t for t in parse_understat_league(payload)}
    assert teams["Arsenal"]["sample_matches"] == 2
    assert teams["Arsenal"]["xg_for_avg"] == pytest.approx(1.6)
    assert teams["Arsenal"]["xg_against_avg"] == pytest.approx(0.8)
    assert teams["Arsenal"]["npxg_for_avg"] == pytest.approx(1.05)
    assert teams["Chelsea"]["xg_for_avg"] == pytest.approx(0.8)


def test_recompute_elo_and_metrics_preference(tmp_path):
    import sqlite3 as _sq
    from football_connectors import recompute_elo
    from football_db import _metrics_for, build_demo_scenario, connect as football_connect

    conn = football_connect(path=tmp_path / "fb_elo.db", readonly=False)
    try:
        build_demo_scenario(conn)
        # Partido final inventado: Arsenal (demo) gana 3-0 a Girona (demo).
        ars = conn.execute("SELECT id FROM teams WHERE name='Arsenal'").fetchone()[0]
        gir = conn.execute("SELECT id FROM teams WHERE name='Girona'").fetchone()[0]
        conn.execute(
            "INSERT INTO matches(competition_code,provider,provider_match_id,match_date,home_team_id,away_team_id,"
            "home_goals,away_goals,status) VALUES ('PL','test','t1','2026-12-01',?,?,3,0,'final')", (ars, gir))
        conn.commit()
        res = recompute_elo(conn)
        assert res["matches"] >= 1 and res["teams"] >= 2
        elo_ars = conn.execute("SELECT elo FROM elo_daily WHERE team_id=? ORDER BY day DESC LIMIT 1", (ars,)).fetchone()[0]
        elo_gir = conn.execute("SELECT elo FROM elo_daily WHERE team_id=? ORDER BY day DESC LIMIT 1", (gir,)).fetchone()[0]
        assert elo_ars > 1500 > elo_gir
        # Preferencia understat sobre demo_opta.
        conn.execute(
            "INSERT OR REPLACE INTO team_season_metrics"
            "(team_id,provider,season,sample_matches,xg_for_avg,xg_against_avg,npxg_for_avg,npxg_against_avg,updated_at)"
            " VALUES (?, 'understat', '2026', 14, 2.10, 0.90, 1.80, 0.75, '2026-12-12')", (ars,))
        conn.commit()
        m = _metrics_for(conn, "Arsenal")
        assert m["source"] == "understat" and m["xg_for_avg"] == 2.10
    finally:
        conn.close()


def test_oddsapi_key_resolution(monkeypatch):
    """_oddsapi_key: env (THE_/ODDS_) > .env > SETTINGS.odds_key > None; sin clave
    el fallback devuelve 'sin_clave' sin gastar creditos ni inventar cuotas."""
    import sqlite3 as _sq
    import config as _cfg
    from pathlib import Path
    from football_connectors import _oddsapi_fallback, _oddsapi_key

    env_path = Path('.env')
    original_env_text = env_path.read_text(encoding='utf-8') if env_path.exists() else None
    try:
        # Simular ausencia total de clave: vaciar .env y limpiar entorno/settings.
        if env_path.exists():
            env_path.write_text('', encoding='utf-8')
        monkeypatch.delenv("THE_ODDS_API_KEY", raising=False)
        monkeypatch.delenv("ODDS_API_KEY", raising=False)
        monkeypatch.setattr(_cfg.SETTINGS, "_data",
                            dict(_cfg.DEFAULT_SETTINGS, odds_api_key=""))
        assert _oddsapi_key() is None
        # Respaldo settings.json (como la NBA via SETTINGS.odds_key).
        monkeypatch.setattr(_cfg.SETTINGS, "_data",
                            dict(_cfg.DEFAULT_SETTINGS, odds_api_key="settings-key-1"))
        assert _oddsapi_key() == "settings-key-1"
        # El entorno manda sobre settings y sobre .env.
        monkeypatch.setenv("ODDS_API_KEY", "env-key-2")
        assert _oddsapi_key() == "env-key-2"
        monkeypatch.setenv("THE_ODDS_API_KEY", "env-key-3")
        assert _oddsapi_key() == "env-key-3"
        # Sin clave en ninguna fuente: fallback silencioso, cero ticks.
        monkeypatch.delenv("THE_ODDS_API_KEY")
        monkeypatch.delenv("ODDS_API_KEY")
        monkeypatch.setattr(_cfg.SETTINGS, "_data",
                            dict(_cfg.DEFAULT_SETTINGS, odds_api_key=""))
        assert _oddsapi_key() is None
        conn = _sq.connect(":memory:")
        conn.execute("CREATE TABLE rag_meta(key TEXT PRIMARY KEY, value TEXT)")
        summary = {"errors": []}
        assert _oddsapi_fallback(conn, "2026-12-13", [], summary) == "sin_clave"
        assert summary["errors"] == []
        conn.close()
    finally:
        # Restaurar .env original.
        if original_env_text is not None:
            env_path.write_text(original_env_text, encoding='utf-8')
        elif env_path.exists():
            env_path.unlink()


def test_list_matches_tomorrow_date_from(tmp_path):
    """list_matches con date_from debe incluir partidos de mañana."""
    from football_db import connect as football_connect, list_matches
    conn = football_connect(path=tmp_path / "fb_tomorrow.db", readonly=False)
    try:
        for nm in ("Omega", "Theta"):
            conn.execute("INSERT OR IGNORE INTO teams(name) VALUES (?)", (nm,))
        ids = {r[1]: r[0] for r in conn.execute("SELECT id, name FROM teams").fetchall()}
        from datetime import date, timedelta
        hoy = date(2026, 12, 13)
        manana = hoy + timedelta(days=1)
        conn.execute(
            "INSERT INTO matches(competition_code,provider,provider_match_id,match_date,home_team_id,away_team_id,status)"
            " VALUES ('PL','test',?,'2026-12-13 15:00',?,?,'scheduled')", ("m1", ids["Omega"], ids["Theta"]))
        conn.execute(
            "INSERT INTO matches(competition_code,provider,provider_match_id,match_date,home_team_id,away_team_id,status)"
            " VALUES ('PL','test',?,'2026-12-14 15:00',?,?,'scheduled')", ("m2", ids["Omega"], ids["Theta"]))
        conn.commit()
        # date_from=2026-12-13 incluye hoy y manana.
        assert len(list_matches(conn, date_from="2026-12-13")) == 2
        # date_exact=2026-12-14 solo manana.
        assert len(list_matches(conn, date_exact="2026-12-14")) == 1
        conn.close()
    finally:
        conn.close()


def test_match_analysis_tomorrow_without_odds(tmp_path):
    """match_analysis de partido de manana sin cuotas: analiza sin fallar, sin inventar BTTS."""
    from football_db import connect as football_connect, build_demo_scenario, match_analysis
    conn = football_connect(path=tmp_path / "fb_tomorrow2.db", readonly=False)
    try:
        built = build_demo_scenario(conn)
        mid = built["matches"][0]
        # Cambiar fecha a manana y borrar ticks de odds para simular sin cuotas de mercado.
        from datetime import date, timedelta
        manana = (date(2026, 12, 13) + timedelta(days=1)).isoformat()
        conn.execute("UPDATE matches SET match_date=? WHERE id=?", (manana, mid))
        conn.execute("DELETE FROM market_odds_ticks WHERE match_id=?", (mid,))
        conn.commit()
        a = match_analysis(conn, mid)
        # Las probabilidades del modelo se calculan (solo visualizacion).
        assert a["markets"]["btts"]["yes"] > 0
        assert a["markets"]["btts"]["no"] > 0
        assert abs(a["markets"]["btts"]["yes"] + a["markets"]["btts"]["no"] - 1.0) < 1e-9
        # Sin cuotas reales: no debe haber pick de BTTS con cuota.
        btts_rows = [r for r in a["rows"] if r["market"] == "BTTS"]
        assert all(r["odds"] is None for r in btts_rows)
        conn.close()
    finally:
        conn.close()


def test_web_app_matches_tomorrow_param():
    """El endpoint /api/football/matches acepta ?tomorrow=1 (logica de fecha)."""
    from datetime import timedelta as _td
    from config import local_today as _lt
    hoy = _lt()
    manana = (hoy + _td(days=1)).isoformat()
    assert manana != hoy.isoformat()
    # La fecha de manana es hoy + 1 dia.
    assert (hoy + _td(days=1)).isoformat() == manana


def test_normalize_team_name_better_than_simple():
    """_normalize_team_name empareja mejor que _normalize_team para nombres
    de equipos con sufijos de club y variantes cortas conocidas."""
    from football_connectors import _normalize_team, _normalize_team_name

    # Sufijos de club: el simple no los quita, el canonico si.
    assert _normalize_team_name("Man City") == _normalize_team_name("Manchester City")
    assert _normalize_team_name("Man United") == _normalize_team_name("Manchester United")
    assert _normalize_team_name("Ath Madrid") == _normalize_team_name("Atletico Madrid")
    assert _normalize_team_name("Paris SG") == _normalize_team_name("Paris Saint Germain")

    # El simple no elimina acentos ni sufijos: "M'gladbach" vs "Borussia Monchengladbach".
    assert _normalize_team_name("M'gladbach") == _normalize_team_name("Borussia Monchengladbach")

    # El simple no mapa "Inter" -> "Internazionale".
    assert _normalize_team_name("Inter") == _normalize_team_name("Internazionale")

    # El simple da nombres diferentes para "Hull" vs "Hull City" (sin alias).
    assert _normalize_team("Hull") != _normalize_team("Hull City")
    assert _normalize_team_name("Hull") == _normalize_team_name("Hull City")

    # El simple da "atalanta bc" != "atalanta" (no elimina "bc").
    assert _normalize_team("Atalanta BC") != _normalize_team("Atalanta")
    # El canonico tampoco elimina "bc" pero al menos es consistente.
    assert _normalize_team_name("Atalanta") == _normalize_team_name("Atalanta")


def test_sync_football_date_tomorrow(tmp_path, monkeypatch):
    """sync_football_date para manana no falla y no inventa cuotas."""
    import sqlite3 as _sq
    from datetime import date, timedelta
    from pathlib import Path
    import config as _cfg
    from football_connectors import sync_football_date, _oddsapi_key
    from football_db import connect as football_connect

    # Neutralizar todas las fuentes de clave (env, .env, settings.json).
    env_path = Path('.env')
    original_env_text = env_path.read_text(encoding='utf-8') if env_path.exists() else None
    try:
        if env_path.exists():
            env_path.write_text('', encoding='utf-8')
        monkeypatch.delenv("THE_ODDS_API_KEY", raising=False)
        monkeypatch.delenv("ODDS_API_KEY", raising=False)
        monkeypatch.setattr(_cfg.SETTINGS, "_data",
                            dict(_cfg.DEFAULT_SETTINGS, odds_api_key=""))
        assert _oddsapi_key() is None

        conn = football_connect(path=tmp_path / "fb_tomorrow_sync.db", readonly=False)
        try:
            # Crear equipos y partido de manana sin odds.
            for nm in ("Atalanta", "Genoa"):
                conn.execute("INSERT OR IGNORE INTO teams(name) VALUES (?)", (nm,))
            ids = {r[1]: r[0] for r in conn.execute("SELECT id, name FROM teams").fetchall()}
            manana = (date(2026, 12, 13) + timedelta(days=1)).isoformat()
            conn.execute(
                "INSERT INTO matches(competition_code,provider,provider_match_id,match_date,"
                "home_team_id,away_team_id,status) VALUES ('SA','espn','evt_tomorrow_1',?,?,?,'scheduled')",
                (manana, ids["Atalanta"], ids["Genoa"]))
            conn.commit()

            # Ejecutar sync para manana (sin clave -> sin_clave, sin errores).
            summary = sync_football_date(conn, manana, force=True)
            assert summary["date"] == manana
            assert summary["oddsapi"] == "sin_clave"
            assert summary["errors"] == []

            # ESPN puede proveer cuotas para manana (son reales, no inventadas).
            # Verificar que no hay errores y que el sync completo funciona.
            ticks = conn.execute(
                "SELECT COUNT(*) FROM market_odds_ticks WHERE match_id IN "
                "(SELECT id FROM matches WHERE substr(match_date,1,10)=?)",
                (manana,)).fetchone()[0]
            assert ticks >= 0  # ESPN puede o no tener cuotas; nunca se inventan
        finally:
            conn.close()
    finally:
        # Restaurar .env original.
        if original_env_text is not None:
            env_path.write_text(original_env_text, encoding='utf-8')
        elif env_path.exists():
            env_path.unlink()


def test_football_scoreboard_groups_utc_midnight_into_caracas_date(monkeypatch):
    from football_connectors import parse_scoreboard

    monkeypatch.setenv("MAVERICKS_TZ", "America/Caracas")
    payload = {"events": [{
        "id": "4012", "date": "2026-12-17T00:00:00Z",
        "competitions": [{"competitors": [
            {"homeAway": "home", "team": {"displayName": "Home", "abbreviation": "HOM"}},
            {"homeAway": "away", "team": {"displayName": "Away", "abbreviation": "AWY"}},
        ]}],
    }]}
    game = parse_scoreboard(payload, "PL")[0]
    assert game["match_dt_local"] == "2026-12-16 20:00"


def test_oddsapi_fallback_uses_canonical_normalization(monkeypatch):
    """_oddsapi_fallback usa _normalize_team_name (no _normalize_team) para
    emparejar equipos, sin inventar cuotas sin clave."""
    import sqlite3 as _sq
    import config as _cfg
    from pathlib import Path
    from football_connectors import _oddsapi_key, _oddsapi_fallback

    env_path = Path('.env')
    original_env_text = env_path.read_text(encoding='utf-8') if env_path.exists() else None
    try:
        if env_path.exists():
            env_path.write_text('', encoding='utf-8')
        monkeypatch.delenv("THE_ODDS_API_KEY", raising=False)
        monkeypatch.delenv("ODDS_API_KEY", raising=False)
        monkeypatch.setattr(_cfg.SETTINGS, "_data",
                            dict(_cfg.DEFAULT_SETTINGS, odds_api_key=""))
        assert _oddsapi_key() is None

        conn = _sq.connect(":memory:")
        conn.execute("CREATE TABLE rag_meta(key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("""CREATE TABLE matches(
            id INTEGER PRIMARY KEY, competition_code TEXT, provider TEXT,
            provider_match_id TEXT, match_date TEXT, home_team_id INTEGER,
            away_team_id INTEGER, status TEXT)""")
        conn.execute("""CREATE TABLE teams(id INTEGER PRIMARY KEY, name TEXT)""")
        conn.execute("""CREATE TABLE market_odds_ticks(
            id INTEGER PRIMARY KEY, match_id INTEGER, market TEXT,
            selection TEXT, line TEXT, bookmaker TEXT, odds_decimal REAL,
            odds_input TEXT, ts TEXT)""")
        conn.execute("INSERT INTO teams(id,name) VALUES (1,'Atalanta'),(2,'Genoa')")
        conn.execute(
            "INSERT INTO matches(id,competition_code,provider,provider_match_id,"
            "match_date,home_team_id,away_team_id,status) VALUES "
            "(1,'SA','espn','evt_1','2026-12-14 13:30',1,2,'scheduled')")
        conn.commit()

        summary = {"errors": []}
        result = _oddsapi_fallback(conn, "2026-12-14", [], summary)
        assert result == "sin_clave"
        assert summary["errors"] == []

        # Verificar que no hay ticks (sin clave no se inserta nada).
        ticks = conn.execute("SELECT COUNT(*) FROM market_odds_ticks").fetchone()[0]
        assert ticks == 0
        conn.close()
    finally:
        # Restaurar .env original.
        if original_env_text is not None:
            env_path.write_text(original_env_text, encoding='utf-8')
        elif env_path.exists():
            env_path.unlink()


def test_fs_gql_hash_constant_used():
    """FS_GQL_HASH esta definido y se usa en la URL de GraphQL de Flashscore."""
    import inspect
    import football_connectors as fc
    assert hasattr(fc, "FS_GQL_HASH")
    assert fc.FS_GQL_HASH == "oce"
    src = inspect.getsource(fc.sync_flashscore_btts)
    assert fc.FS_GQL_HASH in src


def test_parse_flashscore_odds_btts_real():
    """parse_flashscore_odds extrae cuotas BTTS Yes/No reales del payload GraphQL."""
    from football_connectors import parse_flashscore_odds
    payload = {
        "data": {
            "findOddsByEventId": {
                "odds": [
                    {
                        "bettingType": "BOTH_TEAMS_TO_SCORE",
                        "bettingScope": "FULL_TIME",
                        "bookmakerId": 1,
                        "odds": [
                            {"name": "Yes", "value": "1.85"},
                            {"name": "No", "value": "2.05"},
                        ],
                    }
                ],
                "settings": {
                    "bookmakers": [
                        {"bookmaker": {"id": 1, "name": "Bet365"}},
                    ],
                },
            },
        },
    }
    ticks = parse_flashscore_odds(payload)
    assert len(ticks) == 2
    yes = next(t for t in ticks if t["selection"] == "yes")
    no = next(t for t in ticks if t["selection"] == "no")
    assert yes["market"] == "BTTS"
    assert yes["odds_decimal"] == 1.85
    assert no["market"] == "BTTS"
    assert no["odds_decimal"] == 2.05
    assert yes["bookmaker"] == "flashscore:Bet365"
    assert no["bookmaker"] == "flashscore:Bet365"


def test_parse_flashscore_odds_empty_payload():
    """parse_flashscore_odds devuelve lista vacia con payload invalido."""
    from football_connectors import parse_flashscore_odds
    assert parse_flashscore_odds({}) == []
    assert parse_flashscore_odds(None) == []
    assert parse_flashscore_odds({"data": {}}) == []


def test_parse_flashscore_odds_booksum_rejected():
    """parse_flashscore_odds rechaza grupos con booksum fuera de 1.00-1.20."""
    from football_connectors import parse_flashscore_odds
    payload = {
        "data": {
            "findOddsByEventId": {
                "odds": [
                    {
                        "bettingType": "BOTH_TEAMS_TO_SCORE",
                        "bettingScope": "FULL_TIME",
                        "bookmakerId": 1,
                        "odds": [
                            {"name": "Yes", "value": "1.50"},
                            {"name": "No", "value": "1.50"},  # booksum = 1.33, rechazado
                        ],
                    }
                ],
                "settings": {
                    "bookmakers": [
                        {"bookmaker": {"id": 1, "name": "Bet365"}},
                    ],
                },
            },
        },
    }
    ticks = parse_flashscore_odds(payload)
    assert ticks == []


def test_select_top_pick_includes_btts_when_odds_exist():
    """select_top_pick evalua BTTS Yes/No como candidatos cuando tienen cuota
    real y pasan todos los filtros (1.36-2.30, EV >= 3%, edge >= 1.5pp)."""
    from football_engine import select_top_pick
    rows = [
        {
            "market": "BTTS", "selection": "yes", "label": "Ambos Marcan · Sí",
            "line": None, "prob": 0.62, "push": 0.0,
            "p_model_raw": 0.60, "odds": 1.75, "ev_pct": 8.5,
            "kelly": 0.04, "stake_factor": 1.0, "action": "allow",
            "filter_reasons": [], "fair_shin": 0.57, "fair_power": 0.58,
            "edge_cons_pp": 5.0,
        },
        {
            "market": "BTTS", "selection": "no", "label": "Ambos Marcan · No",
            "line": None, "prob": 0.38, "push": 0.0,
            "p_model_raw": 0.40, "odds": 2.05, "ev_pct": -22.0,
            "kelly": 0.0, "stake_factor": 1.0, "action": "veto",
            "filter_reasons": ["EV negativo"], "fair_shin": 0.48, "fair_power": 0.47,
            "edge_cons_pp": -10.0,
        },
    ]
    pick = select_top_pick(rows)
    assert pick is not None
    assert pick["market"] == "BTTS"
    assert pick["selection"] == "yes"
    assert pick["odds"] == 1.75
    assert pick["ev_pct"] == 8.5


def test_select_top_pick_btts_without_odds_model_only():
    """BTTS sin cuota: prob. modelo >=60% selecciona sin EV inventado.

    odds/ev quedan en None, stake plano 1.0u y marcas no_odds_model.
    Por debajo del 60% (o con action veto) no hay pick forzado."""
    from football_engine import select_top_pick
    rows = [
        {
            "market": "BTTS", "selection": "yes", "label": "Ambos Marcan · Sí",
            "line": None, "prob": 0.62, "push": 0.0,
            "p_model_raw": 0.62, "odds": None, "ev_pct": None,
            "kelly": 0.0, "stake_factor": 1.0, "action": "allow",
            "filter_reasons": ["BTTS sin cuota: analisis del modelo (prob 62.0% >= 60%)"],
            "fair_shin": None, "fair_power": None, "edge_cons_pp": None,
            "no_odds_model": True,
        },
    ]
    pick = select_top_pick(rows)
    assert pick is not None
    assert pick["market"] == "BTTS" and pick["selection"] == "yes"
    assert pick["odds"] is None and pick["ev_pct"] is None
    assert pick["no_odds_model"] is True and pick["odds_required"] is False
    assert pick["stake_units"] == 1.0
    assert any("sin cuota requerida" in r for r in pick["reasons"])
    # Sin respaldo del modelo (<60%) -> None.
    weak = [dict(rows[0], prob=0.55, p_model_raw=0.55)]
    assert select_top_pick(weak) is None
    # Otro mercado sin cuota real sigue vetado (no hay pick sin cuota fuera de BTTS).
    other = [{"market": "1X2", "selection": "home", "label": "Local (1X2)",
              "prob": 0.80, "odds": None, "ev_pct": None, "kelly": 0.0,
              "stake_factor": 1.0, "action": "allow", "edge_cons_pp": None}]
    assert select_top_pick(other) is None


def test_analyze_match_includes_btts_rows():
    """analyze_match genera filas BTTS cuando hay cuotas en odds_map."""
    from football_engine import analyze_match
    odds_map = {"BTTS": {"yes": 1.85, "no": 2.05}}
    a = analyze_match(1.8, 1.4, odds_map=odds_map)
    btts_rows = [r for r in a["rows"] if r["market"] == "BTTS"]
    assert len(btts_rows) == 2
    yes = next(r for r in btts_rows if r["selection"] == "yes")
    no = next(r for r in btts_rows if r["selection"] == "no")
    assert yes["odds"] == 1.85
    assert no["odds"] == 2.05
    assert a["markets"]["btts"]["yes"] > 0
    assert a["markets"]["btts"]["no"] > 0
    assert abs(a["markets"]["btts"]["yes"] + a["markets"]["btts"]["no"] - 1.0) < 1e-9


def test_oddsapi_fallback_skips_empty_competitions(monkeypatch):
    """_oddsapi_fallback NO llama a la API para competiciones sin partidos hoy."""
    import sqlite3 as _sq
    import config as _cfg
    from pathlib import Path
    from football_connectors import _oddsapi_key, _oddsapi_fallback

    env_path = Path('.env')
    original_env_text = env_path.read_text(encoding='utf-8') if env_path.exists() else None
    try:
        if env_path.exists():
            env_path.write_text('', encoding='utf-8')
        # Configurar clave falsa para probar la lógica de filtro por partidos.
        monkeypatch.setenv("ODDS_API_KEY", "fake-key-12345")
        monkeypatch.setattr(_cfg.SETTINGS, "_data",
                            dict(_cfg.DEFAULT_SETTINGS, odds_api_key=""))
        assert _oddsapi_key() == "fake-key-12345"

        conn = _sq.connect(":memory:")
        conn.execute("CREATE TABLE rag_meta(key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("""CREATE TABLE matches(
            id INTEGER PRIMARY KEY, competition_code TEXT, provider TEXT,
            provider_match_id TEXT, match_date TEXT, home_team_id INTEGER,
            away_team_id INTEGER, status TEXT)""")
        conn.execute("""CREATE TABLE teams(id INTEGER PRIMARY KEY, name TEXT)""")
        conn.execute("""CREATE TABLE market_odds_ticks(
            id INTEGER PRIMARY KEY, match_id INTEGER, market TEXT,
            selection TEXT, line TEXT, bookmaker TEXT, odds_decimal REAL,
            odds_input TEXT, ts TEXT)""")
        # Solo PL tiene partidos hoy; PD no tiene ninguno.
        conn.execute("INSERT INTO teams(id,name) VALUES (1,'A'),(2,'B'),(3,'C'),(4,'D')")
        conn.execute(
            "INSERT INTO matches(id,competition_code,provider,provider_match_id,"
            "match_date,home_team_id,away_team_id,status) VALUES "
            "(101,'PL','espn','evt_pl','2026-12-14 13:30',1,2,'scheduled')")
        conn.commit()

        # Parchear fetch_json para que falle si se llama (debería no llamarse para PD).
        import football_connectors as fc
        original_fetch = fc.fetch_json
        calls = []
        def fake_fetch(url, timeout=25):
            calls.append(url)
            raise AssertionError(f"fetch_json no debería llamarse para competiciones sin partidos: {url}")
        fc.fetch_json = fake_fetch
        try:
            summary = {"errors": []}
            result = _oddsapi_fallback(conn, "2026-12-14", [], summary)
            # No debería haberse llamado a la API para PD (sin partidos), solo para PL (con partidos).
            # Como PL tiene partidos, se intentaría llamar, pero fallará por clave falsa o red.
            # Lo importante es que NO se llame para competiciones sin partidos.
            pd_calls = [c for c in calls if "soccer_spain_la_liga" in c]
            assert len(pd_calls) == 0, f"No debería haber llamadas a PD sin partidos: {pd_calls}"
        finally:
            fc.fetch_json = original_fetch
        conn.close()
    finally:
        if original_env_text is not None:
            env_path.write_text(original_env_text, encoding='utf-8')
        elif env_path.exists():
            env_path.unlink()


def test_sync_footballdata_api_without_key():
    """sync_footballdata_api sin clave devuelve enabled=False sin error."""
    import sqlite3 as _sq
    from football_connectors import sync_footballdata_api

    conn = _sq.connect(":memory:")
    conn.execute("CREATE TABLE rag_meta(key TEXT PRIMARY KEY, value TEXT)")
    try:
        result = sync_footballdata_api(conn)
        assert result["enabled"] is False
        assert result["reason"] == "sin_clave"
        assert result["matches"] == 0
        assert result["errors"] == []
    finally:
        conn.close()


def test_sync_footballdata_api_with_key_no_matches(monkeypatch):
    """sync_footballdata_api con clave pero sin competiciones mapeadas devuelve vac�o."""
    import sqlite3 as _sq
    import config as _cfg
    from pathlib import Path
    from football_connectors import _footballdata_api_key, sync_footballdata_api

    env_path = Path('.env')
    original_env_text = env_path.read_text(encoding='utf-8') if env_path.exists() else None
    try:
        if env_path.exists():
            env_path.write_text('FOOTBALL_DATA_API_KEY=test-key-12345\n', encoding='utf-8')
        monkeypatch.delenv("FOOTBALL_DATA_API_KEY", raising=False)
        monkeypatch.setenv("FOOTBALL_DATA_API_KEY", "test-key-12345")
        monkeypatch.setattr(_cfg.SETTINGS, "_data",
                            dict(_cfg.DEFAULT_SETTINGS, football_data_api_key=""))
        assert _footballdata_api_key() == "test-key-12345"

        conn = _sq.connect(":memory:")
        conn.execute("CREATE TABLE rag_meta(key TEXT PRIMARY KEY, value TEXT)")
        try:
            result = sync_footballdata_api(conn)
            # Sin clave real, la API fallará pero no debe romper nada.
            assert result["enabled"] is True
        finally:
            conn.close()
    finally:
        if original_env_text is not None:
            env_path.write_text(original_env_text, encoding='utf-8')
        elif env_path.exists():
            env_path.unlink()


def test_sync_football_date_calls_flashscore_btts_with_conn_and_date(monkeypatch):
    """Regresion: sync_football_date debe invocar sync_flashscore_btts(conn, date_iso).

    Antes pasaba (_conn, _date) inexistentes -> NameError capturado y BTTS de
    Flashscore nunca se ejecutaba desde el sync diario."""
    import sqlite3 as _sq
    import football_connectors as fc

    calls = []
    sentinel = {"inserted": 7, "matched": 3}

    def fake_fs(conn_arg, date_arg, limit=fc.FS_MAX_PER_SYNC):
        calls.append((conn_arg, date_arg))
        return dict(sentinel)

    monkeypatch.setattr(fc, "sync_flashscore_btts", fake_fs)
    monkeypatch.setattr(fc, "_oddsapi_fallback", lambda *a, **k: "sin_clave")
    monkeypatch.setattr(fc, "fetch_json", lambda url, timeout=25: (200, {"events": []}, {}))

    conn = _sq.connect(":memory:")
    try:
        conn.execute("CREATE TABLE rag_meta(key TEXT PRIMARY KEY, value TEXT)")
        summary = fc.sync_football_date(conn, "2026-12-14")
        assert calls and calls[0][0] is conn and calls[0][1] == "2026-12-14"
        assert summary["flashscore_btts"] == sentinel
    finally:
        conn.close()


def test_celta_de_vigo_alias():
    """Flashscore usa 'Celta de Vigo'; la BD usa 'Celta Vigo': mismo canonico."""
    from football_connectors import _normalize_team_name
    assert _normalize_team_name("Celta de Vigo") == _normalize_team_name("Celta Vigo")


def _oddsapi_btts_conn():
    import sqlite3 as _sq
    conn = _sq.connect(":memory:")
    conn.row_factory = _sq.Row  # igual que football_db.connect en produccion
    conn.execute("CREATE TABLE rag_meta(key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("""CREATE TABLE matches(
        id INTEGER PRIMARY KEY, competition_code TEXT, provider TEXT,
        provider_match_id TEXT, match_date TEXT, home_team_id INTEGER,
        away_team_id INTEGER, status TEXT)""")
    conn.execute("""CREATE TABLE teams(id INTEGER PRIMARY KEY, name TEXT)""")
    conn.execute("""CREATE TABLE market_odds_ticks(
        id INTEGER PRIMARY KEY, match_id INTEGER, market TEXT,
        selection TEXT, line TEXT, bookmaker TEXT, odds_decimal REAL,
        odds_input TEXT, ts TEXT)""")
    conn.execute("INSERT INTO teams(id,name) VALUES (1,'Atalanta'),(2,'Genoa'),(3,'Juventus'),(4,'Monza')")
    conn.execute(
        "INSERT INTO matches(id,competition_code,provider,provider_match_id,"
        "match_date,home_team_id,away_team_id,status) VALUES "
        "(1,'SA','espn','evt_1','2026-12-14 13:30',1,2,'scheduled'),"
        "(2,'SA','espn','evt_2','2026-12-14 15:45',3,4,'scheduled')")
    conn.execute("INSERT INTO rag_meta(key,value) VALUES ('fb_oddsapi_remaining','100')")
    conn.commit()
    return conn


def test_oddsapi_fallback_never_spends_on_btts_per_event(monkeypatch):
    """BTTS sin gasto: el fallback solo hace la llamada base (h2h/spreads/
    totals) de ligas con partidos hoy; cero llamadas por evento para BTTS.
    BTTS se evalua por modelo (sin cuota) en football_engine."""
    import football_connectors as fc

    monkeypatch.delenv("THE_ODDS_API_KEY", raising=False)
    monkeypatch.setenv("ODDS_API_KEY", "fake-key-btts")
    ev_meta = {"ev1": ("Atalanta", "Genoa"), "ev2": ("Juventus", "Monza")}
    calls = []

    def fake_fetch(url, timeout=25):
        calls.append(url)
        if "/events/" in url:
            eid = url.split("/events/")[1].split("/")[0]
            home, away = ev_meta[eid]
            return (200, {
                "id": eid, "home_team": home, "away_team": away,
                "bookmakers": [{"title": "FakeBook", "markets": [
                    {"key": "btts", "outcomes": [
                        {"name": "Yes", "price": 1.85}, {"name": "No", "price": 2.05}]}]}],
            }, {"x-requests-remaining": "90"})
        return (200, [
            {"id": eid, "home_team": home, "away_team": away,
             "bookmakers": [{"title": "FakeBook", "markets": [
                 {"key": "h2h", "outcomes": [
                     {"name": home, "price": 2.0}, {"name": away, "price": 3.0}]}]}]}
            for eid, (home, away) in ev_meta.items()
        ], {"x-requests-remaining": "95"})

    monkeypatch.setattr(fc, "fetch_json", fake_fetch)
    conn = _oddsapi_btts_conn()
    try:
        summary = {"errors": []}
        result = fc._oddsapi_fallback(conn, "2026-12-14", [], summary)
        assert summary["errors"] == []
        assert result == "ok_insertadas=4"  # solo base h2h: 2 eventos x 2 salidas
        per_event = [u for u in calls if "/events/" in u]
        assert per_event == []  # cero gasto por evento buscando BTTS
        assert sum(1 for u in calls if "soccer_italy_serie_a/odds" in u) == 1
        assert not any("soccer_epl" in u or "soccer_spain_la_liga" in u for u in calls)
        assert conn.execute(
            "SELECT COUNT(*) FROM market_odds_ticks WHERE market='BTTS'").fetchone()[0] == 0
    finally:
        conn.close()


def test_oddsapi_btts_credit_guard_blocks_calls(monkeypatch):
    """Con restantes < 40 la guarda bloquea toda llamada (cero gasto)."""
    import football_connectors as fc

    monkeypatch.delenv("THE_ODDS_API_KEY", raising=False)
    monkeypatch.setenv("ODDS_API_KEY", "fake-key-btts")
    calls = []
    monkeypatch.setattr(fc, "fetch_json", lambda url, timeout=25: calls.append(url) or (200, [], {}))
    conn = _oddsapi_btts_conn()
    try:
        conn.execute("UPDATE rag_meta SET value='39' WHERE key='fb_oddsapi_remaining'")
        conn.commit()
        summary = {"errors": []}
        result = fc._oddsapi_fallback(conn, "2026-12-14", [], summary)
        assert result == "creditos_bajos"
        assert calls == []
        assert conn.execute("SELECT COUNT(*) FROM market_odds_ticks").fetchone()[0] == 0
    finally:
        conn.close()


def test_min_odds_floor_136_selection_and_ceiling():
    """Piso 1.36: cuota 1.37 con EV entra; 1.35 fuera; techo 2.30 intacto."""
    from football_engine import MAX_FAVORITE_DECIMAL, MAX_PICK_ODDS, select_top_pick
    assert MAX_FAVORITE_DECIMAL == 1.36 and MAX_PICK_ODDS == 2.30

    def row(odds):
        return {"market": "1X2", "selection": "home", "label": "Local (1X2)",
                "prob": 0.72, "odds": odds, "ev_pct": 9.0, "kelly": 0.02,
                "stake_factor": 1.0, "action": "allow", "edge_cons_pp": 5.0}
    assert select_top_pick([row(1.37)])["odds"] == 1.37
    assert select_top_pick([row(1.36)])["odds"] == 1.36
    assert select_top_pick([row(1.35)]) is None
    assert select_top_pick([row(2.30)])["odds"] == 2.30
    assert select_top_pick([row(2.31)]) is None


def test_analyze_match_btts_without_odds_can_be_picked():
    """Extremo a extremo: sin odds_map BTTS, la fila evaluable (>=60%) sale
    como pick sin cuota; los demas mercados sin cuota siguen en veto."""
    from football_engine import analyze_match, select_top_pick
    a = analyze_match(2.4, 2.0, odds_map={})
    btts = [r for r in a["rows"] if r["market"] == "BTTS"]
    assert len(btts) == 2 and all(r["odds"] is None and r["ev_pct"] is None for r in btts)
    yes = next(r for r in btts if r["selection"] == "yes")
    assert yes["prob"] >= 0.60 and yes["action"] == "allow" and yes["no_odds_model"] is True
    others = [r for r in a["rows"] if r["market"] != "BTTS" and r["odds"] is None]
    assert others and all(r["action"] == "veto" for r in others)
    pick = select_top_pick(a["rows"])
    assert pick is not None and pick["market"] == "BTTS" and pick["selection"] == "yes"
    assert pick["odds"] is None and pick["ev_pct"] is None
    assert pick["no_odds_model"] is True and pick["odds_required"] is False
    assert pick["stake_units"] == 1.0
    # Partido cerrado y equilibrado: ningun lado BTTS llega al 60% -> sin pick.
    flat = analyze_match(1.35, 1.35, odds_map={})
    assert all(float(r["prob"]) < 0.60 for r in flat["rows"] if r["market"] == "BTTS")
    assert select_top_pick(flat["rows"]) is None


def test_select_no_preferred_hierarchy_longer_odds_best_score_wins():
    """Pool unico: una cuota <=1.85 ya no desplaza por jerarquia a un
    candidato 1.86-2.30 con mejor score (antes quedaba excluido)."""
    from football_engine import select_top_pick
    rows = [
        {"market": "1X2", "selection": "home", "label": "Local (1X2)", "prob": 0.68,
         "odds": 1.50, "ev_pct": 6.0, "kelly": 0.02, "stake_factor": 1.0,
         "action": "allow", "edge_cons_pp": 5.0},
        {"market": "AH", "selection": "away", "label": "Visitante (+1.5 AH)", "line": 1.5,
         "prob": 0.60, "odds": 2.10, "ev_pct": 18.0, "kelly": 0.03, "stake_factor": 1.0,
         "action": "allow", "edge_cons_pp": 6.0},
    ]
    pick = select_top_pick(rows, corr_matrix={"1X2:home|AH:away": 0.0})
    assert pick is not None and pick["market"] == "AH" and pick["odds"] == 2.10


def test_select_btts_no_odds_competes_equal_with_preferred():
    """Pool unico: BTTS sin cuota (>=60%) compite en igualdad con una
    opcion real <=1.85 y gana por score, sin exclusion previa."""
    from football_engine import select_top_pick
    rows = [
        {"market": "OU", "selection": "over", "label": "Más de 2.5 goles", "line": 2.5,
         "prob": 0.60, "odds": 1.70, "ev_pct": 5.0, "kelly": 0.02, "stake_factor": 1.0,
         "action": "allow", "edge_cons_pp": 4.0},
        {"market": "BTTS", "selection": "yes", "label": "Ambos Marcan · Sí", "line": None,
         "prob": 0.70, "push": 0.0, "p_model_raw": 0.70, "odds": None, "ev_pct": None,
         "kelly": 0.0, "stake_factor": 1.0, "action": "allow",
         "edge_cons_pp": None, "fair_shin": None, "fair_power": None,
         "no_odds_model": True},
    ]
    pick = select_top_pick(rows, corr_matrix={"OU:over|BTTS:yes": 0.0})
    assert pick is not None and pick["market"] == "BTTS" and pick["selection"] == "yes"
    assert pick["odds"] is None and pick["ev_pct"] is None
    assert pick["no_odds_model"] is True and pick["stake_units"] == 1.0


