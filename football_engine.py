# -*- coding: utf-8 -*-
"""Motor matematico de futbol (mercados de equipo).

Matriz truncada de marcadores con correccion Dixon-Coles, derivacion exacta
de 1X2, Doble Oportunidad, DNB, Handicap Asiatico (enteros, medios y cuartos
de gol) y Over/Under + BTTS desde la misma matriz, devigging Power, EV, CLV,
Kelly con contraccion por incertidumbre y filtros de disciplina operativa.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

# --------------------------------------------------------------------------
# Competiciones (5 grandes ligas + 3 UEFA), codigos estilo football-data.org
# --------------------------------------------------------------------------
COMPETITIONS: List[Dict[str, str]] = [
    {"code": "PL", "name": "Premier League", "group": "league", "country": "England"},
    {"code": "PD", "name": "LaLiga", "group": "league", "country": "Spain"},
    {"code": "SA", "name": "Serie A", "group": "league", "country": "Italy"},
    {"code": "BL1", "name": "Bundesliga", "group": "league", "country": "Germany"},
    {"code": "FL1", "name": "Ligue 1", "group": "league", "country": "France"},
    {"code": "CL", "name": "Champions League", "group": "uefa", "country": "UEFA"},
    {"code": "EL", "name": "Europa League", "group": "uefa", "country": "UEFA"},
    {"code": "ECL", "name": "Conference League", "group": "uefa", "country": "UEFA"},
]
COMPETITION_CODES = [c["code"] for c in COMPETITIONS]

DEFAULT_RHO = -0.08       # Dixon-Coles tipico: infla 0-0/1-1, deflacta 1-0/0-1
DEFAULT_XI = 0.004        # decaimiento temporal por dia (rango de trabajo 0.003-0.006)
DEFAULT_MAX_GOALS = 8     # matriz 0..8 (soporta 12 renominalizando a suma 1)
ENGINE_NAME = "Football Intelligence Engine"
ENGINE_VERSION = "1.0"
LEAGUE_AVG_HOME_GOALS = 1.55
LEAGUE_AVG_AWAY_GOALS = 1.25
KELLY_CAP = 0.03          # fraccion maxima de banca
KELLY_FRACTION = 0.25     # quarter-Kelly
MAX_FAVORITE_DECIMAL = 1.36  # piso de cuota -278: nada por debajo de 1.36 (mercados con cuota real)
MAX_PICK_ODDS = 2.30         # techo del pick unico: nada especulativo sobre 2.30
PREFERRED_MAX_ODDS = 1.85    # referencia descriptiva para razones (cuota contenida); NO restringe el pool de seleccion
BTTS_NO_ODDS_MIN_PROB = 0.60  # BTTS sin cuota: prob. minima del modelo para pick modelo-only
BTTS_NO_ODDS_STAKE_UNITS = 1.0  # stake plano (unidades) del pick BTTS sin cuota


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


def poisson_pmf(k: int, lam: float) -> float:
    lam = max(float(lam), 1e-9)
    return math.exp(-lam + k * math.log(lam) - math.lgamma(k + 1))


def dixon_coles_matrix(lam_home: float, lam_away: float, rho: float = DEFAULT_RHO,
                       max_goals: int = DEFAULT_MAX_GOALS) -> List[List[float]]:
    """Matriz P(goles_local=i, goles_visitante=j) para i,j en 0..max_goals.

    Poisson bivariada independiente con correccion tau de Dixon-Coles en los
    marcadores bajos; renormalizada a suma exactamente 1 tras truncar.
    """
    lam_home = clamp(float(lam_home), 0.01, 8.0)
    lam_away = clamp(float(lam_away), 0.01, 8.0)
    max_goals = int(clamp(int(max_goals), 4, 16))
    row_h = [poisson_pmf(k, lam_home) for k in range(max_goals + 1)]
    row_a = [poisson_pmf(k, lam_away) for k in range(max_goals + 1)]

    def tau(i: int, j: int) -> float:
        if i == 0 and j == 0:
            return 1.0 - lam_home * lam_away * rho
        if i == 0 and j == 1:
            return 1.0 + lam_home * rho
        if i == 1 and j == 0:
            return 1.0 + lam_away * rho
        if i == 1 and j == 1:
            return 1.0 - rho
        return 1.0

    matrix = [[max(0.0, row_h[i] * row_a[j] * tau(i, j)) for j in range(max_goals + 1)]
              for i in range(max_goals + 1)]
    total = sum(sum(r) for r in matrix)
    if total <= 0:
        raise ValueError("matriz vacia tras truncamiento")
    return [[v / total for v in row] for row in matrix]


def _decompose_line(line: float) -> List[Tuple[float, float]]:
    """Descompone una linea en componentes enteras/medias con pesos.

    Cuartos de gol (x.25 / x.75) se parten en dos apuestas de mitad de stake:
    p.ej. -0.25 -> [(-0.5, .5), (0.0, .5)]; 2.75 -> [(2.5, .5), (3.0, .5)].
    """
    q = int(round(float(line) * 4))
    if q % 2 == 1:  # cuarto impar: .25 o .75
        lo = (q - 1) / 4.0
        hi = (q + 1) / 4.0
        return [(lo, 0.5), (hi, 0.5)]
    return [(float(line), 1.0)]


def _settle_probs(value_probs: Dict[float, float], line: float) -> Tuple[float, float, float]:
    """(win, push, loss) de apostar 'a favor' de `line` sobre valores realizados.

    `line` es el handicap/total ya orientado al lado apostado: para AH local
    es el handicap del local (se suma a la diferencia de goles); para Over es
    el total (se resta a los goles totales).
    """
    win = push = loss = 0.0
    for comp_line, w in _decompose_line(line):
        for value, p in value_probs.items():
            # `value` ya viene orientado por el llamador (diferencia de goles
            # para AH, total para OU): se resta la componente de la linea.
            adj = float(value) - float(comp_line)
            if adj > 1e-9:
                win += w * p
            elif adj < -1e-9:
                loss += w * p
            else:
                push += w * p
    return win, push, loss


def _diff_distribution(matrix) -> Dict[float, float]:
    out: Dict[float, float] = {}
    for i, row in enumerate(matrix):
        for j, p in enumerate(row):
            if p:
                out[float(i - j)] = out.get(float(i - j), 0.0) + p
    return out


def _total_distribution(matrix) -> Dict[float, float]:
    out: Dict[float, float] = {}
    for i, row in enumerate(matrix):
        for j, p in enumerate(row):
            if p:
                out[float(i + j)] = out.get(float(i + j), 0.0) + p
    return out


def market_probabilities(matrix: List[List[float]]) -> Dict[str, Any]:
    """Deriva todos los mercados de equipo desde la matriz de marcadores."""
    p_home = p_draw = p_away = p_btts = 0.0
    for i, row in enumerate(matrix):
        for j, p in enumerate(row):
            if i > j:
                p_home += p
            elif i == j:
                p_draw += p
            else:
                p_away += p
            if i >= 1 and j >= 1:
                p_btts += p
    ou: Dict[str, Dict[str, float]] = {}
    for _line in (1.5, 2.5, 3.5):
        _ou = over_under_probs(matrix, _line)
        ou[str(_line)] = {"over": _ou["over"][0], "under": _ou["under"][0], "push": _ou["over"][1]}
    return {
        "1X2": {"home": p_home, "draw": p_draw, "away": p_away},
        "double_chance": {"1X": p_home + p_draw, "12": p_home + p_away, "X2": p_draw + p_away},
        "dnb": {"home": (p_home / (p_home + p_away)) if (p_home + p_away) > 0 else 0.5,
                "away": (p_away / (p_home + p_away)) if (p_home + p_away) > 0 else 0.5},
        "btts": {"yes": p_btts, "no": 1.0 - p_btts},
        "ou": ou,
    }


def asian_handicap_probs(matrix: List[List[float]], line_home: float) -> Dict[str, Tuple[float, float, float]]:
    """(win, push, loss) de AH para local y visitante.

    `line_home` es el handicap del local (negativo = favorito da goles).
    El visitante recibe el handicap opuesto; su diferencia es la inversa.
    """
    diffs = _diff_distribution(matrix)
    # Local: gana si diff + line_home > 0  <=> diff > -line_home
    home = _settle_probs(diffs, -float(line_home))
    neg_diffs = {-k: v for k, v in diffs.items()}
    away = _settle_probs(neg_diffs, float(line_home))
    return {"home": home, "away": away}


def over_under_probs(matrix: List[List[float]], line: float) -> Dict[str, Tuple[float, float, float]]:
    """(win, push, loss) de Over/Under contra `line` (con split de cuartos)."""
    totals = _total_distribution(matrix)
    over = _settle_probs(totals, float(line))
    under = (over[2], over[1], over[0])
    return {"over": over, "under": under}


# --------------------------------------------------------------------------
# Cuotas: formato, devigging Power, EV, CLV, Kelly
# --------------------------------------------------------------------------
def implied_probability(decimal_odds: Optional[float]) -> Optional[float]:
    if decimal_odds is None or float(decimal_odds) <= 1.0:
        return None
    return 1.0 / float(decimal_odds)


def devig_power(decimal_odds: Sequence[Optional[float]]) -> Optional[List[float]]:
    """Probabilidades justas por metodo Power: resuelve k tal que
    sum(p_i^k) = 1 por biseccion. None si alguna cuota falta o es invalida."""
    probs = []
    for o in decimal_odds:
        p = implied_probability(o)
        if p is None:
            return None
        probs.append(p)
    lo, hi = 0.01, 50.0
    for _ in range(100):
        mid = (lo + hi) / 2.0
        s = sum(p ** mid for p in probs)
        if s > 1.0:
            lo = mid
        else:
            hi = mid
    k = (lo + hi) / 2.0
    fair = [p ** k for p in probs]
    total = sum(fair)
    return [f / total for f in fair] if total > 0 else None


def devig_shin(decimal_odds: Sequence[Optional[float]]) -> Optional[List[float]]:
    """Probabilidades justas por el metodo de Shin (insider trading).

    Resuelve z >= 0 tal que sum_i p_i(z) = 1 con
    p_i(z) = (sqrt(q_i^2 + z q_i (1-q_i)) - sqrt(z) q_i) / (1 + sqrt(z)),
    donde q_i = 1/cuota_i. Sin margen (suma q <= 1) cae a proporcionales.
    """
    qs: List[float] = []
    for o in decimal_odds:
        p = implied_probability(o)
        if p is None:
            return None
        qs.append(p)
    total = sum(qs)
    if total <= 1.0:
        return [q / total for q in qs] if total > 0 else None

    def fair(z: float) -> List[float]:
        sz = math.sqrt(z)
        denom = 1.0 + sz
        return [(math.sqrt(q * q + z * q * (1.0 - q)) - sz * q) / denom for q in qs]

    def f(z: float) -> float:
        return sum(fair(z)) - 1.0

    lo, hi = 0.0, 1.0
    while f(hi) > 0 and hi < 1e4:
        hi *= 2.0
    if f(hi) > 0:
        return [q / total for q in qs]
    for _ in range(120):
        mid = (lo + hi) / 2.0
        if f(mid) > 0:
            lo = mid
        else:
            hi = mid
    res = [max(0.0, x) for x in fair((lo + hi) / 2.0)]
    s = sum(res)
    return [x / s for x in res] if s > 0 else None


def fair_probs_with_control(decimal_odds: Sequence[Optional[float]]) -> Optional[Dict[str, List[float]]]:
    """Shin (principal) + Power (control). `conservative` por seleccion es el
    max(Shin, Power): la estimacion mas dura de batir para esa seleccion.
    Sirve para descartar EV fragiles que solo existen bajo un devigging."""
    shin = devig_shin(decimal_odds)
    power = devig_power(decimal_odds)
    if shin is None and power is None:
        return None
    if shin is None:
        shin = power
    if power is None:
        power = shin
    conservative = [max(a, b) for a, b in zip(shin, power)]
    return {"shin": shin, "power": power, "conservative": conservative}


def devig_multiplicative(decimal_odds: Sequence[Optional[float]]) -> Optional[List[float]]:
    probs = []
    for o in decimal_odds:
        p = implied_probability(o)
        if p is None:
            return None
        probs.append(p)
    total = sum(probs)
    return [p / total for p in probs] if total > 0 else None


def ev_per_unit(p_win: float, decimal_odds: Optional[float], p_push: float = 0.0) -> Optional[float]:
    if decimal_odds is None or float(decimal_odds) <= 1.0:
        return None
    p_win = clamp(float(p_win), 0.0, 1.0)
    p_push = clamp(float(p_push), 0.0, 1.0)
    p_lose = max(0.0, 1.0 - p_win - p_push)
    return p_win * (float(decimal_odds) - 1.0) - p_lose


def clv_pct(decimal_taken: Optional[float], decimal_closing: Optional[float]) -> Optional[float]:
    """CLV simple vs cierre, en %: (cuota_entrada / cuota_cierre - 1) * 100.
    Solo con ambas cuotas validas (>1.0); si falta alguna devuelve None."""
    if not decimal_taken or not decimal_closing:
        return None
    if float(decimal_taken) <= 1.0 or float(decimal_closing) <= 1.0:
        return None
    return round((float(decimal_taken) / float(decimal_closing) - 1.0) * 100.0, 2)


def settle_selection(market: str, selection: str, line: Optional[float],
                     home_goals: int, away_goals: int) -> Tuple[str, float]:
    """Liquida una seleccion de equipo con el marcador final.

    Devuelve (resultado, factor_profit) con factor en [-1, 1] por unidad:
    win=+1 por componente, push=0, loss=-1 (cuartos de gol promediados).
    El profit en unidades = stake * factor * (cuota-1 si factor>0 si no factor).
    """
    hg, ag = int(home_goals), int(away_goals)
    diff = hg - ag
    total = hg + ag

    def _comp(outcome: float) -> float:
        return outcome  # +1 win, 0 push, -1 loss por componente

    def _from_adj(adj: float) -> float:
        return 1.0 if adj > 1e-9 else -1.0 if adj < -1e-9 else 0.0

    def _avg(components: List[float]) -> Tuple[str, float]:
        f = sum(components) / len(components) if components else 0.0
        result = "win" if f > 1e-9 else "loss" if f < -1e-9 else "push"
        return result, round(f, 4)

    m = str(market or "").upper()
    sel = str(selection or "").lower()
    if m == "1X2":
        won = (sel == "home" and hg > ag) or (sel == "draw" and hg == ag) or (sel == "away" and ag > hg)
        return ("win", 1.0) if won else ("loss", -1.0)
    if m == "DC":
        won = {"1x": hg >= ag, "12": hg != ag, "x2": ag >= hg}.get(sel, False)
        return ("win", 1.0) if won else ("loss", -1.0)
    if m == "DNB":
        adj = diff if sel == "home" else -diff
        return _avg([_from_adj(adj)])
    if m == "AH":
        if line is None:
            return "void", 0.0
        base = diff if sel == "home" else -diff
        hcap = float(line) if sel == "home" else -float(line)
        return _avg([_from_adj(base + c) for c, _w in _decompose_line(hcap)])
    if m == "OU":
        if line is None:
            return "void", 0.0
        over_comps = [_from_adj(total - c) for c, _w in _decompose_line(float(line))]
        comps = over_comps if sel == "over" else [-c for c in over_comps]
        return _avg(comps)
    if m == "BTTS":
        yes = hg >= 1 and ag >= 1
        won = yes if sel == "yes" else not yes
        return ("win", 1.0) if won else ("loss", -1.0)
    return "void", 0.0


def brier_score(probs: Sequence[float], outcomes: Sequence[int]) -> Optional[float]:
    """Brier binario medio. outcomes 1=win 0=loss (pushes fuera por el llamador)."""
    pairs = [(float(p), int(y)) for p, y in zip(probs, outcomes)]
    if not pairs:
        return None
    return round(sum((p - y) ** 2 for p, y in pairs) / len(pairs), 4)


def log_loss(probs: Sequence[float], outcomes: Sequence[int]) -> Optional[float]:
    pairs = [(clamp(float(p), 1e-6, 1 - 1e-6), int(y)) for p, y in zip(probs, outcomes)]
    if not pairs:
        return None
    return round(-sum(y * math.log(p) + (1 - y) * math.log(1 - p) for p, y in pairs) / len(pairs), 4)


def expected_calibration_error(probs: Sequence[float], outcomes: Sequence[int], bins: int = 10) -> Optional[float]:
    """ECE con bins de igual ancho sobre [0,1], ponderado por muestra."""
    pairs = [(clamp(float(p), 0.0, 1.0), int(y)) for p, y in zip(probs, outcomes)]
    if not pairs:
        return None
    bins = max(1, int(bins))
    buckets: Dict[int, List[Tuple[float, int]]] = {}
    for p, y in pairs:
        b = min(bins - 1, int(p * bins))
        buckets.setdefault(b, []).append((p, y))
    n = len(pairs)
    ece = 0.0
    for items in buckets.values():
        conf = sum(p for p, _ in items) / len(items)
        acc = sum(y for _, y in items) / len(items)
        ece += (len(items) / n) * abs(acc - conf)
    return round(ece, 4)


def kelly_fraction(p_win: float, decimal_odds: Optional[float], p_push: float = 0.0,
                   sigma_p: float = 0.0) -> float:
    """Quarter-Kelly con tope y contraccion por incertidumbre sigma_p.

    Usa la cota inferior conservadora p - sigma_p (sigma_p en puntos de
    probabilidad) para apostar: a mayor incertidumbre, menor stake.
    """
    if decimal_odds is None or float(decimal_odds) <= 1.0:
        return 0.0
    p_cons = clamp(float(p_win) - max(0.0, float(sigma_p or 0.0)), 0.0, 1.0)
    p_lose = max(0.0, 1.0 - p_cons - clamp(float(p_push or 0.0), 0.0, 1.0))
    b = float(decimal_odds) - 1.0
    if b <= 0:
        return 0.0
    f = (p_cons * b - p_lose) / b
    return clamp(f * KELLY_FRACTION, 0.0, KELLY_CAP)


# --------------------------------------------------------------------------
# Forma temporal (xi), fuerzas y lambdas
# --------------------------------------------------------------------------
def temporal_weights(ages_days: Sequence[float], xi: float = DEFAULT_XI) -> List[float]:
    return [math.exp(-float(xi) * max(0.0, float(a))) for a in ages_days]


def weighted_average(values: Sequence[Optional[float]], ages_days: Sequence[float],
                     xi: float = DEFAULT_XI) -> Optional[float]:
    pairs = [(float(v), float(a)) for v, a in zip(values, ages_days) if v is not None]
    if not pairs:
        return None
    ws = temporal_weights([a for _, a in pairs], xi)
    tot = sum(ws)
    return sum(v * w for (v, _), w in zip(pairs, ws)) / tot if tot > 0 else None


def _shrink(value: float, prior: float, n_matches: float, prior_weight: float = 6.0) -> float:
    n = max(0.0, float(n_matches or 0.0))
    return (n * float(value) + prior_weight * float(prior)) / (n + prior_weight) if (n + prior_weight) > 0 else float(prior)


def estimate_lambdas(home: Dict[str, Any], away: Dict[str, Any], metric: str = "xg",
                     league_home_avg: float = LEAGUE_AVG_HOME_GOALS,
                     league_away_avg: float = LEAGUE_AVG_AWAY_GOALS) -> Dict[str, float]:
    """Lambdas desde metricas de UN proveedor (nunca mezclar proveedores).

    `metric` = 'xg' usa xg_for_avg/xg_against_avg; 'npxg' usa
    npxg_for_avg/npxg_against_avg. Ataque = goles creados/liga, defensa =
    goles concedidos/liga (mayor = mas debil), ambos encogidos al prior
    (1.0, o sesgado por Elo si viene) segun tamano de muestra.
    """
    fk, fk2 = ("xg_for_avg", "xg_against_avg") if metric == "xg" else ("npxg_for_avg", "npxg_against_avg")

    def prior_for(team: Dict[str, Any], kind: str) -> float:
        elo = team.get("elo")
        if elo is None:
            return 1.0
        adj = clamp((float(elo) - 1500.0) / 1000.0, -0.3, 0.4)
        return clamp(1.0 + adj, 0.7, 1.45) if kind == "att" else clamp(1.0 - adj, 0.65, 1.4)

    def attack(team: Dict[str, Any], scored_avg: float) -> float:
        raw = float(scored_avg) / float(league_home_avg if team is home else league_away_avg)
        return _shrink(raw, prior_for(team, "att"), team.get("sample_matches") or 0)

    def defence(team: Dict[str, Any], conceded_avg: float, conceded_league: float) -> float:
        raw = float(conceded_avg) / float(conceded_league)
        return _shrink(raw, prior_for(team, "def"), team.get("sample_matches") or 0)

    att_h = attack(home, home.get(fk) or league_home_avg)
    def_h = defence(home, home.get(fk2) or league_home_avg, league_home_avg)
    att_a = attack(away, away.get(fk) or league_away_avg)
    def_a = defence(away, away.get(fk2) or league_away_avg, league_away_avg)

    def _venue_adj(team: Dict[str, Any], is_home: bool, kind: str) -> float:
        # Factor acotado [0.90, 1.10]: splits casa/fuera vs media general del
        # propio equipo (misma escala metrica). Sin splits -> 1.0.
        if kind == "att":
            v = team.get(f"venue_{metric}_for_home" if is_home else f"venue_{metric}_for_away")
            overall = team.get(fk)
        else:
            v = team.get(f"venue_{metric}_against_home" if is_home else f"venue_{metric}_against_away")
            overall = team.get(fk2)
        if v is None or not overall:
            return 1.0
        return clamp(float(v) / float(overall), 0.90, 1.10)

    def _form_adj(team: Dict[str, Any], kind: str) -> float:
        # Forma reciente acotada: goles (x0.5 peso, [0.92,1.08]) y SoT (x0.3, [0.95,1.05]).
        fr = team.get("form_recent") or {}
        mult = 1.0
        if kind == "att":
            if fr.get(f"gf_{metric}") is not None and team.get(fk):
                mult *= clamp(1.0 + 0.5 * (float(fr[f"gf_{metric}"]) / float(team[fk]) - 1.0), 0.92, 1.08)
            if fr.get("sot_for") is not None and team.get("sot_for_avg"):
                mult *= clamp(1.0 + 0.3 * (float(fr["sot_for"]) / float(team["sot_for_avg"]) - 1.0), 0.95, 1.05)
        else:
            if fr.get(f"ga_{metric}") is not None and team.get(fk2):
                mult *= clamp(1.0 + 0.5 * (float(fr[f"ga_{metric}"]) / float(team[fk2]) - 1.0), 0.92, 1.08)
            if fr.get("sot_against") is not None and team.get("sot_against_avg"):
                mult *= clamp(1.0 + 0.3 * (float(fr["sot_against"]) / float(team["sot_against_avg"]) - 1.0), 0.95, 1.05)
        return clamp(mult, 0.90, 1.10)

    att_h *= _venue_adj(home, True, "att") * _form_adj(home, "att")
    def_h *= _venue_adj(home, True, "def") * _form_adj(home, "def")
    att_a *= _venue_adj(away, False, "att") * _form_adj(away, "att")
    def_a *= _venue_adj(away, False, "def") * _form_adj(away, "def")
    lam_h = clamp(float(league_home_avg) * att_h * def_a, 0.05, 5.0)
    lam_a = clamp(float(league_away_avg) * att_a * def_h, 0.05, 5.0)
    return {"lambda_home": lam_h, "lambda_away": lam_a,
            "att_home": att_h, "def_home": def_h, "att_away": att_a, "def_away": def_a}


# --------------------------------------------------------------------------
# Disciplina operativa
# --------------------------------------------------------------------------
ADVERSE_MOVE_VETO_PCT = 8.0    # movimiento agudo en contra -> veto
ADVERSE_MOVE_REDUCE_PCT = 4.0  # movimiento moderado -> stake x0.5
MAX_TECHNICAL_ADJUSTMENT = 0.20  # tope 20% por bajas/tactica


def clamped_technical_adjustment(value: float) -> Tuple[float, bool]:
    """Recorta el ajuste por bajas/tactica a +-20%. Devuelve (valor, recortado)."""
    v = float(value or 0.0)
    c = clamp(v, -MAX_TECHNICAL_ADJUSTMENT, MAX_TECHNICAL_ADJUSTMENT)
    return c, abs(c - v) > 1e-12


def operational_filter(market: str, ev_pct: Optional[float], frozen: bool = True,
                       adverse_move_pct: float = 0.0,
                       technical_adjustment: float = 0.0,
                       odds_decimal: Optional[float] = None,
                       prob: Optional[float] = None) -> Dict[str, Any]:
    """Filtro de disciplina: inmutabilidad FROZEN, umbrales EV escalonados,
    veto/reduccion ante movimiento agudo en contra y tope tecnico del 20%."""
    adj, adj_clamped = clamped_technical_adjustment(technical_adjustment)
    reasons: List[str] = []
    if adj_clamped:
        reasons.append(f"ajuste tecnico recortado a {adj:+.2f} (tope 20%)")
    if not frozen:
        return {"action": "veto", "stake_factor": 0.0,
                "technical_adjustment": adj,
                "reasons": reasons + ["snapshot no sellado FROZEN"]}
    if odds_decimal is not None and float(odds_decimal) < MAX_FAVORITE_DECIMAL:
        return {"action": "veto", "stake_factor": 0.0, "technical_adjustment": adj,
                "reasons": reasons + [f"cuota {float(odds_decimal):g} < 1.36 (-278): veto por piso de cuota"]}
    if abs(float(adverse_move_pct or 0.0)) >= ADVERSE_MOVE_VETO_PCT:
        return {"action": "veto", "stake_factor": 0.0, "technical_adjustment": adj,
                "reasons": reasons + [f"movimiento agudo en contra ({adverse_move_pct:+.1f}%)"]}
    if ev_pct is None:
        # BTTS sin cuota de mercado: se evalua solo por la prob. del modelo
        # (sin EV inventado). Resto de mercados sin cuota real -> veto.
        if (str(market or "") == "BTTS" and odds_decimal is None and prob is not None
                and float(prob) >= BTTS_NO_ODDS_MIN_PROB):
            return {"action": "allow", "stake_factor": 1.0, "technical_adjustment": adj,
                    "reasons": reasons + [f"BTTS sin cuota: analisis del modelo (prob {float(prob):.1%} >= 60%)"]}
        return {"action": "veto", "stake_factor": 0.0, "technical_adjustment": adj,
                "reasons": reasons + ["sin EV calculable (faltan cuotas)"]}
    ev = float(ev_pct)
    if ev > 60.0:
        return {"action": "veto", "stake_factor": 0.0, "technical_adjustment": adj,
                "reasons": reasons + [f"EV implausible ({ev:+.1f}%): revisar datos del equipo"]}
    if ev < 0:
        action, factor = "veto", 0.0
        reasons.append(f"EV negativo ({ev:+.1f}%)")
    elif ev < 2.0:
        action, factor = "reduce", 0.25
        reasons.append(f"EV bajo ({ev:+.1f}% < 2%)")
    elif ev < 5.0:
        action, factor = "reduce", 0.5
        reasons.append(f"EV moderado ({ev:+.1f}%)")
    else:
        action, factor = "allow", 1.0
        reasons.append(f"EV suficiente ({ev:+.1f}%)")
    if abs(float(adverse_move_pct or 0.0)) >= ADVERSE_MOVE_REDUCE_PCT and factor > 0:
        factor *= 0.5
        action = "reduce"
        reasons.append(f"movimiento en contra ({adverse_move_pct:+.1f}%): stake x0.5")
    return {"action": action, "stake_factor": factor,
            "technical_adjustment": adj, "reasons": reasons}


def fatigue_load(match_dates_before: Sequence[Any], match_date: Any,
                 euro_dates_before: Sequence[Any] = ()) -> Dict[str, Any]:
    """Indice de carga fisica [0,1] desde el calendario real ya jugado.

    Combina densidad en 10 dias (peso .55), densidad en 14 dias (.30) y regre-
    so europeo reciente <=4 dias (.15). Sin partidos previos -> carga 0.
    """
    from datetime import date as _date

    def _to_date(x):
        try:
            return _date.fromisoformat(str(x)[:10])
        except Exception:
            return None

    ref = _to_date(match_date)
    dates = [d for d in (_to_date(x) for x in (match_dates_before or [])) if d is not None and ref is not None and d < ref]
    euro = [d for d in (_to_date(x) for x in (euro_dates_before or [])) if d is not None and ref is not None and d < ref]
    if ref is None or not dates:
        return {"load": 0.0, "n10": 0, "n14": 0, "euro_recent": False, "last_days_ago": None}
    n10 = sum(1 for d in dates if (ref - d).days <= 10)
    n14 = sum(1 for d in dates if (ref - d).days <= 14)
    euro_recent = any((ref - d).days <= 4 for d in euro)
    load = clamp(0.55 * clamp((n10 - 1) / 3.0, 0.0, 1.0)
                 + 0.30 * clamp((n14 - 2) / 4.0, 0.0, 1.0)
                 + (0.15 if euro_recent else 0.0), 0.0, 1.0)
    return {"load": round(load, 3), "n10": n10, "n14": n14, "euro_recent": euro_recent,
            "last_days_ago": (ref - max(dates)).days}


def apply_fatigue_load(lam_home: float, lam_away: float,
                       home_info: Dict[str, Any], away_info: Dict[str, Any]) -> Tuple[float, float, Dict[str, Any]]:
    """Ajuste acotado por carga acumulada: solo con diferencia clara (>=0.34).

    Penaliza el lambda ofensivo del equipo cargado hasta -5% y bonifica el
    lambda rival hasta +4% (defensa cansada), escalado por su carga.
    """
    info: Dict[str, Any] = {"home": home_info, "away": away_info, "applied": False,
                            "tired_side": None, "home_factor": 1.0, "away_factor": 1.0,
                            "opp_boost_home": 1.0, "opp_boost_away": 1.0,
                            "reason": "sin diferencia clara de carga"}
    lh, la = float(lam_home), float(lam_away)
    try:
        hl = float((home_info or {}).get("load") or 0.0)
        al = float((away_info or {}).get("load") or 0.0)
    except Exception:
        return lh, la, info
    if abs(hl - al) < 0.34:
        return lh, la, info
    if hl > al:
        f = 1.0 - 0.05 * hl
        boost = 1.0 + 0.04 * hl
        lh *= f
        la *= boost
        info.update({"home_factor": round(f, 3), "opp_boost_away": round(boost, 3),
                     "applied": True, "tired_side": "home",
                     "reason": f"local cargado (load {hl:.2f} vs {al:.2f})"})
    else:
        f = 1.0 - 0.05 * al
        boost = 1.0 + 0.04 * al
        la *= f
        lh *= boost
        info.update({"away_factor": round(f, 3), "opp_boost_home": round(boost, 3),
                     "applied": True, "tired_side": "away",
                     "reason": f"visitante cargado (load {al:.2f} vs {hl:.2f})"})
    return clamp(lh, 0.05, 5.0), clamp(la, 0.05, 5.0), info


def validate_fatigue_walk_forward(matches: List[Dict[str, Any]], prepped: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Valida el ajuste de carga: Brier 1X2 en el ultimo 30% con vs sin ajuste.

    matches/prepped deben venir alineados cronologicamente (mismos partidos).
    Se activa solo si el ajuste mejora el Brier fuera de muestra.
    """
    if len(matches) < 60 or len(prepped) != len(matches):
        return {"activated": False, "reason": "muestra insuficiente", "n": len(matches)}
    from datetime import date as _date
    hist: Dict[str, list] = {}
    euro_hist: Dict[str, list] = {}
    UE = {"CL", "EL", "ECL"}
    rows = []
    for m, p in zip(matches, prepped):
        try:
            d = _date.fromisoformat(str(m.get("date") or "")[:10])
        except Exception:
            continue
        hi = fatigue_load(hist.get(m["home"], []), d, euro_hist.get(m["home"], []))
        ai = fatigue_load(hist.get(m["away"], []), d, euro_hist.get(m["away"], []))
        lh, la, _info = apply_fatigue_load(float(p["lam_h"]), float(p["lam_a"]), hi, ai)
        rows.append((p, lh, la))
        hist.setdefault(m["home"], []).append(d)
        hist.setdefault(m["away"], []).append(d)
        if str(m.get("competition") or "") in UE:
            euro_hist.setdefault(m["home"], []).append(d)
            euro_hist.setdefault(m["away"], []).append(d)
    if len(rows) < 40:
        return {"activated": False, "reason": "muestra insuficiente tras alinear", "n": len(rows)}
    split = int(len(rows) * 0.7)
    test = rows[split:]

    def _brier(adjusted: bool) -> float:
        tot = 0.0
        for (p, lh_adj, la_adj) in test:
            lh = lh_adj if adjusted else float(p["lam_h"])
            la = la_adj if adjusted else float(p["lam_a"])
            pr = market_probabilities(dixon_coles_matrix(lh, la, rho=0.0, max_goals=8))["1X2"]
            outc = "home" if p["hg"] > p["ag"] else "draw" if p["hg"] == p["ag"] else "away"
            tot += _rps_1x2(pr, outc)
        return tot / len(test) if test else 0.0

    b_base = _brier(False)
    b_adj = _brier(True)
    gain = round(b_base - b_adj, 4)
    return {"activated": bool(gain > 0), "brier_base": round(b_base, 4),
            "brier_adj": round(b_adj, 4), "brier_gain": gain, "n_test": len(test)}


