# -*- coding: utf-8 -*-
"""
config.py
=========
Configuracion central, constantes de liga, catalogo de equipos, pesos por defecto
y gestor de ajustes persistentes (settings.json + variables de entorno .env).

La aplicacion funciona sin claves API. Las claves son opcionales:
  - BALLDONTLIE_API_KEY : fuente complementaria de partidos/equipos.
  - ODDS_API_KEY        : cuotas automaticas via The Odds API.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Optional

# ----------------------------------------------------------------------------
# Timezone handling - America/Caracas (UTC-4) for local date alignment
# ----------------------------------------------------------------------------
try:
    from zoneinfo import ZoneInfo
    LOCAL_TZ = ZoneInfo("America/Caracas")
except Exception:
    # Fallback if zoneinfo not available (Python < 3.9 or missing tzdata)
    LOCAL_TZ = None

def local_now() -> datetime:
    """Current datetime in America/Caracas (UTC-4) timezone."""
    if LOCAL_TZ:
        return datetime.now(LOCAL_TZ)
    # Fallback: UTC-4 fixed offset
    from datetime import timezone, timedelta
    return datetime.now(timezone(timedelta(hours=-4)))

def local_today() -> date:
    """Current date in America/Caracas (UTC-4) timezone."""
    return local_now().date()

def local_now_iso() -> str:
    """Current datetime in America/Caracas as ISO string with timezone."""
    return local_now().replace(microsecond=0).isoformat(sep=" ")


# ----------------------------------------------------------------------------
# Rutas y metadatos
# ----------------------------------------------------------------------------
APP_NAME = "MAVERICKS"
APP_VERSION = "2.0.0"
BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("DATABASE_PATH") or os.environ.get("MAVERICKS_DB") or (BASE_DIR / "nba_analytics.db"))
CACHE_DIR = BASE_DIR / "cache"
SETTINGS_PATH = BASE_DIR / "settings.json"
LOG_PATH = BASE_DIR / "app.log"
ENV_PATH = BASE_DIR / ".env"

for _p in (CACHE_DIR,):
    _p.mkdir(parents=True, exist_ok=True)

# Carga opcional de .env (no rompe si python-dotenv no esta instalado)
try:  # pragma: no cover
    from dotenv import load_dotenv

    load_dotenv(ENV_PATH)
except Exception:
    pass


# ----------------------------------------------------------------------------
# Utilidades de temporada / fechas
# ----------------------------------------------------------------------------
def nba_season_str(d: Optional[date] = None) -> str:
    """Temporada NBA en formato nba_api: '2026-27'."""
    d = d or local_today()
    start = d.year if d.month >= 9 else d.year - 1
    return f"{start}-{str(start + 1)[-2:]}"


def nba_season_year(d: Optional[date] = None) -> int:
    """Anio final de temporada (formato ESPN): 2027 para 2026-27."""
    d = d or local_today()
    return d.year + 1 if d.month >= 9 else d.year


def today_iso() -> str:
    return local_today().isoformat()


def now_iso() -> str:
    return local_now_iso()


# ----------------------------------------------------------------------------
# Catalogo de equipos (abbr, ESPN id, nombre, conferencia)
# ----------------------------------------------------------------------------
TEAMS: Dict[str, Dict[str, Any]] = {
    "ATL": {"espn_id": "1", "name": "Atlanta Hawks", "conference": "East"},
    "BOS": {"espn_id": "2", "name": "Boston Celtics", "conference": "East"},
    "BKN": {"espn_id": "17", "name": "Brooklyn Nets", "conference": "East"},
    "CHA": {"espn_id": "30", "name": "Charlotte Hornets", "conference": "East"},
    "CHI": {"espn_id": "4", "name": "Chicago Bulls", "conference": "East"},
    "CLE": {"espn_id": "5", "name": "Cleveland Cavaliers", "conference": "East"},
    "DAL": {"espn_id": "6", "name": "Dallas Mavericks", "conference": "West"},
    "DEN": {"espn_id": "7", "name": "Denver Nuggets", "conference": "West"},
    "DET": {"espn_id": "8", "name": "Detroit Pistons", "conference": "East"},
    "GSW": {"espn_id": "9", "name": "Golden State Warriors", "conference": "West"},
    "HOU": {"espn_id": "10", "name": "Houston Rockets", "conference": "West"},
    "IND": {"espn_id": "11", "name": "Indiana Pacers", "conference": "East"},
    "LAC": {"espn_id": "12", "name": "LA Clippers", "conference": "West"},
    "LAL": {"espn_id": "13", "name": "Los Angeles Lakers", "conference": "West"},
    "MEM": {"espn_id": "29", "name": "Memphis Grizzlies", "conference": "West"},
    "MIA": {"espn_id": "14", "name": "Miami Heat", "conference": "East"},
    "MIL": {"espn_id": "15", "name": "Milwaukee Bucks", "conference": "East"},
    "MIN": {"espn_id": "16", "name": "Minnesota Timberwolves", "conference": "West"},
    "NOP": {"espn_id": "3", "name": "New Orleans Pelicans", "conference": "West"},
    "NYK": {"espn_id": "18", "name": "New York Knicks", "conference": "East"},
    "OKC": {"espn_id": "25", "name": "Oklahoma City Thunder", "conference": "West"},
    "ORL": {"espn_id": "19", "name": "Orlando Magic", "conference": "East"},
    "PHI": {"espn_id": "20", "name": "Philadelphia 76ers", "conference": "East"},
    "PHX": {"espn_id": "21", "name": "Phoenix Suns", "conference": "West"},
    "POR": {"espn_id": "22", "name": "Portland Trail Blazers", "conference": "West"},
    "SAC": {"espn_id": "23", "name": "Sacramento Kings", "conference": "West"},
    "SAS": {"espn_id": "24", "name": "San Antonio Spurs", "conference": "West"},
    "TOR": {"espn_id": "28", "name": "Toronto Raptors", "conference": "East"},
    "UTA": {"espn_id": "26", "name": "Utah Jazz", "conference": "West"},
    "WAS": {"espn_id": "27", "name": "Washington Wizards", "conference": "East"},
}

# Alias usados por distintas fuentes (nba_api usa GSW, ESPN a veces GS)
TEAM_ALIASES: Dict[str, str] = {
    "GS": "GSW",
    "NY": "NYK",
    "NO": "NOP",
    "SA": "SAS",
    "UTAH": "UTA",
    "WSH": "WAS",
    "PHO": "PHX",
    "BRK": "BKN",
    "CHA": "CHA",
    "CHO": "CHA",
    "LA": "LAL",
}

# Nombres completos / ciudades para mapear reportes de lesiones en PDF
TEAM_NAME_LOOKUP: Dict[str, str] = {}
for _abbr, _info in TEAMS.items():
    TEAM_NAME_LOOKUP[_info["name"].lower()] = _abbr
    _parts = _info["name"].rsplit(" ", 1)
    if len(_parts) == 2:
        TEAM_NAME_LOOKUP[_parts[0].lower()] = _abbr
        TEAM_NAME_LOOKUP[_parts[1].lower()] = _abbr
TEAM_NAME_LOOKUP.update(
    {
        "la clippers": "LAC",
        "los angeles clippers": "LAC",
        "la lakers": "LAL",
        "los angeles lakers": "LAL",
        "golden state": "GSW",
        "new york": "NYK",
        "new orleans": "NOP",
        "san antonio": "SAS",
        "oklahoma city": "OKC",
        "portland trail blazers": "POR",
        "brooklyn": "BKN",
        "phoenix": "PHX",
        "washington": "WAS",
        "utah": "UTA",
    }
)


def normalize_abbr(abbr: str) -> str:
    if not abbr:
        return ""
    a = str(abbr).strip().upper()
    return TEAM_ALIASES.get(a, a)


# Zona horaria por franquicia (para contexto de viajes / husos horarios).
TEAM_TIMEZONE: Dict[str, str] = {
    "ATL": "ET", "BOS": "ET", "BKN": "ET", "CHA": "ET", "CHI": "CT",
    "CLE": "ET", "DAL": "CT", "DEN": "MT", "DET": "ET", "GSW": "PT",
    "HOU": "CT", "IND": "ET", "LAC": "PT", "LAL": "PT", "MEM": "CT",
    "MIA": "ET", "MIL": "CT", "MIN": "CT", "NOP": "CT", "NYK": "ET",
    "OKC": "CT", "ORL": "ET", "PHI": "ET", "PHX": "MT", "POR": "PT",
    "SAC": "PT", "SAS": "CT", "TOR": "ET", "UTA": "MT", "WAS": "ET",
    "WSH": "ET",
}

# Orden de husos para medir cruces (Este=0, Centro=1, Montaña=2, Pacífico=3).
TZ_ORDER: Dict[str, int] = {"ET": 0, "CT": 1, "MT": 2, "PT": 3}


def team_timezone(abbr: str) -> str:
    return TEAM_TIMEZONE.get(normalize_abbr(abbr), "ET")


def team_name(abbr: str) -> str:
    return TEAMS.get(normalize_abbr(abbr), {}).get("name", abbr)


def team_espn_id(abbr: str) -> Optional[str]:
    return TEAMS.get(normalize_abbr(abbr), {}).get("espn_id")


# ----------------------------------------------------------------------------
# Parametros estadisticos de la NBA (referencia / fallback)
# ----------------------------------------------------------------------------
LEAGUE_DEFAULTS: Dict[str, float] = {
    "pace": 99.5,
    "ortg": 114.0,
    "drtg": 114.0,
    "efg_pct": 54.0,
    "tov_pct": 12.8,
    "orb_pct": 27.5,
    "ft_rate": 24.0,
    "opp_efg_pct": 54.0,
    "opp_tov_pct": 12.8,
    "opp_orb_pct": 27.5,
    "opp_ft_rate": 24.0,
    "home_court": 2.6,  # swing total de puntos por localia
}

# Pesos iniciales del modelo (version 2). Se calibran automaticamente.
DEFAULT_WEIGHTS: Dict[str, float] = {
    "season_weight": 0.62,     # peso de la temporada completa
    "l10_weight": 0.38,        # peso de la forma reciente (L10 + L5)
    "home_court": 1.85,        # ventaja localía moderna (+1.7 a +2.1 pts)
    "b2b_penalty": 1.35,       # castigo en puntos por back-to-back
    "rest_bonus": 0.55,        # bonus por 2+ dias de descanso
    "injury_factor": 0.75,     # multiplicador global de impacto por bajas (reducido)
    "pace_blend": 0.78,        # 1.0 = pace puro de ambos equipos
    "rating_shrink": 0.88,     # regresion a la media de ORtg/DRtg
    "margin_sd": 12.5,         # desviacion tipica del margen
    "total_sd": 17.5,          # desviacion tipica del total
    "team_total_sd": 10.8,     # desviacion tipica del total de un equipo
    "ff_weight": 0.45,         # peso del ajuste por Four Factors
    "model_shrink_weight": 0.25,  # confianza del modelo vs mercado (shrinkage logit)
    "max_ev_cap": 0.15,        # tope duro del EV publicado (1.0 = 100%)
    # Nuevos pesos metodológicos modernos
    "ft_factor": 0.42,         # factor de tiros libres para posesiones
    "xi_decay": 0.12,          # decaimiento exponencial para forma reciente
    "replacement_level": 2.0,  # nivel de reemplazo (pts/100 pos)
}

WEIGHT_BOUNDS: Dict[str, tuple] = {
    "season_weight": (0.20, 0.90),
    "l10_weight": (0.10, 0.80),
    "home_court": (0.0, 4.0),
    "b2b_penalty": (0.0, 4.0),
    "rest_bonus": (0.0, 2.5),
    "injury_factor": (0.0, 1.60),
    "pace_blend": (0.50, 1.00),
    "rating_shrink": (0.70, 1.00),
    "margin_sd": (11.0, 14.0),
    "total_sd": (16.0, 20.0),
    "team_total_sd": (10.0, 14.0),
    "ff_weight": (0.0, 1.0),
}

MIN_GAMES_FOR_TRAINING = 300
MIN_GAMES_FOR_BOOTSTRAP = 300


# ----------------------------------------------------------------------------
# Estados de lesiones
# ----------------------------------------------------------------------------
STATUS_ORDER = {
    "available": 0,
    "probable": 0,
    "day-to-day": 1,
    "questionable": 2,
    "doubtful": 3,
    "out": 4,
    "suspended": 4,
    "injured reserve": 4,
}

STATUS_IMPACT = {
    "out": 1.0,
    "suspended": 1.0,
    "injured reserve": 1.0,
    "doubtful": 0.70,
    "questionable": 0.35,
    "day-to-day": 0.30,
    "probable": 0.0,
    "available": 0.0,
}


def normalize_status(status: str) -> str:
    if not status:
        return "available"
    s = str(status).strip().lower().replace("_", " ")
    if "out" in s and "day" not in s:
        return "out"
    if "doubt" in s:
        return "doubtful"
    if "question" in s:
        return "questionable"
    if "day" in s and "day" in s:
        return "day-to-day"
    if "probable" in s:
        return "probable"
    if "available" in s:
        return "available"
    if "suspend" in s:
        return "suspended"
    return s or "available"


def status_worsened(prev: Optional[str], current: str) -> bool:
    if not prev:
        return False
    return STATUS_ORDER.get(normalize_status(current), 0) > STATUS_ORDER.get(normalize_status(prev), 0)


# ----------------------------------------------------------------------------
# Ajustes persistentes
# ----------------------------------------------------------------------------
DEFAULT_SETTINGS: Dict[str, Any] = {
    "data_source": "auto",              # auto | nba_api | espn
    "balldontlie_api_key": "",
    "odds_api_key": "",
    "odds_regions": "us",
    "odds_refresh_seconds": 300,
    "odds_live_refresh_seconds": 60,
    "odds_live_window_minutes": 30,
    "odds_cache_ttl": 45,
    "auto_close_on_start": True,
    "auto_calibrate_after_close": True,
    "injury_source": "auto",            # auto | espn | official_pdf
    "cache_ttl_stats": 3 * 3600,
    "cache_ttl_games": 15 * 60,
    "cache_ttl_injuries": 10 * 60,
    "cache_ttl_players": 12 * 3600,
    "request_timeout": 25,
    "max_retries": 3,
    "min_seconds_between_calls": 0.35,
    "ui_scale": 1.0,
    "show_ev_threshold": 2.0,
    "default_stake": 10.0,
}


class Settings:
    """Gestor de ajustes thread-safe con persistencia JSON y override por entorno."""

    _ENV_KEYS = {
        "balldontlie_api_key": "BALLDONTLIE_API_KEY",
        "odds_api_key": "ODDS_API_KEY",
        "data_source": "NBA_DATA_SOURCE",
    }

    def __init__(self, path: Path = SETTINGS_PATH):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._data: Dict[str, Any] = dict(DEFAULT_SETTINGS)
        self.load()

    def load(self) -> None:
        with self._lock:
            if self.path.exists():
                try:
                    loaded = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        self._data.update(loaded)
                except Exception:
                    pass
            for key, env_name in self._ENV_KEYS.items():
                env_val = os.getenv(env_name)
                if env_val:
                    self._data[key] = env_val.strip()

    def save(self) -> None:
        with self._lock:
            try:
                self.path.write_text(
                    json.dumps(self._data, indent=2, ensure_ascii=False), encoding="utf-8"
                )
            except Exception:
                pass

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, DEFAULT_SETTINGS.get(key, default))

    def set(self, key: str, value: Any, persist: bool = True) -> None:
        with self._lock:
            self._data[key] = value
        if persist:
            self.save()

    def update(self, values: Dict[str, Any], persist: bool = True) -> None:
        with self._lock:
            self._data.update(values)
        if persist:
            self.save()

    def as_dict(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._data)

    @property
    def balldontlie_key(self) -> str:
        return str(self.get("balldontlie_api_key", "") or "").strip()

    @property
    def odds_key(self) -> str:
        return str(self.get("odds_api_key", "") or "").strip()


SETTINGS = Settings()
