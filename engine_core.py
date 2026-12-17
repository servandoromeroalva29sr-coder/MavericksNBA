"""
MAVERICKS 3.0 - Motor Cuantitativo de Analytics
=================================================

Motor de análisis cuantitativo para predicciones NBA basado en:
- Box scores reales (box scores de ESPN)
- Líneas de mercado (market_lines)
- Predicciones del modelo (predictions)
- Liquidación de picks (settlement)

Fórmulas implementadas:
- Posiciones (Possessions) según Basketball-Reference
- Eficiencia ofensiva/defensiva (ORtg / DRtg)
- Margen neto (Net Rating)
- EFG% (Effective Field Goal Percentage)
- Probabilidad de victoria (Pythagorean)
- Margen esperado y línea de apuesta
- Valor esperado (EV) de cuotas
- Liquidación de picks (settlement)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import math


# ============================================================================
# MODELOS DE DATOS
# ============================================================================

@dataclass
class TeamBoxScore:
    """Estadísticas de un equipo en un partido (box score)."""
    game_id: str
    team_abbr: str
    pts: int
    fg: int      # Field goals made
    fga: int     # Field goals attempted
    fg3m: int    # 3-pointers made
    ftm: int     # Free throws made
    fta: int     # Free throws attempted
    orb: int     # Offensive rebounds
    drb: int     # Defensive rebounds
    tov: int     # Turnovers
    mp: float    # Minutes played


@dataclass
class MarketLine:
    """Línea de mercado para un mercado específico."""
    game_id: str
    market: str          # "spread", "total", "ml"
    selection: str       # "home", "away", "over", "under"
    line: Optional[float]
    odds: Optional[float]  # Odds decimales


@dataclass
class MarketEfficiency:
    """Análisis de eficiencia de mercado para un mercado."""
    game_id: str
    market: str
    selection: str
    line: Optional[float]
    odds: Optional[float]
    implied_prob: Optional[float]  # Probabilidad implícita de las cuotas
    model_prob: Optional[float]    # Probabilidad del modelo
    ev_pct: Optional[float]        # Expected Value %
    edge: Optional[float]          # Edge (model_prob - implied_prob)
    value_rating: Optional[str]    # "VALUE", "FAIR", "BAD"


@dataclass
class GameProjection:
    """Proyección completa de un partido."""
    game_id: str
    home_abbr: str
    away_abbr: str
    exp_margin: float
    exp_total: float
    spread_line: Optional[float]
    total_line: Optional[float]
    spread_pick: Optional[str]      # "home" / "away"
    total_pick: Optional[str]       # "over" / "under"
    ml_pick: Optional[str]          # "home" / "away"


@dataclass
class SettledPick:
    """Resultado liquidado de un pick."""
    game_id: str
    market: str
    selection: str
    line: Optional[float]
    actual: Optional[float]
    result: str  # "hit", "miss", "push"


# ============================================================================
# MOTOR CENTRAL
# ============================================================================

class AnalyticsEngine:
    """Motor de análisis cuantitativo para predicciones NBA."""

    # Coeficiente de la fórmula de posesión (Basketball-Reference)
    POSS_COEFF = 0.4

    # ------------------------------------------------------------------
    # 1. CÁLCULO DE POSICIONES (POSSESSIONS)
    # ------------------------------------------------------------------
    def compute_possessions(
        self,
        fga: int,
        fta: int,
        orb: int,
        opp_drb: int,
        tov: int,
    ) -> float:
        """
        Calcula posesiones según la fórmula estándar de Basketball-Reference:
        Poss = FGA + 0.4 * FTA - 1.07 * (ORB / (ORB + OppDRB)) * (FGA - FG) + TOV
        """
        if fga <= 0:
            return 0.0
        total_reb = orb + opp_drb
        if total_reb <= 0:
            or_factor = 0.5
        else:
            or_factor = orb / total_reb
        poss = fga + 0.4 * fta - 1.07 * or_factor * (fga - fg) + tov
        return max(poss, 1.0)

    def compute_possessions_from_box(
        self,
        fga: int,
        fta: int,
        orb: int,
        opp_drb: int,
        tov: int,
    ) -> float:
        """Calcula posesiones con datos completos de box score."""
        return self.compute_possessions(fga, fta, orb, opp_drb, tov)

    # ------------------------------------------------------------------
    # 2. EFICIENCIA OFENSIVA / DEFENSIVA (ORtg / DRtg)
    # ------------------------------------------------------------------
    def compute_ortg(self, pts: float, possessions: float) -> float:
        """Eficiencia ofensiva: puntos por 100 posesiones."""
        if possessions <= 0:
            return 0.0
        return (pts / possessions) * 100.0

    def compute_drtg(self, opp_pts: float, opp_poss: float) -> float:
        """Eficiencia defensiva: puntos del oponente por 100 posesiones."""
        if opp_poss <= 0:
            return 0.0
        return (opp_pts / opp_poss) * 100.0

    def compute_net_rtg(self, ortg: float, drtg: float) -> float:
        """Net Rating = ORtg - DRtg."""
        return ortg - drtg

    # ------------------------------------------------------------------
    # 3. EFG% (Effective Field Goal Percentage)
    # ------------------------------------------------------------------
    def compute_efg(self, fg: int, fg3m: int, fga: int) -> float:
        """Effective Field Goal Percentage."""
        if fga <= 0:
            return 0.0
        return (fg + 0.5 * fg3m) / fga * 100.0

    # ------------------------------------------------------------------
    # 4. PROYECCIÓN DE PARTIDO
    # ------------------------------------------------------------------
    def project_game(
        self,
        home: TeamBoxScore,
        away: TeamBoxScore,
    ) -> GameProjection:
        """
        Proyecta el resultado de un partido usando las eficiencias de ambos equipos.
        """
        home_poss = self.compute_possessions(
            home.fga, home.fta, home.orb,
            away.drb, home.tov,
        )
        away_poss = self.compute_possessions(
            away.fga, away.fta, away.orb,
            home.drb, away.tov,
        )
        poss = (home_poss + away_poss) / 2.0

        home_ortg = self.compute_ortg(home.pts, home_poss)
        away_ortg = self.compute_ortg(away.pts, away_poss)
        home_drtg = self.compute_drtg(away.pts, away_poss)
        away_drtg = self.compute_drtg(home.pts, home_poss)

        home_exp_ppp = (home_ortg + away_drtg) / 2.0
        away_exp_ppp = (away_ortg + home_drtg) / 2.0

        exp_home_score = home_poss * home_ortg / 100.0
        exp_away_score = away_poss * away_ortg / 100.0

        exp_margin = exp_home_score - exp_away_score
        exp_total = exp_home_score + exp_away_score

        return GameProjection(
            game_id=home.game_id,
            home_abbr=home.team_abbr,
            away_abbr=away.team_abbr,
            exp_margin=exp_margin,
            exp_total=exp_total,
            spread_line=None,
            total_line=None,
            spread_pick=None,
            total_pick=None,
            ml_pick=None,
        )

    # ------------------------------------------------------------------
    # 5. EFG% (Effective Field Goal Percentage)
    # ------------------------------------------------------------------
    def compute_efg(self, fg: int, fg3m: int, fga: int) -> float:
        """Effective Field Goal Percentage."""
        if fga <= 0:
            return 0.0
        return (fg + 0.5 * fg3m) / fga * 100.0

    # ------------------------------------------------------------------
    # 6. MERCADO DE APUESTAS
    # ------------------------------------------------------------------
    def implied_prob_from_odds(self, decimal_odds: float) -> float:
        """Probabilidad implícita a partir de cuotas decimales."""
        if decimal_odds <= 1:
            return 0.0
        return 1.0 / decimal_odds

    def decimal_from_american(self, american: float) -> float:
        """Convierte cuota americana a decimal."""
        if american > 0:
            return american / 100.0 + 1.0
        else:
            return 100.0 / abs(american) + 1.0

    def american_from_decimal(self, dec: float) -> float:
        """Convierte cuota decimal a americana."""
        if dec >= 2.0:
            return (dec - 1) * 100.0
        else:
            return -100.0 / (dec - 1)

    def compute_market_efficiency(
        self,
        game_id: str,
        market: str,
        selection: str,
        line: Optional[float],
        odds: Optional[float],
        model_prob: float,
    ) -> MarketEfficiency:
        """Evalúa si un mercado tiene valor (EV positivo)."""
        implied_prob = self.implied_prob_from_odds(odds) if odds else None
        ev_pct = None
        if prob is not None and odds is not None and odds > 1:
            ev_pct = (prob * (float(odds) - 1) - (1 - prob)) * 100.0

        if ev_pct is None:
            rating = "NO_DATA"
        elif ev_pct > 2.0:
            rating = "VALUE"
        elif ev_pct > 0.0:
            rating = "FAIR"
        else:
            rating = "BAD"

        return MarketEfficiency(
            game_id=game_id,
            market=market,
            selection=selection,
            line=line,
            odds=odds,
            implied_prob=implied_prob,
            model_prob=model_prob,
            ev_pct=ev_pct,
            edge=(model_prob - implied_prob) if (implied_prob is not None and model_prob is not None) else None,
            value_rating=rating,
        )

    # ------------------------------------------------------------------
    # 7. LIQUIDACIÓN DE PICKS
    # ------------------------------------------------------------------
    def settle_pick(
        self,
        game_id: str,
        market: str,
        selection: str,
        line: Optional[float],
        home_score: float,
        away_score: float,
    ) -> SettledPick:
        """Liquida un pick contra el marcador final."""
        if market == "total":
            actual = hs + as_
            if line is None:
                return None
            if actual > float(line):
                result = "hit" if selection == "over" else "miss"
            elif actual < float(line):
                result = "hit" if selection == "under" else "miss"
            else:
                res = "push"
        elif market == "spread":
            home_line = float(line) if selection == "home" else -float(line)
            adj = (hs - as_) + home_line
            if adj == 0:
                result = "push"
            home_covers = adj > 0
            result = "hit" if ((selection == "home" and home_covers) or (selection == "away" and not home_covers)) else "miss"
        elif market == "ml":
            if hs == as_:
                result = "push"
            home_win = hs > as_
            return "hit" if ((selection == "home" and home_win) or (selection == "away" and not home_win)) else "miss"
        else:
            return None

        return SettledPick(
            game_id=game_id,
            market=market,
            selection=selection,
            line=line,
            result=result,
        )

    # ------------------------------------------------------------------
    # 8. PYTHAGOREAN WIN % (Daryl Morey)
    # ------------------------------------------------------------------
    def pythagorean_win_pct(self, pts_for: float, pts_against: float, exp: float = 13.91) -> float:
        if pts_for <= 0 or pts_against <= 0:
            return 0.0
        ratio = pts_for ** exp
        return ratio / (ratio + pts_against ** exp)

    # ------------------------------------------------------------------
    # 9. EV DE MERCADO (Expected Value)
    # ------------------------------------------------------------------
    def ev_per_unit(self, prob: float, decimal_odds: float) -> float:
        """Valor esperado por unidad apostada."""
        if prob is None or decimal_odds is None or decimal_odds <= 1:
            return 0.0
        p = float(prob)
        return round((p * (float(decimal_odds) - 1) - (1 - p)) * 100.0, 1)

    def compute_market_efficiency(
        self,
        game_id: str,
        market: str,
        selection: str,
        line: Optional[float],
        odds: Optional[float],
        model_prob: float,
    ) -> MarketEfficiency:
        """Evalúa si un mercado tiene valor (EV positivo)."""
        implied_prob = self.implied_prob_from_odds(odds) if odds else None
        ev_pct = None
        if prob is not None and odds is not None and odds > 1:
            ev_pct = (prob * (float(odds) - 1) - (1 - prob)) * 100.0

        if ev_pct is None:
            rating = "NO_DATA"
        elif ev_pct > 2.0:
            rating = "VALUE"
        elif ev_pct > 0.0:
            rating = "FAIR"
        else:
            rating = "BAD"

        return MarketEfficiency(
            game_id=game_id,
            market=market,
            selection=selection,
            line=line,
            odds=odds,
            implied_prob=implied_prob,
            model_prob=model_prob,
            ev_pct=ev_pct,
            edge=(model_prob - implied_prob) if (implied_prob is not None and model_prob is not None) else None,
            value_rating=rating,
        )