def _fatigue_factor(days_ago: Optional[int]) -> float:
    """Factor de fatiga por descanso reciente (1.0 = sin penalizacion)."""
    if days_ago is None:
        return 1.0
    d = int(days_ago)
    if d <= 2:
        return 0.93
    if d == 3:
        return 0.96
    if d == 4:
        return 0.985
    return 1.0


def apply_congestion(lam_home: float, lam_away: float,
                     home_days_ago: Optional[int], away_days_ago: Optional[int]
                     ) -> Tuple[float, float, Dict[str, Any]]:
    """Ajuste pequeno y acotado por congestión de calendario.

    Solo actua con diferencia clara de descanso (>=3 dias entre equipos):
    penaliza el lambda del equipo mas cansado (max -7%) y bonifica el del
    rival como mucho +6% (traduce peor capacidad defensiva del cansado).
    Sin historial o con descanso similar no toca nada. Nunca ajusta al alza
    al equipo cansado ni supera los topes: sin overfitting por diseno.
    """
    info: Dict[str, Any] = {
        "home_days_ago": home_days_ago, "away_days_ago": away_days_ago,
        "home_factor": 1.0, "away_factor": 1.0,
        "opponent_boost_home": 1.0, "opponent_boost_away": 1.0,
        "applied": False, "tired_side": None, "reason": "sin diferencia clara de descanso",
    }
    lh, la = float(lam_home), float(lam_away)
    if home_days_ago is None or away_days_ago is None:
        info["reason"] = "sin historial de descanso para ambos equipos"
        return lh, la, info
    hd, ad = int(home_days_ago), int(away_days_ago)
    if abs(hd - ad) < 3:
        return lh, la, info
    if hd < ad:
        f = _fatigue_factor(hd)
        boost = min(1.06, 1.0 + (1.0 - f))
        lh *= f
        la *= boost
        info.update({"home_factor": round(f, 3), "opponent_boost_away": round(boost, 3),
                     "applied": f < 1.0, "tired_side": "home",
                     "reason": f"local con {hd}d de descanso vs visitante {ad}d"})
    else:
        f = _fatigue_factor(ad)
        boost = min(1.06, 1.0 + (1.0 - f))
        la *= f
        lh *= boost
        info.update({"away_factor": round(f, 3), "opponent_boost_home": round(boost, 3),
                     "applied": f < 1.0, "tired_side": "away",
                     "reason": f"visitante con {ad}d de descanso vs local {hd}d"})
    return clamp(lh, 0.05, 5.0), clamp(la, 0.05, 5.0), info


