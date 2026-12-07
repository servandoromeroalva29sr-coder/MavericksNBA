#!/usr/bin/env python3
"""
Tabla canónica de los 30 equipos NBA.
Normaliza abreviaturas discrepantes (ESPN vs NBA.com).
100% mercados de equipos — sin player props.
"""
from typing import Optional

# abbr canónico (NBA.com) → ESPN abbreviation
CANONICAL_TEAMS = {
    "ATL": "ATL", "BOS": "BOS", "BKN": "BKN", "CHA": "CHA",
    "CHI": "CHI", "CLE": "CLE", "DAL": "DAL", "DEN": "DEN",
    "DET": "DET", "GSW": "GS", "HOU": "HOU", "IND": "IND",
    "LAC": "LAC", "LAL": "LAL", "MEM": "MEM", "MIA": "MIA",
    "MIL": "MIL", "MIN": "MIN", "NOP": "NO", "NYK": "NY",
    "OKC": "OKC", "ORL": "ORL", "PHI": "PHI", "PHX": "PHX",
    "POR": "POR", "SAC": "SAC", "SAS": "SA", "TOR": "TOR",
    "UTA": "UTAH", "WAS": "WSH",
}

# Reverse: ESPN → canónico
ESPN_TO_CANONICAL = {v: k for k, v in CANONICAL_TEAMS.items()}


def canonicalize_abbr(abbr: str) -> Optional[str]:
    """Normaliza cualquier abreviatura a la canónica NBA.com.
    Ej: 'WSH' → 'WAS', 'GS' → 'GSW', 'UTAH' → 'UTA', 'SA' → 'SAS'
    """
    if not abbr:
        return None
    upper = str(abbr).strip().upper()
    if upper in CANONICAL_TEAMS:
        return upper
    return ESPN_TO_CANONICAL.get(upper)


def validate_spread(home_abbr: str, away_abbr: str, spread_line: float) -> dict:
    """Valida que el spread sea coherente con el favorito.
    Retorna dict con 'valid', 'home_fav', 'away_fav', 'error'.
    """
    home = canonicalize_abbr(home_abbr)
    away = canonicalize_abbr(away_abbr)
    if not home or not away:
        return {"valid": False, "error": f"Equipo no canónico: {home_abbr}/{away_abbr}"}
    
    if spread_line is None:
        return {"valid": False, "error": "spread_line es None"}
    
    # spread_line es desde perspectiva local (negativo = local favorito)
    if spread_line < 0:
        return {"valid": True, "home_fav": True, "away_fav": False, "error": None}
    elif spread_line > 0:
        return {"valid": True, "home_fav": False, "away_fav": True, "error": None}
    else:
        return {"valid": False, "error": "spread_line es 0 (sin favorito)"}