def summarize_evaluations(rows: List[Dict[str, Any]], as_of: Optional[str] = None) -> List[Dict[str, Any]]:
    """Metricas por (competicion, mercado) sobre picks liquidados.

    Cada fila: {competition, market, prob, result(win/loss/push), clv_pct,
    profit_units, eval_date}. Ventana temporal estricta: solo filas con
    eval_date <= as_of (nunca futuras: sin leakage ni shuffling). Pushes se
    cuentan pero quedan fuera de Brier/LogLoss/ECE e hit-rate.
    """
    def _group_key(r):
        return (str(r.get("competition") or "?"), str(r.get("market") or "?"))

    groups: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for r in rows:
        if as_of and str(r.get("eval_date") or "")[:10] > str(as_of)[:10]:
            continue
        groups.setdefault(_group_key(r), []).append(r)
    out: List[Dict[str, Any]] = []
    for (comp, market), items in sorted(groups.items()):
        decided = [r for r in items if r.get("result") in ("win", "loss")]
        probs = [float(r["prob"]) for r in decided if r.get("prob") is not None]
        outcomes = [1 if r["result"] == "win" else 0 for r in decided if r.get("prob") is not None]
        clvs = [float(r["clv_pct"]) for r in items if r.get("clv_pct") is not None]
        wins = sum(1 for r in decided if r["result"] == "win")
        out.append({
            "competition": comp, "market": market,
            "n": len(items), "n_decided": len(decided),
            "wins": wins, "losses": len(decided) - wins,
            "pushes": sum(1 for r in items if r.get("result") == "push"),
            "hit_rate": (round(wins / len(decided), 4) if decided else None),
            "brier": brier_score(probs, outcomes),
            "logloss": log_loss(probs, outcomes),
            "ece": expected_calibration_error(probs, outcomes),
            "avg_clv_pct": (round(sum(clvs) / len(clvs), 2) if clvs else None),
            "n_clv": len(clvs),
            "profit_units": round(sum(float(r.get("profit_units") or 0.0) for r in items), 2),
            "last_eval_date": max((str(r.get("eval_date") or "")[:10] for r in items), default=None),
        })
    return out


def estimate_rho_walk_forward(matches: List[Dict[str, Any]], xi: float = DEFAULT_XI) -> Dict[str, Any]:
    """MLE walk-forward de rho (Dixon-Coles) por liga.

    Entrada cronologica [{date, home, away, hg, ag}]. Lambdas pre-partido por
    ventana expansiva ponderada (xi); rho se elige por MLE en el primer 70%
    y SOLO se activa si mejora el log-loss del ultimo 30% frente a rho=0.
    """
    from datetime import date as _date

    parsed = []
    for m in matches or []:
        try:
            d = _date.fromisoformat(str(m.get("date") or "")[:10])
            parsed.append((d, str(m.get("home")), str(m.get("away")), int(m["hg"]), int(m["ag"])))
        except Exception:
            continue
    parsed.sort(key=lambda x: x[0])
    if len(parsed) < 40:
        return {"rho": 0.0, "activated": False, "reason": "muestra insuficiente", "n": len(parsed)}
    # Estado expansivo por equipo: [peso, gf_w, ga_w, n_jugados, ultima_fecha]
    state: Dict[str, list] = {}
    tot_hg = tot_ag = 0.0
    league_n = 0
    prepped: List[Tuple[float, float, int, int]] = []

    def _lam(team: str, is_home: bool, avg_h: float, avg_a: float) -> float:
        st = state.get(team)
        lg_scored = avg_h if is_home else avg_a
        lg_conc = avg_a if is_home else avg_h
        if not st or st[0] <= 0:
            return lg_scored
        gf_avg = st[1] / st[0]
        att = (st[3] * (gf_avg / lg_scored) + 6.0 * 1.0) / (st[3] + 6.0)
        return lg_scored * att

    def _def_factor(team: str, is_home: bool, avg_h: float, avg_a: float) -> float:
        st = state.get(team)
        lg_conc = avg_a if is_home else avg_h
        if not st or st[0] <= 0:
            return 1.0
        ga_avg = st[2] / st[0]
        return (st[3] * (ga_avg / lg_conc) + 6.0 * 1.0) / (st[3] + 6.0)

    for (d, home, away, hg, ag) in parsed:
        avg_h = (tot_hg / league_n) if league_n >= 10 else LEAGUE_AVG_HOME_GOALS
        avg_a = (tot_ag / league_n) if league_n >= 10 else LEAGUE_AVG_AWAY_GOALS
        lam_h = clamp(avg_h * (_lam(home, True, avg_h, avg_a) / avg_h) * _def_factor(away, False, avg_h, avg_a), 0.05, 5.0)
        lam_a = clamp(avg_a * (_lam(away, False, avg_h, avg_a) / avg_a) * _def_factor(home, True, avg_h, avg_a), 0.05, 5.0)
        prepped.append((lam_h, lam_a, hg, ag))
        for team, gf, ga in ((home, hg, ag), (away, ag, hg)):
            st = state.setdefault(team, [0.0, 0.0, 0.0, 0, None])
            if st[4] is not None:
                decay = math.exp(-float(xi) * max(0, (d - st[4]).days))
                st[0] *= decay
                st[1] *= decay
                st[2] *= decay
            st[0] += 1.0
            st[1] += float(gf)
            st[2] += float(ga)
            st[3] += 1
            st[4] = d
        tot_hg += hg
        tot_ag += ag
        league_n += 1

    split = int(len(prepped) * 0.7)

    def _ll(segment, rho: float) -> float:
        total = 0.0
        for lam_h, lam_a, hg, ag in segment:
            mat = dixon_coles_matrix(lam_h, lam_a, rho=rho, max_goals=8)
            p = mat[min(hg, 8)][min(ag, 8)]
            total += math.log(max(p, 1e-12))
        return total

    grid = [round(-0.20 + 0.025 * i, 3) for i in range(13)]
    train, test = prepped[:split], prepped[split:]
    best_rho = max(grid, key=lambda r: _ll(train, r))
    gain = _ll(test, best_rho) - _ll(test, 0.0)
    activated = bool(best_rho != 0.0 and gain > 0)
    return {"rho": float(best_rho if activated else 0.0), "activated": activated,
            "best_rho_train": float(best_rho), "ll_gain_test": round(gain, 2), "n": len(parsed)}


CIRCUIT_BREAKER_MIN_N = 60
CIRCUIT_BREAKER_ECE_TRIGGER = 0.06
CIRCUIT_BREAKER_ECE_CAUTION = 0.04
CIRCUIT_BREAKER_CLV_TRIGGER = -3.0
GLOBAL_PAUSE_MIN_N = 150
GLOBAL_PAUSE_BRIER_RATIO = 1.15


def circuit_breaker(ece: Optional[float], avg_clv_pct: Optional[float], n: int,
                    min_n: int = CIRCUIT_BREAKER_MIN_N,
                    brier_ratio: Optional[float] = None) -> Dict[str, Any]:
    """Cautela por (liga, mercado) en ventana reciente de picks:
    paused (factor 0) si Brier global >1.15x el de mercado con n>=150;
    triggered (x0.25) si ECE>0.06 o CLV<=-3% con n>=60;
    caution (x0.5) si ECE>0.04 o CLV<0; sin muestra no penaliza."""
    n = int(n or 0)
    if brier_ratio is not None and n >= GLOBAL_PAUSE_MIN_N and float(brier_ratio) > GLOBAL_PAUSE_BRIER_RATIO:
        return {"status": "paused", "stake_factor": 0.0, "sufficient": True,
                "reasons": [f"Brier global {float(brier_ratio):.2f}x el de mercado (>1.15) con n={n}: pausa"]}
    if n < int(min_n or 0):
        return {"status": "insufficient", "stake_factor": 1.0, "sufficient": False,
                "reasons": [f"muestra insuficiente (n={n} < {min_n})"]}
    reasons: List[str] = []
    triggered = False
    caution = False
    if ece is not None and float(ece) > CIRCUIT_BREAKER_ECE_TRIGGER:
        triggered = True
        reasons.append(f"ECE alto ({float(ece):.3f} > 0.06)")
    if avg_clv_pct is not None and float(avg_clv_pct) <= CIRCUIT_BREAKER_CLV_TRIGGER:
        triggered = True
        reasons.append(f"CLV negativo persistente ({float(avg_clv_pct):+.2f}% <= -3%)")
    if ece is not None and float(ece) > CIRCUIT_BREAKER_ECE_CAUTION and not triggered:
        reasons.append(f"ECE elevado ({float(ece):.3f})")
        caution = True
    if avg_clv_pct is not None and float(avg_clv_pct) < 0 and not triggered:
        reasons.append(f"CLV negativo ({float(avg_clv_pct):+.2f}%)")
        caution = True
    if triggered:
        return {"status": "triggered", "stake_factor": 0.25, "sufficient": True, "reasons": reasons}
    if caution:
        return {"status": "caution", "stake_factor": 0.5, "sufficient": True, "reasons": reasons}
    return {"status": "ok", "stake_factor": 1.0, "sufficient": True, "reasons": []}


# Correlaciones base entre selecciones del mismo partido (fallback si la
# liga no tiene >=200 finales para estimacion empirica en BD).
BASE_CORR: Dict[Tuple[str, str], float] = {
    ("OU:over", "BTTS:yes"): 0.60, ("OU:under", "BTTS:no"): 0.60,
    ("1X2:home", "OU:over"): 0.40, ("1X2:away", "OU:over"): 0.35,
    ("1X2:home", "BTTS:yes"): 0.15, ("1X2:away", "BTTS:yes"): 0.15,
    ("OU:over", "BTTS:no"): -0.55, ("OU:under", "BTTS:yes"): -0.55,
    ("1X2:home", "OU:under"): -0.35, ("1X2:away", "OU:under"): -0.35,
    ("1X2:home", "BTTS:no"): -0.15, ("1X2:away", "BTTS:no"): -0.15,
    ("1X2:draw", "OU:under"): 0.30, ("1X2:draw", "BTTS:no"): 0.35,
    ("1X2:draw", "OU:over"): -0.30, ("1X2:draw", "BTTS:yes"): -0.35,
    ("DNB:home", "OU:over"): 0.35, ("DNB:away", "OU:over"): 0.30,
    ("AH:home", "OU:over"): 0.30, ("AH:away", "OU:over"): 0.25,
}
LAMBDA_CORR = 0.45


def _corr_pair(a: str, b: str, empirical: Optional[Dict[str, float]] = None) -> float:
    if empirical:
        v = empirical.get(f"{a}|{b}")
        if v is None:
            v = empirical.get(f"{b}|{a}")
        if v is not None:
            try:
                return float(v)
            except Exception:
                pass
    return float(BASE_CORR.get((a, b), BASE_CORR.get((b, a), 0.0)))


GOALS_MARKETS = ("OU", "BTTS")
RESULT_MARKETS = ("1X2", "DC", "DNB", "AH")


PICK_MARKETS = ("OU", "BTTS", "DNB", "AH", "1X2", "DC")
QUALITY_MIN_EV_PCT = 3.0        # EV neto minimo para que un candidato sea "convincing"
QUALITY_MIN_EDGE_CONS_PP = 1.5  # ventaja conservadora minima vs Shin/Power (pp)
TRAP_EXTREME_PP = 15.0          # friccion modelo-mercado >=15pp: partido trampa, descartar
TRAP_CAUTION_PP = 10.0          # friccion >=10pp: cautela, stake x0.5


def select_top_pick(rows: List[Dict[str, Any]],
                    breakers: Optional[Dict[str, Dict[str, Any]]] = None,
                    corr_matrix: Optional[Dict[str, float]] = None,
                    max_odds: float = MAX_PICK_ODDS,
                    steam_map: Optional[Dict[str, float]] = None,
                    ctx: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Maximo 1 solo pick por partido, anti-correlacion y solidez de cuota.

    Candidatos validos: EV neto (Shin, control Power via edge_cons_pp>=0.5),
    cuota en [1.36, max_odds=2.30] (-278..+130), accion != veto y breaker no
    pausado. Excepcion BTTS sin cuota: Ambos Marcan Si/No con prob. del
    modelo >=60%, sin EV ni cuota (nunca se inventan: ev_pct queda en None
    y el proxy (prob-0.5)*100 solo ordena el ranking interno). Todos los
    candidatos aprobados compiten en un pool unico con el mismo peso de
    mercado: sin jerarquia por cuota (1.86-2.30 y BTTS sin cuota >=60%
    no se descartan por existir opciones <=1.85).
    Score final = score anti-correlacion x probabilidad estimada
    (solidez): edge_i - 0.45*sum_j|corr(i,j)|*max(edge_j,0), luego
    x prob_i para preferir opciones probables y contenidas sobre cuotas
    largas de baja probabilidad. Sin candidatos -> None (sin forzar)."""
    def _breaker_for(market: str) -> Dict[str, Any]:
        if not breakers:
            return {}
        _g = breakers.get("*") or {}
        try:
            if float(_g.get("stake_factor", 1.0)) <= 0.0:
                return _g  # pausa global manda sobre el breaker de mercado
        except Exception:
            pass
        return breakers.get(str(market or "")) or _g or {}

    eligible = []
    for r in rows:
        _no_odds_btts = (r.get("market") == "BTTS" and r.get("odds") is None)
        if not _no_odds_btts:
            # Gate de calidad: EV convincente y ventaja consistente minima.
            if r.get("ev_pct") is None or float(r.get("ev_pct") or 0.0) < QUALITY_MIN_EV_PCT:
                continue
            if r.get("odds") is None or not (MAX_FAVORITE_DECIMAL <= float(r["odds"]) <= float(max_odds)):
                continue
        else:
            # BTTS modelo-only: sin cuota ni EV; respaldo = prob. del modelo.
            if float(r.get("prob") or 0.0) < BTTS_NO_ODDS_MIN_PROB:
                continue
        if r.get("market") not in PICK_MARKETS or r.get("action") == "veto":
            continue
        if r.get("edge_cons_pp") is not None and float(r["edge_cons_pp"]) < QUALITY_MIN_EDGE_CONS_PP:
            continue
        # Partido trampa: friccion extrema entre prob. cruda del modelo y fair Shin.
        _praw = r.get("p_model_raw")
        _fair = r.get("fair_shin")
        if _praw is not None and _fair is not None and abs(float(_praw) - float(_fair)) * 100.0 >= TRAP_EXTREME_PP:
            continue
        # Anti-steam: caida >=8% desde la apertura -> descartar; subida >5% -> cautela.
        _open = (steam_map or {}).get(f"{r.get('market')}:{r.get('selection')}")
        if _open and r.get("odds") is not None:
            try:
                _delta = (float(r["odds"]) - float(_open)) / float(_open)
            except Exception:
                _delta = 0.0
            if _delta < -0.08:
                continue
        _b = _breaker_for(str(r.get("market") or ""))
        try:
            _bf = float(_b.get("stake_factor", 1.0))
        except Exception:
            _bf = 1.0
        if _bf <= 0.0:
            continue  # breaker pausado (global o de mercado): sin apuesta
        eligible.append(r)
    if not eligible:
        return None
    # Igualdad de prioridad: pool unico, sin exclusion por banda <=1.85.
    # Mandan los filtros ya aplicados (trampa, anti-steam, breaker, piso/
    # techo y BTTS >=60% sin cuota) y el score anti-correlacion x prob.

    def _edge(r) -> float:
        if r.get("ev_pct") is not None:
            return float(r.get("ev_pct") or 0.0)
        # Solo BTTS sin cuota llega aqui con ev None: proxy de ranking
        # (pp sobre 50%), nunca el EV publicado del pick.
        if r.get("market") == "BTTS" and r.get("odds") is None:
            return max(0.0, (float(r.get("prob") or 0.5) - 0.5) * 100.0)
        return 0.0

    def _corr_score(i: int) -> float:
        ri = eligible[i]
        ki = f"{ri.get('market')}:{ri.get('selection')}"
        penalty = 0.0
        for j, rj in enumerate(eligible):
            if j == i:
                continue
            kj = f"{rj.get('market')}:{rj.get('selection')}"
            penalty += abs(_corr_pair(ki, kj, corr_matrix)) * max(_edge(rj), 0.0)
        return _edge(ri) - LAMBDA_CORR * penalty

    _profile = (ctx or {}).get("script_profile")
    _lam_diff_ctx = (ctx or {}).get("lam_diff")

    def _score(i: int) -> float:
        # Solidez: (score anti-correlacion + coherencia de guion) x probabilidad.
        adj = script_coherence_adj(eligible[i], _profile, _lam_diff_ctx)
        return (_corr_score(i) + adj) * float(eligible[i].get("prob") or 0.0)

    best_i = max(range(len(eligible)), key=lambda i: (_score(i), _edge(eligible[i]), float(eligible[i].get("prob") or 0.0)))
    best = eligible[best_i]
    out = dict(best)
    out["pool"] = "goles" if best.get("market") in GOALS_MARKETS else "resultado"
    out["corr_score"] = round(_corr_score(best_i), 2)
    out["score"] = round(_score(best_i), 2)
    out["script_profile"] = _profile
    out["coherence_adj"] = round(script_coherence_adj(best, _profile, _lam_diff_ctx), 2)
    out["max_odds"] = float(max_odds)
    _b = _breaker_for(str(best.get("market") or ""))
    try:
        _bf = float(_b.get("stake_factor", 1.0))
    except Exception:
        _bf = 1.0
    out["breaker_factor"] = round(_bf, 3)
    out["breaker_status"] = _b.get("status")
    _steam_factor = 1.0
    _open_best = (steam_map or {}).get(f"{best.get('market')}:{best.get('selection')}")
    if _open_best and best.get("odds") is not None:
        try:
            _delta = (float(best["odds"]) - float(_open_best)) / float(_open_best)
        except Exception:
            _delta = 0.0
        out["steam_delta_pct"] = round(_delta * 100.0, 1)
        out["open_odds"] = float(_open_best)
        if _delta > 0.05:
            _steam_factor = 0.5
            out["steam_caution"] = True
    _trap_factor = 1.0
    _praw_b = best.get("p_model_raw")
    _fair_b = best.get("fair_shin")
    if _praw_b is not None and _fair_b is not None:
        _fric = abs(float(_praw_b) - float(_fair_b)) * 100.0
        out["trap_delta_pp"] = round(_fric, 1)
        if _fric >= TRAP_CAUTION_PP:
            _trap_factor = 0.5
            out["trap_caution"] = True
    _no_odds_model = (best.get("market") == "BTTS" and best.get("odds") is None)
    out["no_odds_model"] = bool(_no_odds_model)
    out["odds_required"] = not _no_odds_model
    if _no_odds_model:
        # Sin cuota no hay Kelly: stake plano de 1 unidad, modulado por
        # breaker/stake_factor (steam/trap no aplican sin mercado).
        out["stake_units"] = round(BTTS_NO_ODDS_STAKE_UNITS * float(best.get("stake_factor") or 0.0) * _bf, 2)
    else:
        out["stake_units"] = round(float(best.get("kelly") or 0.0) * float(best.get("stake_factor") or 0.0) * _bf * _steam_factor * _trap_factor * 100.0, 2)
    out["reasons"] = pick_reasons(best, ctx)
    return out


def select_two_picks(rows: List[Dict[str, Any]],
                     breakers: Optional[Dict[str, Dict[str, Any]]] = None,
                     corr_matrix: Optional[Dict[str, float]] = None,
                     steam_map: Optional[Dict[str, float]] = None,
                     ctx: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Total con valor obligatorio y, si califica, un secundario con valor."""
    rows = list(rows or [])

    def _valid_total_pair(row: Dict[str, Any]) -> bool:
        selection = str(row.get("selection") or "")
        opposite = "under" if selection == "over" else "over" if selection == "under" else ""
        if not opposite or row.get("line") is None:
            return False
        try:
            odds = float(row.get("odds"))
            probability = float(row.get("prob") or 0.0)
        except (TypeError, ValueError):
            return False
        if odds <= 1.0 or float(row.get("ev_pct") or 0.0) <= 0.0:
            return False
        for other in rows:
            if other.get("market") != "OU" or other.get("selection") != opposite:
                continue
            try:
                other_odds = float(other.get("odds"))
                other_line = float(other.get("line"))
                if other_odds <= 1.0 or abs(float(row["line"]) - other_line) > 1e-6:
                    continue
                implied = 1.0 / odds
                other_implied = 1.0 / other_odds
                return probability > implied / (implied + other_implied)
            except (TypeError, ValueError):
                continue
        return False

    totals = [
        row for row in rows
        if row.get("market") == "OU" and _valid_total_pair(row)
    ]
    total = select_top_pick(
        totals, breakers=breakers, corr_matrix=corr_matrix,
        steam_map=steam_map, ctx=ctx,
    )
    if total is None:
        total_candidates = [
            row for row in rows
            if row.get("market") == "OU"
            and row.get("selection") in ("over", "under")
            and row.get("line") is not None
            and 0.0 < float(row.get("prob") or 0.0) < 1.0
            and str(row.get("action") or "").lower() != "veto"
        ]
        total = max(total_candidates, key=lambda row: float(row.get("prob") or 0.0), default=None)
        if total is not None:
            total = {**total, "informational": True, "pool": "goles"}
            total["pick_status"] = (
                "Total obligatorio · Cuota/EV pendiente"
                if total.get("odds") is None
                else "Total obligatorio · Informativo (-EV)"
            )
    if total is None:
        # Fallback amplio: sin candidato Total/OU valido, tomar el mejor
        # candidato de CUALQUIER mercado (excluyendo veto) como pick primario
        # informativo. Nunca se muestra un pick con action="veto" como principal.
        any_candidates = [
            row for row in rows
            if 0.0 < float(row.get("prob") or 0.0) < 1.0
            and str(row.get("action") or "").lower() != "veto"
        ]
        total = max(any_candidates, key=lambda row: float(row.get("prob") or 0.0), default=None)
        if total is not None:
            total = {**total, "informational": True,
                     "pool": "goles" if str(total.get("market") or "") in GOALS_MARKETS else "resultado"}
            total["pick_status"] = (
                "Modelo sin cuota (Informativo)"
                if total.get("odds") is None
                else "Modelo en vivo · Informativo (-EV)"
            )
        if total is None:
            return []

    _total_key = (str(total.get("market") or ""), str(total.get("selection") or ""))
    secondary_rows = [
        row for row in rows
        if (str(row.get("market") or ""), str(row.get("selection") or "")) != _total_key
        and row.get("market") != "OU"
        and 0.0 < float(row.get("prob") or 0.0) < 1.0
    ]
    secondary = select_top_pick(
        secondary_rows, breakers=breakers, corr_matrix=corr_matrix,
        steam_map=steam_map, ctx=ctx,
    )
    if secondary is None:
        secondary = max(
            [r for r in secondary_rows if str(r.get("action") or "").lower() != "veto"],
            key=lambda row: float(row.get("prob") or 0.0), default=None,
        )
    if secondary is not None and secondary.get("action") == "veto":
        secondary = None
    if secondary is not None and secondary.get("ev_pct") is not None and float(secondary["ev_pct"]) <= 0:
        secondary = {**secondary, "informational": True,
                     "pool": "goles" if str(secondary.get("market") or "") in GOALS_MARKETS else "resultado",
                     "pick_status": "Secundario · Informativo (-EV)"}
    elif secondary is not None and secondary.get("odds") is None:
        secondary = {**secondary, "informational": True,
                     "pool": "goles" if str(secondary.get("market") or "") in GOALS_MARKETS else "resultado",
                     "pick_status": "Secundario · Cuota/EV pendiente"}
    return [total] + ([secondary] if secondary else [])


# --------------------------------------------------------------------------
def _pool_pair(pa: float, pb: float, fa: float, fb: float, w: float) -> Tuple[float, float]:
    """Pooling logaritmico de un par que suma masa constante (preserva pa+pb)."""
    mass = float(pa) + float(pb)
    if mass <= 0 or w <= 0:
        return float(pa), float(pb)
    sa = (max(float(pa), 1e-9) ** (1.0 - w)) * (max(float(fa), 1e-9) ** w)
    sb = (max(float(pb), 1e-9) ** (1.0 - w)) * (max(float(fb), 1e-9) ** w)
    tot = sa + sb
    if tot <= 0:
        return float(pa), float(pb)
    return mass * sa / tot, mass * sb / tot


def apply_market_pooling(probs: Dict[str, Any], odds_map: Dict[str, Any], w: float) -> Dict[str, Any]:
    """Mezcla logaritmica modelo-mercado: p' ∝ p_modelo^(1-w) · p_shin^w por
    grupo de mercado con cuotas completas y booksum sano. Sin cuota real en
    un grupo, ese grupo queda intacto (nunca se inventa cuota)."""
    if not w or float(w) <= 0:
        return probs
    out = dict(probs)
    # 1X2 (3 vias)
    o = odds_map.get("1X2") or {}
    if o.get("home") and o.get("draw") and o.get("away"):
        fair = devig_shin([o["home"], o["draw"], o["away"]])
        if fair:
            cur = out["1X2"]
            keys = ["home", "draw", "away"]
            vals = [max(float(cur[k]), 1e-9) ** (1.0 - w) * max(float(fv), 1e-9) ** w for k, fv in zip(keys, fair)]
            tot = sum(vals)
            new = {k: v / tot for k, v in zip(keys, vals)}
            out["1X2"] = new
            out["double_chance"] = {"1X": new["home"] + new["draw"], "12": new["home"] + new["away"],
                                    "X2": new["draw"] + new["away"]}
            denom = new["home"] + new["away"]
            out["dnb"] = {"home": new["home"] / denom if denom > 0 else 0.5,
                          "away": new["away"] / denom if denom > 0 else 0.5}
    # BTTS (2 vias)
    ob = odds_map.get("BTTS") or {}
    if ob.get("yes") and ob.get("no"):
        fair = devig_shin([ob["yes"], ob["no"]])
        if fair:
            y, n = _pool_pair(out["btts"]["yes"], out["btts"]["no"], fair[0], fair[1], float(w))
            out["btts"] = {"yes": y, "no": n}
    # DNB (2 vias, sobre probs ya ajustadas si 1X2 se mezclo)
    od = odds_map.get("DNB") or {}
    if od.get("home") and od.get("away"):
        fair = devig_shin([od["home"], od["away"]])
        if fair:
            h, a = _pool_pair(out["dnb"]["home"], out["dnb"]["away"], fair[0], fair[1], float(w))
            out["dnb"] = {"home": h, "away": a}
    return out


def walk_forward_lambdas(matches: List[Dict[str, Any]], xi: float = DEFAULT_XI,
                         xi_sot: float = 0.002) -> List[Dict[str, Any]]:
    """Lambdas y features pre-partido por ventana expansiva (sin leakage).

    Entrada cronologica [{date,home,away,hg,ag,sot_h?,sot_a?}]. Devuelve por
    partido: lam_base (goles, xi), lam_proxy (kappa*SoT), kappa_h/a vigentes,
    elo_pre, sot rates y descanso de cada equipo antes del partido.
    """
    from datetime import date as _date

    parsed = []
    for m in matches or []:
        try:
            d = _date.fromisoformat(str(m.get("date") or "")[:10])
            parsed.append((d, str(m.get("home")), str(m.get("away")), int(m["hg"]), int(m["ag"]),
                           m.get("sot_h"), m.get("sot_a")))
        except Exception:
            continue
    parsed.sort(key=lambda x: x[0])
    state: Dict[str, list] = {}  # team -> [w, gf_w, ga_w, n, last_date, sot_w, sot_n_w]
    tot_hg = tot_ag = 0.0
    league_n = 0
    # Kappa global ponderado (prior: 0.30 goles/tiro, pseudo 90 tiros)
    g_goals_h = g_goals_a = 0.0
    g_sot_h = g_sot_a = 0.0
    elo: Dict[str, float] = {}
    out: List[Dict[str, Any]] = []
    for (d, home, away, hg, ag, sot_h, sot_a) in parsed:
        avg_h = (tot_hg / league_n) if league_n >= 10 else LEAGUE_AVG_HOME_GOALS
        avg_a = (tot_ag / league_n) if league_n >= 10 else LEAGUE_AVG_AWAY_GOALS

        def _team_lams(team: str, is_home: bool):
            st = state.get(team)
            lg_scored = avg_h if is_home else avg_a
            lg_conc = avg_a if is_home else avg_h
            if not st or st[0] <= 0:
                return lg_scored, 1.0, None, 0
            gf = st[1] / st[0]
            ga = st[2] / st[0]
            att = (st[3] * (gf / lg_scored) + 6.0) / (st[3] + 6.0)
            dfn = (st[3] * (ga / lg_conc) + 6.0) / (st[3] + 6.0)
            sot_rate = (st[5] / st[6]) if st[6] > 0 else None
            return lg_scored * att, dfn, sot_rate, st[3]

        lam_h_att, _dfh, sot_h_rate, _nh = _team_lams(home, True)
        lam_a_att, _dfa, sot_a_rate, _na = _team_lams(away, False)
        # Defensa del rival: factor defensivo del oponente sobre su lambda.
        _lh_def = state.get(away)
        _la_def = state.get(home)
        def _dfactor(st, lg_conc):
            if not st or st[0] <= 0:
                return 1.0
            return (st[3] * ((st[2] / st[0]) / lg_conc) + 6.0) / (st[3] + 6.0)
        lam_h = clamp(avg_h * (lam_h_att / avg_h) * _dfactor(_la_def, avg_h), 0.05, 5.0)
        lam_a = clamp(avg_a * (lam_a_att / avg_a) * _dfactor(_lh_def, avg_a), 0.05, 5.0)
        kappa_h = (g_goals_h + 0.30 * 90.0) / (g_sot_h + 90.0)
        kappa_a = (g_goals_a + 0.30 * 90.0) / (g_sot_a + 90.0)
        lam_proxy_h = clamp(kappa_h * sot_h_rate, 0.05, 5.0) if sot_h_rate is not None else None
        lam_proxy_a = clamp(kappa_a * sot_a_rate, 0.05, 5.0) if sot_a_rate is not None else None
        def _rest(team):
            st = state.get(team)
            if not st or st[4] is None:
                return None
            return (d - st[4]).days
        out.append({
            "date": d.isoformat(), "home": home, "away": away, "hg": hg, "ag": ag,
            "lam_h": lam_h, "lam_a": lam_a,
            "lam_proxy_h": lam_proxy_h, "lam_proxy_a": lam_proxy_a,
            "kappa_h": round(kappa_h, 4), "kappa_a": round(kappa_a, 4),
            "sot_rate_h": sot_h_rate, "sot_rate_a": sot_a_rate,
            "elo_h": elo.get(home, ELO_START_LAMBDA), "elo_a": elo.get(away, ELO_START_LAMBDA),
            "rest_h": _rest(home), "rest_a": _rest(away),
        })
        # Actualizar estados con decaimiento temporal.
        if league_n > 0:
            pass
        for team, gf, ga, sot in ((home, hg, ag, sot_h), (away, ag, hg, sot_a)):
            st = state.setdefault(team, [0.0, 0.0, 0.0, 0, None, 0.0, 0.0])
            if st[4] is not None:
                days = max(0, (d - st[4]).days)
                dec = math.exp(-float(xi) * days)
                st[0] *= dec
                st[1] *= dec
                st[2] *= dec
                st[5] *= math.exp(-0.002 * days)
                st[6] *= math.exp(-0.002 * days)
            st[0] += 1.0
            st[1] += float(gf)
            st[2] += float(ga)
            st[3] += 1
            st[4] = d
            if sot is not None:
                try:
                    st[5] += float(sot)
                    st[6] += 1.0
                except Exception:
                    pass
        if sot_h is not None and sot_a is not None:
            try:
                g_goals_h += float(hg)
                g_goals_a += float(ag)
                g_sot_h += float(sot_h)
                g_sot_a += float(sot_a)
            except Exception:
                pass
        # Elo expanding (misma formula que recompute_elo).
        rh = elo.get(home, ELO_START_LAMBDA)
        ra = elo.get(away, ELO_START_LAMBDA)
        exp_h = 1.0 / (1.0 + 10.0 ** (-((rh + 65.0) - ra) / 400.0))
        actual = 1.0 if hg > ag else 0.5 if hg == ag else 0.0
        gd = abs(hg - ag)
        mov = 1.0 if gd <= 1 else min(2.5, 1.0 + math.log(gd))
        delta = 20.0 * mov * (actual - exp_h)
        elo[home] = rh + delta
        elo[away] = ra - delta
        tot_hg += hg
        tot_ag += ag
        league_n += 1
    return out


ELO_START_LAMBDA = 1500.0


def fuse_lambdas(lam_base_h: float, lam_base_a: float,
                 lam_proxy_h: Optional[float], lam_proxy_a: Optional[float],
                 alpha: float) -> Tuple[float, float]:
    """Fusion geometrica (log-espacio): lam = lam_base^alpha * lam_proxy^(1-alpha).
    Sin proxy disponible -> base pura (alpha efectivo 1.0)."""
    if alpha >= 1.0 or lam_proxy_h is None or lam_proxy_a is None:
        return float(lam_base_h), float(lam_base_a)
    a = clamp(float(alpha), 0.0, 1.0)
    lh = math.exp(a * math.log(max(float(lam_base_h), 1e-9)) + (1.0 - a) * math.log(max(float(lam_proxy_h), 1e-9)))
    la = math.exp(a * math.log(max(float(lam_base_a), 1e-9)) + (1.0 - a) * math.log(max(float(lam_proxy_a), 1e-9)))
    return clamp(lh, 0.05, 5.0), clamp(la, 0.05, 5.0)


def _rps_1x2(probs: Dict[str, float], outcome: str) -> float:
    order = ["home", "draw", "away"]
    y = {"home": (1.0, 0.0, 0.0), "draw": (0.0, 1.0, 0.0), "away": (0.0, 0.0, 1.0)}[outcome]
    cp = cy = 0.0
    s = 0.0
    for k in range(2):
        cp += float(probs[order[k]])
        cy += y[k]
        s += (cp - cy) ** 2
    return s / 2.0


def estimate_alpha_walk_forward(prepped: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Elige alpha de fusion proxy en el ultimo 30% walk-forward (logloss 1X2)."""
    usable = [p for p in prepped if p.get("lam_proxy_h") is not None and p.get("lam_proxy_a") is not None]
    if len(usable) < 60:
        return {"alpha": 1.0, "activated": False, "n": len(usable), "reason": "muestra insuficiente con SoT"}
    split = int(len(usable) * 0.7)
    test = usable[split:]
    if len(test) < 20:
        return {"alpha": 1.0, "activated": False, "n": len(usable), "reason": "test insuficiente"}

    def _ll(alpha: float) -> float:
        total = 0.0
        for p in test:
            lh, la = fuse_lambdas(p["lam_h"], p["lam_a"], p["lam_proxy_h"], p["lam_proxy_a"], alpha)
            m = dixon_coles_matrix(lh, la, rho=0.0, max_goals=8)
            pr = market_probabilities(m)["1X2"]
            outc = "home" if p["hg"] > p["ag"] else "draw" if p["hg"] == p["ag"] else "away"
            total += math.log(max(float(pr[outc]), 1e-12))
        return total

    grid = [1.0, 0.7, 0.5, 0.3]
    scored = {a: _ll(a) for a in grid}
    best = max(grid, key=lambda a: scored[a])
    gain = scored[best] - scored[1.0]
    activated = bool(best != 1.0 and gain > 0)
    return {"alpha": float(best if activated else 1.0), "activated": activated,
            "best_alpha_test": float(best), "ll_gain_test": round(gain, 2), "n": len(usable)}


def calibrate_pooling_weight(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """w de pooling logaritmico por log-loss en las filas dadas (cronologicas).

    rows: [{p_model:{home,draw,away}, p_fair:{home,draw,away}, outcome}] ya
    en orden temporal; se evalua en el ultimo 30% y se activa el mejor w del
    grid solo si mejora frente a w=0."""
    usable = [r for r in rows if r.get("p_model") and r.get("p_fair") and r.get("outcome")]
    if len(usable) < 50:
        return {"w": 0.20, "activated": False, "n": len(usable), "reason": "muestra insuficiente (default 0.20)"}
    split = int(len(usable) * 0.7)
    test = usable[split:]

    def _ll(w: float) -> float:
        total = 0.0
        for r in test:
            pm, pf = r["p_model"], r["p_fair"]
            vals = []
            for k in ("home", "draw", "away"):
                vals.append((max(float(pm.get(k, 1e-9)), 1e-9) ** (1.0 - w)) * (max(float(pf.get(k, 1e-9)), 1e-9) ** w))
            tot = sum(vals)
            probs = {k: v / tot for k, v in zip(("home", "draw", "away"), vals)}
            total += math.log(max(float(probs[r["outcome"]]), 1e-12))
        return total

    grid = [0.0, 0.10, 0.15, 0.20, 0.25, 0.30]
    scored = {w: _ll(w) for w in grid}
    best = max(grid, key=lambda w: scored[w])
    gain = scored[best] - scored[0.0]
    activated = bool(best > 0 and gain > 0)
    return {"w": float(best if activated else 0.20), "activated": activated,
            "best_w_test": float(best), "ll_gain_test": round(gain, 2), "n": len(usable)}


def fit_l2_calibrator(train_rows: List[Dict[str, Any]], test_rows: List[Dict[str, Any]],
                      l2: float = 1.0, iters: int = 300, lr: float = 0.1) -> Dict[str, Any]:
    """Logistica binaria (local win) con L2 sobre features ya escaladas:
    [logit(p_home_matriz), elo_diff/400, rest_diff_dias/7, sot_diff].
    Se activa solo si mejora el RPS 1X2 fuera de muestra frente a la matriz cruda.
    """
    def _sig(z):
        return 1.0 / (1.0 + math.exp(-clamp(z, -30.0, 30.0)))

    def _rps_with(coef, intercept, rows):
        total = 0.0
        for r in rows:
            p_home_raw = clamp(float(r["p_home"]), 1e-6, 1 - 1e-6)
            if coef is None:
                p_home = p_home_raw
            else:
                logit = math.log(p_home_raw / (1.0 - p_home_raw))
                z = intercept + coef[0] * logit + coef[1] * float(r.get("elo_diff") or 0.0) \
                    + coef[2] * float(r.get("rest_diff") or 0.0) + coef[3] * float(r.get("sot_diff") or 0.0)
                p_home = _sig(z)
            rest = max(1e-9, 1.0 - p_home_raw)
            scale = (1.0 - p_home) / rest if rest > 0 else 0.0
            probs = {"home": p_home, "draw": float(r["p_draw"]) * scale, "away": float(r["p_away"]) * scale}
            total += _rps_1x2(probs, r["outcome"])
        return total / len(rows) if rows else None

    n_train = len(train_rows)
    if n_train < 60 or len(test_rows) < 20:
        return {"activated": False, "coef": None, "intercept": None,
                "reason": "muestra insuficiente", "n_train": n_train, "n_test": len(test_rows)}
    # Normalizar solo la primera columna (logit) no: viene escalada por diseño.
    w = [0.0, 0.0, 0.0, 0.0]
    b = 0.0
    X = []
    y = []
    for r in train_rows:
        p = clamp(float(r["p_home"]), 1e-6, 1 - 1e-6)
        logit = math.log(p / (1.0 - p))
        X.append([logit, float(r.get("elo_diff") or 0.0), float(r.get("rest_diff") or 0.0), float(r.get("sot_diff") or 0.0)])
        y.append(1 if r["outcome"] == "home" else 0)
    for _ in range(iters):
        gw = [0.0, 0.0, 0.0, 0.0]
        gb = 0.0
        for xi, yi in zip(X, y):
            z = b + sum(w[k] * xi[k] for k in range(4))
            err = _sig(z) - yi
            for k in range(4):
                gw[k] += err * xi[k]
            gb += err
        for k in range(4):
            grad = gw[k] / n_train + l2 * w[k] / n_train * 10.0
            w[k] -= lr * grad
        b -= lr * (gb / n_train)
    rps_raw = _rps_with(None, 0.0, test_rows)
    rps_cal = _rps_with(w, b, test_rows)
    gain = (rps_raw - rps_cal) if (rps_raw is not None and rps_cal is not None) else 0.0
    activated = bool(gain > 0)
    return {"activated": activated, "coef": [round(v, 4) for v in w] if activated else None,
            "intercept": round(b, 4) if activated else None,
            "rps_gain_test": round(gain, 4) if gain is not None else None,
            "n_train": n_train, "n_test": len(test_rows)}


def motivation_factor(team_pts: int, remaining_matches: int, leader_pts: int,
                      europe_pts: int, relegation_pts: int) -> float:
    """Factor +-5% solo en ventana final (<=3 partidos restantes) con objetivo
    real a <=3 puntos (titulo/Europa) o riesgo de descenso a <=3 puntos."""
    if int(remaining_matches) > 3:
        return 1.0
    gaps = []
    if team_pts < leader_pts:
        gaps.append(leader_pts - team_pts)
    if team_pts < europe_pts:
        gaps.append(europe_pts - team_pts)
    danger = team_pts - relegation_pts  # margen sobre la zona de descenso
    if gaps and min(gaps) <= 3:
        return 1.05
    if 0 <= danger <= 3:
        return 1.05
    if (not gaps or min(gaps) > 6) and danger > 6:
        return 0.95
    return 1.0


ENGINE_NAME = "Football Intelligence Engine"
ENGINE_VERSION = "1.0"
XI_SOT = 0.002  # decaimiento temporal para tasas de tiros a puerta (por dia)


def walk_forward_lambdas(matches: List[Dict[str, Any]], xi: float = DEFAULT_XI) -> List[Dict[str, Any]]:
    """Lambdas pre-partido por ventana expansiva (sin leakage) + proxy SoT.

    Entrada cronologica [{date,home,away,hg,ag,sot_h?,sot_a?}]. Por partido:
    lam_h/lam_a (goles, xi), lam_proxy_h/a (kappa x tasa SoT encogida, prior
    10 partidos), kappa vigentes, elo previo y dias de descanso de cada equipo.
    """
    from datetime import date as _date

    parsed = []
    for m in matches or []:
        try:
            d = _date.fromisoformat(str(m.get("date") or "")[:10])
            parsed.append((d, str(m.get("home")), str(m.get("away")), int(m["hg"]), int(m["ag"]),
                           m.get("sot_h"), m.get("sot_a")))
        except Exception:
            continue
    parsed.sort(key=lambda x: x[0])
    state: Dict[str, list] = {}  # team -> [w, gf_w, ga_w, n, last_date, sot_w, sot_wt]
    tot_hg = tot_ag = 0.0
    league_n = 0
    g_goals_h = g_goals_a = g_sot_h = g_sot_a = 0.0
    last_league_date = None
    elo: Dict[str, float] = {}
    out: List[Dict[str, Any]] = []

    def _att(team: str, is_home: bool, avg_h: float, avg_a: float) -> float:
        st = state.get(team)
        lg = avg_h if is_home else avg_a
        if not st or st[0] <= 0 or lg <= 0:
            return 1.0
        return (st[3] * ((st[1] / st[0]) / lg) + 6.0) / (st[3] + 6.0)

    def _dfn(team: str, is_home: bool, avg_h: float, avg_a: float) -> float:
        st = state.get(team)
        lgc = avg_a if is_home else avg_h
        if not st or st[0] <= 0 or lgc <= 0:
            return 1.0
        return (st[3] * ((st[2] / st[0]) / lgc) + 6.0) / (st[3] + 6.0)

    def _sot_rate(team: str, league_rate: float) -> Optional[float]:
        st = state.get(team)
        if not st or st[6] <= 0:
            return None
        raw = st[5] / st[6]
        return (st[6] * raw + 10.0 * league_rate) / (st[6] + 10.0)

    for (d, home, away, hg, ag, sot_h, sot_a) in parsed:
        avg_h = (tot_hg / league_n) if league_n >= 10 else LEAGUE_AVG_HOME_GOALS
        avg_a = (tot_ag / league_n) if league_n >= 10 else LEAGUE_AVG_AWAY_GOALS
        league_sot_rate = ((g_sot_h + g_sot_a) / (2.0 * league_n)) if league_n >= 10 and (g_sot_h + g_sot_a) > 0 else 4.5
        lam_h = clamp(avg_h * _att(home, True, avg_h, avg_a) * _dfn(away, False, avg_h, avg_a), 0.05, 5.0)
        lam_a = clamp(avg_a * _att(away, False, avg_h, avg_a) * _dfn(home, True, avg_h, avg_a), 0.05, 5.0)
        kappa_h = (g_goals_h + 0.30 * 90.0) / (g_sot_h + 90.0)
        kappa_a = (g_goals_a + 0.30 * 90.0) / (g_sot_a + 90.0)
        srate_h = _sot_rate(home, league_sot_rate)
        srate_a = _sot_rate(away, league_sot_rate)
        def _rest(team):
            st = state.get(team)
            return (d - st[4]).days if st and st[4] is not None else None
        out.append({
            "date": d.isoformat(), "home": home, "away": away, "hg": hg, "ag": ag,
            "lam_h": lam_h, "lam_a": lam_a,
            "lam_proxy_h": clamp(kappa_h * srate_h, 0.05, 5.0) if srate_h is not None else None,
            "lam_proxy_a": clamp(kappa_a * srate_a, 0.05, 5.0) if srate_a is not None else None,
            "kappa_h": round(kappa_h, 4), "kappa_a": round(kappa_a, 4),
            "sot_rate_h": srate_h, "sot_rate_a": srate_a,
            "elo_h": elo.get(home, 1500.0), "elo_a": elo.get(away, 1500.0),
            "rest_h": _rest(home), "rest_a": _rest(away),
        })
        # Actualizar estados (goles con xi, SoT con xi_sot, kappa global con xi_sot).
        if last_league_date is not None:
            dec_g = math.exp(-float(xi) * max(0, (d - last_league_date).days))
            # El decaimiento por equipo se aplica abajo por equipo; kappa global aqui.
            dec_k = math.exp(-XI_SOT * max(0, (d - last_league_date).days))
            g_goals_h *= dec_k
            g_goals_a *= dec_k
            g_sot_h *= dec_k
            g_sot_a *= dec_k
        for team, gf, ga, sot in ((home, hg, ag, sot_h), (away, ag, hg, sot_a)):
            st = state.setdefault(team, [0.0, 0.0, 0.0, 0, None, 0.0, 0.0])
            if st[4] is not None:
                days = max(0, (d - st[4]).days)
                dec = math.exp(-float(xi) * days)
                st[0] *= dec
                st[1] *= dec
                st[2] *= dec
                dec_s = math.exp(-XI_SOT * days)
                st[5] *= dec_s
                st[6] *= dec_s
            st[0] += 1.0
            st[1] += float(gf)
            st[2] += float(ga)
            st[3] += 1
            st[4] = d
            if sot is not None:
                try:
                    st[5] += float(sot)
                    st[6] += 1.0
                except Exception:
                    pass
        if sot_h is not None and sot_a is not None:
            try:
                g_goals_h += float(hg)
                g_goals_a += float(ag)
                g_sot_h += float(sot_h)
                g_sot_a += float(sot_a)
            except Exception:
                pass
        rh = elo.get(home, 1500.0)
        ra = elo.get(away, 1500.0)
        exp_h = 1.0 / (1.0 + 10.0 ** (-((rh + 65.0) - ra) / 400.0))
        actual = 1.0 if hg > ag else 0.5 if hg == ag else 0.0
        gd = abs(hg - ag)
        mov = 1.0 if gd <= 1 else min(2.5, 1.0 + math.log(gd))
        delta = 20.0 * mov * (actual - exp_h)
        elo[home] = rh + delta
        elo[away] = ra - delta
        tot_hg += hg
        tot_ag += ag
        league_n += 1
        last_league_date = d
    return out


def _rps_1x2(probs: Dict[str, float], outcome: str) -> float:
    order = ["home", "draw", "away"]
    y = {"home": (1.0, 0.0, 0.0), "draw": (0.0, 1.0, 0.0), "away": (0.0, 0.0, 1.0)}[outcome]
    cp = cy = 0.0
    s = 0.0
    for k in range(2):
        cp += float(probs[order[k]])
        cy += y[k]
        s += (cp - cy) ** 2
    return s / 2.0


def estimate_alpha_walk_forward(prepped: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Elige alpha de fusion proxy por log-loss 1X2 en el ultimo 30%.
    alpha=1.0 es solo goles; se activa otro solo si mejora fuera de muestra."""
    usable = [p for p in prepped if p.get("lam_proxy_h") is not None and p.get("lam_proxy_a") is not None]
    if len(usable) < 60:
        return {"alpha": 1.0, "activated": False, "n": len(usable), "reason": "muestra insuficiente con SoT"}
    split = int(len(usable) * 0.7)
    test = usable[split:]
    if len(test) < 20:
        return {"alpha": 1.0, "activated": False, "n": len(usable), "reason": "test insuficiente"}

    def _ll(alpha: float) -> float:
        total = 0.0
        for p in test:
            lh, la = fuse_lambdas(p["lam_h"], p["lam_a"], p["lam_proxy_h"], p["lam_proxy_a"], alpha)
            pr = market_probabilities(dixon_coles_matrix(lh, la, rho=0.0, max_goals=8))["1X2"]
            outc = "home" if p["hg"] > p["ag"] else "draw" if p["hg"] == p["ag"] else "away"
            total += math.log(max(float(pr[outc]), 1e-12))
        return total

    grid = [1.0, 0.7, 0.5, 0.3]
    scored = {a: _ll(a) for a in grid}
    best = max(grid, key=lambda a: scored[a])
    gain = scored[best] - scored[1.0]
    activated = bool(best != 1.0 and gain > 0)
    return {"alpha": float(best if activated else 1.0), "activated": activated,
            "best_alpha_test": float(best), "ll_gain_test": round(gain, 2), "n": len(usable)}


def calibrate_pooling_weight(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """w de pooling logaritmico por log-loss en el ultimo 30% cronologico.

    rows: [{p_model:{home,draw,away}, p_fair:{home,draw,away}, outcome}].
    Sin muestra suficiente devuelve el default de trabajo w=0.20 sin activar."""
    usable = [r for r in rows if r.get("p_model") and r.get("p_fair") and r.get("outcome")]
    if len(usable) < 50:
        return {"w": 0.20, "activated": False, "n": len(usable), "reason": "muestra insuficiente (default 0.20)"}
    split = int(len(usable) * 0.7)
    test = usable[split:]

    def _ll(w: float) -> float:
        total = 0.0
        for r in test:
            pm, pf = r["p_model"], r["p_fair"]
            vals = []
            for k in ("home", "draw", "away"):
                vals.append((max(float(pm.get(k, 1e-9)), 1e-9) ** (1.0 - w)) * (max(float(pf.get(k, 1e-9)), 1e-9) ** w))
            tot = sum(vals)
            probs = {k: v / tot for k, v in zip(("home", "draw", "away"), vals)}
            total += math.log(max(float(probs[r["outcome"]]), 1e-12))
        return total

    grid = [0.0, 0.10, 0.15, 0.20, 0.25, 0.30]
    scored = {w: _ll(w) for w in grid}
    best = max(grid, key=lambda w: scored[w])
    gain = scored[best] - scored[0.0]
    activated = bool(best > 0 and gain > 0)
    return {"w": float(best if activated else 0.20), "activated": activated,
            "best_w_test": float(best), "ll_gain_test": round(gain, 2), "n": len(usable)}


def fit_l2_calibrator(train_rows: List[Dict[str, Any]], test_rows: List[Dict[str, Any]],
                      l2: float = 1.0, iters: int = 300, lr: float = 0.1) -> Dict[str, Any]:
    """Logistica binaria L2 ligera (local win) sobre features ya escaladas:
    [logit(p_home_matriz), elo_diff/400, rest_diff/7, sot_diff].
    Se activa por liga solo si mejora el RPS fuera de muestra (test)."""
    def _sig(z: float) -> float:
        return 1.0 / (1.0 + math.exp(-clamp(z, -30.0, 30.0)))

    def _rps(coef, intercept, rows):
        if not rows:
            return None
        total = 0.0
        for r in rows:
            p_raw = clamp(float(r["p_home"]), 1e-6, 1 - 1e-6)
            if coef is None:
                p_home = p_raw
            else:
                logit = math.log(p_raw / (1.0 - p_raw))
                z = intercept + coef[0] * logit + coef[1] * float(r.get("elo_diff") or 0.0) \
                    + coef[2] * float(r.get("rest_diff") or 0.0) + coef[3] * float(r.get("sot_diff") or 0.0)
                p_home = _sig(z)
            rest = max(1e-9, 1.0 - p_raw)
            scale = (1.0 - p_home) / rest if rest > 0 else 0.0
            probs = {"home": p_home, "draw": float(r["p_draw"]) * scale, "away": float(r["p_away"]) * scale}
            total += _rps_1x2(probs, r["outcome"])
        return total / len(rows)

    n_train = len(train_rows)
    if n_train < 60 or len(test_rows) < 20:
        return {"activated": False, "coef": None, "intercept": None,
                "reason": "muestra insuficiente", "n_train": n_train, "n_test": len(test_rows)}
    X = []
    y = []
    for r in train_rows:
        p = clamp(float(r["p_home"]), 1e-6, 1 - 1e-6)
        X.append([math.log(p / (1.0 - p)), float(r.get("elo_diff") or 0.0),
                  float(r.get("rest_diff") or 0.0), float(r.get("sot_diff") or 0.0)])
        y.append(1 if r["outcome"] == "home" else 0)
    w = [0.0, 0.0, 0.0, 0.0]
    b = 0.0
    for _ in range(iters):
        gw = [0.0, 0.0, 0.0, 0.0]
        gb = 0.0
        for xi, yi in zip(X, y):
            err = _sig(b + sum(w[k] * xi[k] for k in range(4))) - yi
            for k in range(4):
                gw[k] += err * xi[k]
            gb += err
        for k in range(4):
            w[k] -= lr * (gw[k] / n_train + l2 * w[k] / n_train * 10.0)
        b -= lr * (gb / n_train)
    rps_raw = _rps(None, 0.0, test_rows)
    rps_cal = _rps(w, b, test_rows)
    gain = (rps_raw - rps_cal) if (rps_raw is not None and rps_cal is not None) else 0.0
    activated = bool(gain > 0)
    return {"activated": activated, "coef": [round(v, 4) for v in w] if activated else None,
            "intercept": round(b, 4) if activated else None,
            "rps_gain_test": round(gain, 4), "n_train": n_train, "n_test": len(test_rows)}


def motivation_factor(team_pts: int, remaining_matches: int, leader_pts: int,
                      europe_pts: int, relegation_pts: int) -> float:
    """Factor +-5% solo en ventana final (<=3 partidos restantes) con objetivo
    real a <=3 puntos (titulo/Europa) o riesgo de descenso a <=3 puntos."""
    if int(remaining_matches) > 3:
        return 1.0
    gaps = []
    if team_pts < leader_pts:
        gaps.append(leader_pts - team_pts)
    if team_pts < europe_pts:
        gaps.append(europe_pts - team_pts)
    danger = team_pts - relegation_pts
    if gaps and min(gaps) <= 3:
        return 1.05
    if 0 <= danger <= 3:
        return 1.05
    if (not gaps or min(gaps) > 6) and danger > 6:
        return 0.95
    return 1.0


def pick_reasons(row: Dict[str, Any], ctx: Optional[Dict[str, Any]] = None) -> List[str]:
    """2-3 razones legibles por pick segun datos del contexto (sin inventar)."""
    ctx = ctx or {}
    reasons: List[str] = []
    if str(row.get("market") or "") == "BTTS" and row.get("odds") is None:
        reasons.append("BTTS por análisis del modelo (sin cuota requerida)")
    _profile_r = ctx.get("script_profile") if isinstance(ctx, dict) else None
    if _profile_r and script_coherence_adj(row, _profile_r, ctx.get("lam_diff")) > 0:
        _phrase = {"open_exchange": "Guion de partido abierto con volumen ofensivo",
                   "tight_tactical": "Perfil de duelo cerrado y marcador ajustado",
                   "asymmetric_edge": "Asimetría favorable en volumen y control"}.get(_profile_r, "")
        if _phrase:
            reasons.append(_phrase)
    # Coherencia entre mercados segun el perfil (lambda) del partido.
    _lam_total = ctx.get("lam_total")
    _lam_diff = ctx.get("lam_diff")
    _btts_yes = ctx.get("btts_yes")
    _sel0 = str(row.get("selection") or "")
    _mkt0 = str(row.get("market") or "")
    if _mkt0 == "BTTS" and _sel0 == "yes" and _lam_total is not None and float(_lam_total) >= 2.9:
        reasons.append(f"Ambos Marcan coherente con λ total alto ({float(_lam_total):.1f})")
    elif _mkt0 == "BTTS" and _sel0 == "no" and _lam_total is not None and float(_lam_total) <= 2.3:
        reasons.append(f"Partido cerrado proyectado (λ total {float(_lam_total):.1f})")
    elif _mkt0 == "OU" and _sel0 == "over" and _btts_yes is not None and float(_btts_yes) >= 0.55:
        reasons.append("Over alineado con Ambos Marcan y λ alto")
    elif _mkt0 == "OU" and _sel0 == "under" and _lam_total is not None and float(_lam_total) <= 2.3:
        reasons.append("Under coherente con λ total bajo")
    elif _mkt0 in ("1X2", "DNB", "AH") and _lam_diff is not None and abs(float(_lam_diff)) >= 0.8 \
            and ((_sel0 == "home" and float(_lam_diff) > 0) or (_sel0 == "away" and float(_lam_diff) < 0)):
        reasons.append("Ventaja de marcador coherente con el λ")
    _fat = ctx.get("fatigue") if isinstance(ctx, dict) else None
    if _fat and _fat.get("applied"):
        _tired = _fat.get("tired_side")
        if (_tired == "away" and _sel0 == "home") or (_tired == "home" and _sel0 == "away") or _mkt0 == "OU":
            reasons.append("Ventaja de descanso frente a calendario cargado")
    sel = str(row.get("selection") or "")
    market = str(row.get("market") or "")
    p = float(row.get("prob") or 0.0)
    ev = float(row.get("ev_pct") or 0.0)
    odds = row.get("odds")
    sot_diff = ctx.get("sot_diff")
    if sot_diff is not None:
        sd = float(sot_diff)
        if (sel == "home" and sd >= 0.3) or (sel == "away" and sd <= -0.3):
            reasons.append("Superioridad en tiros a puerta")
    cong = ctx.get("congestion") or {}
    if cong.get("applied"):
        tired = cong.get("tired_side")
        if (tired == "away" and sel == "home") or (tired == "home" and sel == "away") or market == "OU":
            reasons.append("Desgaste rival por calendario")
    mot = ctx.get("motivation") or {}
    _mf = mot.get("home_factor") if sel == "home" else mot.get("away_factor") if sel == "away" else None
    if _mf is not None and float(_mf) > 1.0:
        reasons.append("Motivación de cierre de liga")
    if market in GOALS_MARKETS and p >= 0.55:
        reasons.append("Perfil de goles favorable en la matriz")
    if ev >= 8.0:
        reasons.append(f"EV sólido (+{ev:.1f}%)")
    elif ev >= 2.0:
        reasons.append(f"Valor moderado (+{ev:.1f}%)")
    if p >= 0.60:
        reasons.append(f"Alta probabilidad estimada ({p:.0%})")
    if odds is not None and float(odds) <= PREFERRED_MAX_ODDS:
        reasons.append("Cuota contenida: riesgo controlado")
    if row.get("edge_cons_pp") is not None and float(row.get("edge_cons_pp") or 0) >= 0.5 and len(reasons) < 2:
        reasons.append("Ventaja consistente frente al mercado (Shin/Power)")
    if len(reasons) < 2:
        reasons.append("Perfil alineado con la matriz de goles" if market in GOALS_MARKETS else "Ventaja de mercado en el lado elegido")
    return reasons[:3]


SCRIPT_LABELS = {
    "open_exchange": "Guion abierto de ida y vuelta",
    "tight_tactical": "Perfil de duelo cerrado",
    "asymmetric_edge": "Asimetría de fuerza/volumen",
}


def classify_script(lam_h: float, lam_a: float, elo_diff: float = 0.0,
                    sot_diff: Optional[float] = None) -> Dict[str, Any]:
    """Perfil tactico del partido desde lambdas, Elo y volumen SoT.

    asymmetric_edge: asimetria clara (|λdiff|/λtotal >= .45, |Δλ|>=1.25,
    |ΔElo|>=175 o |ΔSoT|>=1.8). open_exchange: total alto y equilibrado.
    tight_tactical: total bajo y equilibrado. Determinista y acotado.
    """
    lh, la = float(lam_h), float(lam_a)
    total = lh + la
    diff = lh - la
    rel = abs(diff) / total if total > 0 else 0.0
    sot_asym = sot_diff is not None and abs(float(sot_diff)) >= 1.8
    if rel >= 0.45 or abs(diff) >= 1.25 or abs(float(elo_diff or 0.0)) >= 175.0 or sot_asym:
        profile = "asymmetric_edge"
    elif total >= 2.85 or (total >= 2.6 and min(lh, la) >= 1.15):
        profile = "open_exchange"
    else:
        profile = "tight_tactical"
    return {"profile": profile, "label": SCRIPT_LABELS[profile],
            "total_lambda": round(total, 3), "lambda_diff": round(diff, 3),
            "asymmetry": round(rel, 3)}


def apply_script_adjustment(lam_h: float, lam_a: float, profile: str) -> Tuple[float, float]:
    """Ajuste acotado segun guion (solo si walk-forward lo activa por perfil):
    open -> asimetria -10%; tight -> total x0.94; asymmetric -> asimetria +5%."""
    lh, la = float(lam_h), float(lam_a)
    if profile == "open_exchange":
        m = (lh + la) / 2.0
        d = (lh - la) / 2.0 * 0.90
        lh, la = m + d, m - d
    elif profile == "tight_tactical":
        lh, la = lh * 0.94, la * 0.94
    elif profile == "asymmetric_edge":
        m = (lh + la) / 2.0
        d = (lh - la) / 2.0 * 1.05
        lh, la = m + d, m - d
    return clamp(lh, 0.05, 5.0), clamp(la, 0.05, 5.0)


def validate_script_walk_forward(matches: List[Dict[str, Any]], prepped: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Por perfil: RPS 1X2 del ajuste vs sin ajuste en el ultimo 30%.

    matches/prepped alineados cronologicamente (walk_forward_lambdas). Un
    perfil se activa solo si mejora el RPS fuera de muestra (n_test>=30).
    """
    if len(matches) < 60 or len(prepped) != len(matches):
        return {"activated": {}, "reason": "muestra insuficiente", "n": len(matches)}
    split = int(len(matches) * 0.7)
    test = list(zip(matches[split:], prepped[split:]))
    by_profile: Dict[str, Dict[str, Any]] = {}
    for profile in ("open_exchange", "tight_tactical", "asymmetric_edge"):
        seg = [(m, p) for m, p in test
               if classify_script(p["lam_h"], p["lam_a"],
                                  elo_diff=(p.get("elo_h") or 1500.0) - (p.get("elo_a") or 1500.0),
                                  sot_diff=((p.get("sot_rate_h") or 0.0) - (p.get("sot_rate_a") or 0.0))
                                  if (p.get("sot_rate_h") is not None and p.get("sot_rate_a") is not None) else None)["profile"] == profile]
        if len(seg) < 30:
            by_profile[profile] = {"activated": False, "reason": "muestra insuficiente", "n_test": len(seg)}
            continue
        def _rps(adjusted: bool) -> float:
            tot = 0.0
            for _m, p in seg:
                lh, la = (apply_script_adjustment(p["lam_h"], p["lam_a"], profile) if adjusted
                          else (p["lam_h"], p["lam_a"]))
                pr = market_probabilities(dixon_coles_matrix(lh, la, rho=0.0, max_goals=8))["1X2"]
                outc = "home" if p["hg"] > p["ag"] else "draw" if p["hg"] == p["ag"] else "away"
                tot += _rps_1x2(pr, outc)
            return tot / len(seg)

        rps_base = _rps(False)
        rps_adj = _rps(True)
        by_profile[profile] = {"activated": bool(rps_adj < rps_base), "rps_base": round(rps_base, 4),
                                "rps_adj": round(rps_adj, 4), "rps_gain": round(rps_base - rps_adj, 4),
                                "n_test": len(seg)}
    return {"activated": {k: bool(v.get("activated")) for k, v in by_profile.items()},
            "profiles": by_profile, "n": len(matches)}


def script_coherence_adj(row: Dict[str, Any], profile: Optional[str],
                         lam_diff: Optional[float] = None) -> float:
    """Bonus/penalizacion de coherencia guion-pick (puntos de score)."""
    if not profile:
        return 0.0
    m = str(row.get("market") or "")
    s = str(row.get("selection") or "")
    if profile == "open_exchange":
        if (m == "OU" and s == "over") or (m == "BTTS" and s == "yes"):
            return 2.0
        if (m == "OU" and s == "under") or (m == "BTTS" and s == "no"):
            return -2.0
    elif profile == "tight_tactical":
        if (m == "OU" and s == "under") or (m == "BTTS" and s == "no"):
            return 2.0
        if (m == "OU" and s == "over") or (m == "BTTS" and s == "yes"):
            return -2.0
    elif profile == "asymmetric_edge":
        if m in ("1X2", "DNB", "AH") and lam_diff is not None:
            fav = "home" if float(lam_diff) >= 0 else "away"
            if s == fav:
                return 1.5
            if s in ("home", "away"):
                return -1.5
    return 0.0


# Analisis completo de un partido
# --------------------------------------------------------------------------
def analyze_match(lambda_home: float, lambda_away: float, odds_map: Optional[Dict[str, Any]] = None,
                  rho: float = DEFAULT_RHO, max_goals: int = DEFAULT_MAX_GOALS,
                  sigma_p: float = 0.03, frozen: bool = True,
                  adverse_moves: Optional[Dict[str, float]] = None,
                  home_name: Optional[str] = None, away_name: Optional[str] = None,
                  pool_w: float = 0.0, calibrator: Optional[Dict[str, Any]] = None,
                  calib_features: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
    """Matriz + probabilidades de todos los mercados de equipo + EV por seleccion.

    odds_map (opcional): {"1X2": {"home":..,"draw":..,"away":..},
    "AH": {"line_home": -0.25, "home": .., "away": ..},
    "OU": {"line": 2.5, "over": .., "under": ..},
    "BTTS": {"yes": .., "no": ..}, "DNB": {"home": .., "away": ..}}
    """
    odds_map = odds_map or {}
    adverse_moves = adverse_moves or {}
    matrix = dixon_coles_matrix(lambda_home, lambda_away, rho=rho, max_goals=max_goals)
    probs = market_probabilities(matrix)
    # Probabilidades crudas del modelo (antes de pooling/calibrador) para el
    # detector de partido trampa (friccion modelo vs mercado Shin).
    _raw_map: Dict[str, float] = {}
    for _mk in ("1X2", "double_chance", "dnb", "btts"):
        for _selk, _pv in probs[_mk].items():
            _raw_map[f"{_mk}:{_selk}"] = float(_pv)
    if pool_w and float(pool_w) > 0:
        probs = apply_market_pooling(probs, odds_map, float(pool_w))
    if calibrator and calibrator.get("coef") and calib_features:
        _coef = calibrator.get("coef") or []
        if len(_coef) == 4:
            _p = clamp(float(probs["1X2"]["home"]), 1e-6, 1 - 1e-6)
            _logit = math.log(_p / (1.0 - _p))
            _z = float(calibrator.get("intercept") or 0.0) + float(_coef[0]) * _logit \
                + float(_coef[1]) * float(calib_features.get("elo_diff") or 0.0) \
                + float(_coef[2]) * float(calib_features.get("rest_diff") or 0.0) \
                + float(_coef[3]) * float(calib_features.get("sot_diff") or 0.0)
            _pnew = 1.0 / (1.0 + math.exp(-clamp(_z, -30.0, 30.0)))
            _rest = max(1e-9, 1.0 - _p)
            _scale = (1.0 - _pnew) / _rest
            probs["1X2"] = {"home": _pnew, "draw": probs["1X2"]["draw"] * _scale,
                            "away": probs["1X2"]["away"] * _scale}
            _ph, _pd, _pa = probs["1X2"]["home"], probs["1X2"]["draw"], probs["1X2"]["away"]
            probs["double_chance"] = {"1X": _ph + _pd, "12": _ph + _pa, "X2": _pd + _pa}
            _den = _ph + _pa
            probs["dnb"] = {"home": _ph / _den if _den > 0 else 0.5, "away": _pa / _den if _den > 0 else 0.5}
    rows: List[Dict[str, Any]] = []

    def add(market: str, selection: str, label: str, line: Optional[float],
            p_win: float, p_push: float = 0.0, odds: Optional[float] = None):
        ev = ev_per_unit(p_win, odds, p_push)
        kelly = kelly_fraction(p_win, odds, p_push, sigma_p=sigma_p)
        filt = operational_filter(market, (ev * 100.0 if ev is not None else None),
                                  frozen=frozen,
                                  adverse_move_pct=float(adverse_moves.get(f"{market}:{selection}", 0.0) or 0.0),
                                  odds_decimal=odds, prob=float(p_win))
        rows.append({
            "market": market, "selection": selection, "label": label, "line": line,
            "prob": round(float(p_win), 4), "push": round(float(p_push), 4),
            "p_model_raw": round(float(_raw_map.get(f"{market}:{selection}", p_win)), 4),
            "no_odds_model": bool(market == "BTTS" and odds is None),
            "odds": (round(float(odds), 2) if odds is not None else None), "ev_pct": (round(ev * 100.0, 1) if ev is not None else None),
            "kelly": round(kelly, 4),
            "stake_factor": filt["stake_factor"], "action": filt["action"],
            "filter_reasons": filt["reasons"],
        })

    def _team(sel: str) -> str:
        # Etiqueta legible con el nombre del equipo (el valor canonico
        # home/away/draw se conserva intacto en "selection").
        if sel == "home":
            return home_name or "Local"
        if sel == "away":
            return away_name or "Visitante"
        return sel

    o1x2 = odds_map.get("1X2") or {}
    for sel in ("home", "draw", "away"):
        _lbl = "Empate (1X2)" if sel == "draw" else f"{_team(sel)} (1X2)"
        add("1X2", sel, _lbl, None, probs["1X2"][sel], 0.0, o1x2.get(sel))
    for sel, lbl in (("1X", "1X"), ("12", "12"), ("X2", "X2")):
        if home_name and away_name:
            _dc = {"1X": f"{home_name} o Empate (1X)",
                   "12": f"{home_name} o {away_name} (12)",
                   "X2": f"{away_name} o Empate (X2)"}[sel]
        else:
            _dc = f"Doble {lbl}"
        add("DC", sel, _dc, None, probs["double_chance"][sel], 0.0,
            (odds_map.get("DC") or {}).get(sel))
    for sel in ("home", "away"):
        add("DNB", sel, f"{_team(sel)} (Sin Empate · DNB)", 0.0, probs["dnb"][sel], probs["1X2"]["draw"],
            (odds_map.get("DNB") or {}).get(sel))
    ah = odds_map.get("AH") or {}
    if ah.get("line_home") is not None:
        ah_probs = asian_handicap_probs(matrix, float(ah["line_home"]))
        for _selk in ("home", "away"):
            _raw_map[f"AH:{_selk}"] = float(ah_probs[_selk][0])
        if pool_w and float(pool_w) > 0 and ah.get("home") and ah.get("away"):
            _fair_ah = devig_shin([ah["home"], ah["away"]])
            if _fair_ah:
                _wh, _wa = _pool_pair(ah_probs["home"][0], ah_probs["away"][0], _fair_ah[0], _fair_ah[1], float(pool_w))
                ah_probs = {
                    "home": (_wh, ah_probs["home"][1], max(0.0, 1.0 - _wh - ah_probs["home"][1])),
                    "away": (_wa, ah_probs["away"][1], max(0.0, 1.0 - _wa - ah_probs["away"][1])),
                }
        for sel in ("home", "away"):
            w, pu, lo = ah_probs[sel]
            add("AH", sel, f"{_team(sel)} ({float(ah['line_home']) if sel=='home' else -float(ah['line_home']):+.2f} AH)",
                float(ah["line_home"]) if sel == "home" else -float(ah["line_home"]),
                w, pu, ah.get(sel))
    ou = odds_map.get("OU") or {}
    if ou.get("line") is not None:
        ou_probs = over_under_probs(matrix, float(ou["line"]))
        for sel in ("over", "under"):
            w, pu, lo = ou_probs[sel]
            _ou_lbl = f"Más de {float(ou['line']):g} goles" if sel == "over" else f"Menos de {float(ou['line']):g} goles"
            add("OU", sel, _ou_lbl, float(ou["line"]), w, pu, ou.get(sel))
    ob = odds_map.get("BTTS") or {}
    for sel in ("yes", "no"):
        add("BTTS", sel, "Ambos Marcan · Sí" if sel == "yes" else "Ambos Marcan · No",
            None, probs["btts"][sel], 0.0, ob.get(sel))

    # Fair probabilities Shin (principal) + Power (control) por mercado y
    # edge conservador: descarta EV fragiles que solo existen bajo un devig.
    _groups = {"1X2": ["home", "draw", "away"], "DNB": ["home", "away"],
               "AH": ["home", "away"], "OU": ["over", "under"], "BTTS": ["yes", "no"]}
    _by_key = {(r["market"], r["selection"]): r for r in rows}
    for _mk, _sels in _groups.items():
        _grows = [_by_key.get((_mk, _s)) for _s in _sels]
        if any(_r is None or not _r.get("odds") for _r in _grows):
            continue
        _fair = fair_probs_with_control([_r["odds"] for _r in _grows])
        if not _fair:
            continue
        for _r, _ps, _pp, _pc in zip(_grows, _fair["shin"], _fair["power"], _fair["conservative"]):
            _r["fair_shin"] = round(float(_ps), 4)
            _r["fair_power"] = round(float(_pp), 4)
            _r["edge_cons_pp"] = round((float(_r["prob"]) - float(_pc)) * 100.0, 2)

    ranked = sorted([r for r in rows if r["ev_pct"] is not None],
                    key=lambda r: (r["ev_pct"] or -1e18, r["prob"]), reverse=True)
    return {
        "lambda_home": round(float(lambda_home), 3),
        "lambda_away": round(float(lambda_away), 3),
        "rho": float(rho), "max_goals": int(max_goals), "sigma_p": float(sigma_p),
        "matrix": [[round(v, 6) for v in row] for row in matrix],
        "markets": probs,
        "rows": rows,
        "best_picks": ranked[:5],
    }
