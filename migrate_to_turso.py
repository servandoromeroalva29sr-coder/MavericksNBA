#!/usr/bin/env python3
"""
Migración masiva SQLite -> Turso usando HTTP API v2/pipeline con esquema completo.
Incluye configuración SSL robusta + verify=False para evitar SSLEOFError por firewall/antivirus.
"""
import os
import sqlite3
import sys
import ssl
import requests
import urllib3
from pathlib import Path
from requests.adapters import HTTPAdapter
from urllib3.poolmanager import PoolManager

# Deshabilitar warnings de SSL inseguro
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# Tablas en orden de dependencias (FKs)
TABLES = [
    "teams",
    "team_stats",
    "games",
    "injuries_log",
    "predictions",
    "market_lines",
    "model_weights",
    "training_samples",
    "parlays",
    "settings_meta",
]

BATCH_SIZE = 1000  # sentencias por petición HTTP


# ===== CONFIGURACIÓN SSL ROBUSTA =====
class TLSAdapter(HTTPAdapter):
    """HTTPAdapter que fuerza TLS 1.2+ y deshabilita proxies del sistema."""
    def init_poolmanager(self, *args, **kwargs):
        ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        kwargs['ssl_context'] = ctx
        return super().init_poolmanager(*args, **kwargs)


def create_session():
    """Crea una sesión requests con configuración SSL robusta."""
    session = requests.Session()
    session.mount('https://', TLSAdapter())
    session.trust_env = False  # Deshabilita proxies del sistema (CLAVE)
    return session


# Esquema completo
SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS teams (
    team_id      INTEGER PRIMARY KEY,
    abbreviation TEXT UNIQUE NOT NULL,
    full_name    TEXT,
    city         TEXT,
    nickname     TEXT,
    espn_id      TEXT,
    conference   TEXT,
    division     TEXT,
    updated_at   TEXT
);

CREATE TABLE IF NOT EXISTS team_stats (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    team_abbr        TEXT NOT NULL,
    as_of_date       TEXT NOT NULL,
    season           TEXT NOT NULL,
    gp               INTEGER DEFAULT 0,
    wins             INTEGER DEFAULT 0,
    losses           INTEGER DEFAULT 0,
    pts_pg           REAL,
    opp_pts_pg       REAL,
    pace             REAL,
    ortg             REAL,
    drtg             REAL,
    net_rtg          REAL,
    efg_pct          REAL,
    tov_pct          REAL,
    orb_pct          REAL,
    ft_rate          REAL,
    opp_efg_pct      REAL,
    opp_tov_pct      REAL,
    opp_orb_pct      REAL,
    opp_ft_rate      REAL,
    home_gp          INTEGER DEFAULT 0,
    home_wins        INTEGER DEFAULT 0,
    home_pts_pg      REAL,
    home_opp_pts_pg  REAL,
    home_pace        REAL,
    home_ortg        REAL,
    home_drtg        REAL,
    away_gp          INTEGER DEFAULT 0,
    away_wins        INTEGER DEFAULT 0,
    away_pts_pg      REAL,
    away_opp_pts_pg  REAL,
    away_pace        REAL,
    away_ortg        REAL,
    away_drtg        REAL,
    l5_wins          INTEGER DEFAULT 0,
    l5_losses        INTEGER DEFAULT 0,
    l5_pts_pg        REAL,
    l5_opp_pts_pg    REAL,
    l5_margin        REAL,
    l5_ortg          REAL,
    l5_drtg          REAL,
    l5_pace          REAL,
    l10_wins         INTEGER DEFAULT 0,
    l10_losses       INTEGER DEFAULT 0,
    l10_pts_pg       REAL,
    l10_opp_pts_pg   REAL,
    l10_margin       REAL,
    l10_ortg         REAL,
    l10_drtg         REAL,
    l10_pace         REAL,
    last_game_date   TEXT,
    rest_days        INTEGER,
    b2b              INTEGER,
    source           TEXT DEFAULT 'espn',
    ff_opp_estimated INTEGER DEFAULT 1,
    updated_at       TEXT
);

CREATE TABLE IF NOT EXISTS games (
    game_id          TEXT PRIMARY KEY,
    game_date        TEXT NOT NULL,
    start_time       TEXT,
    season           TEXT,
    season_type      TEXT,
    home_abbr        TEXT NOT NULL,
    away_abbr        TEXT NOT NULL,
    home_team_id     INTEGER,
    away_team_id     INTEGER,
    status           TEXT,
    home_score       INTEGER,
    away_score       INTEGER,
    venue            TEXT,
    source           TEXT,
    home_rest        INTEGER,
    away_rest        INTEGER,
    home_b2b         INTEGER,
    away_b2b         INTEGER,
    updated_at       TEXT,
    period           INTEGER,
    clock            TEXT,
    status_detail    TEXT,
    live_summary     TEXT,
    period_scores_json TEXT,
    source_game_id   TEXT,
    boxscore_json    TEXT,
    live_plays_json  TEXT,
    finalized_at     TEXT,
    lineups_json     TEXT,
    locked_at        TEXT
);

CREATE TABLE IF NOT EXISTS injuries_log (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id                TEXT,
    team_abbr              TEXT,
    player_name            TEXT,
    status                 TEXT,
    prev_status            TEXT,
    reason                 TEXT,
    is_change              INTEGER,
    is_key_player          INTEGER,
    impact_pts             REAL,
    manual                 INTEGER,
    source                 TEXT,
    snapshot_date          TEXT,
    snapshot_ts            TEXT,
    off_impact_pts         REAL DEFAULT 0,
    def_impact_pts         REAL DEFAULT 0,
    player_context_json    TEXT,
    report_time_utc        TEXT
);

CREATE TABLE IF NOT EXISTS predictions (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id                 TEXT NOT NULL,
    created_at              TEXT,
    updated_at              TEXT,
    model_version           INTEGER,
    features_json           TEXT,
    home_poss               REAL,
    away_poss               REAL,
    home_pts                REAL,
    away_pts                REAL,
    exp_margin              REAL,
    exp_total               REAL,
    prob_home_ml            REAL,
    prob_away_ml            REAL,
    prob_home_spread        REAL,
    prob_away_spread        REAL,
    prob_over               REAL,
    prob_under              REAL,
    prob_home_tt_over       REAL,
    prob_home_tt_under      REAL,
    prob_away_tt_over       REAL,
    prob_away_tt_under      REAL,
    spread_line             REAL,
    total_line              REAL,
    home_tt_line            REAL,
    away_tt_line            REAL,
    odds_json               TEXT,
    ev_json                 TEXT,
    settled                 INTEGER,
    actual_home_score       INTEGER,
    actual_away_score       INTEGER,
    actual_margin           REAL,
    actual_total            REAL,
    res_ml                  INTEGER,
    res_spread              INTEGER,
    res_total               INTEGER,
    res_home_tt             INTEGER,
    res_away_tt             INTEGER,
    brier_ml                REAL,
    err_margin              REAL,
    err_total               REAL,
    settled_at              TEXT,
    notes                   TEXT,
    closing_spread          REAL,
    closing_total           REAL,
    closing_ml_home         REAL,
    closing_ml_away         REAL,
    clv_spread              REAL,
    clv_total               REAL,
    clv_ml                  REAL,
    log_loss                REAL,
    clv_spread_pct          REAL,
    clv_total_pct           REAL,
    clv_ml_pct              REAL,
    clv_spread_fair_prob    REAL,
    clv_total_fair_prob     REAL,
    clv_ml_fair_prob        REAL,
    clv_spread_beat         REAL,
    clv_total_beat          REAL,
    clv_ml_beat             REAL,
    kelly_spread_stake      REAL,
    kelly_spread_ev         REAL,
    kelly_total_stake       REAL,
    kelly_total_ev          REAL,
    kelly_ml_stake          REAL,
    kelly_ml_ev             REAL
);

CREATE TABLE IF NOT EXISTS market_lines (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id         TEXT NOT NULL,
    market          TEXT NOT NULL,
    selection       TEXT NOT NULL,
    line            REAL,
    odds            REAL,
    odds_input      TEXT,
    updated_at      TEXT,
    source          TEXT,
    is_manual       INTEGER,
    bookmaker       TEXT,
    frozen          INTEGER,
    frozen_at       TEXT,
    captured_at_utc TEXT,
    is_opening      INTEGER,
    is_closing      INTEGER,
    is_frozen       INTEGER
);

CREATE TABLE IF NOT EXISTS model_weights (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    version             INTEGER,
    created_at          TEXT,
    season_weight       REAL,
    l10_weight          REAL,
    home_court          REAL,
    b2b_penalty         REAL,
    rest_bonus          REAL,
    injury_factor       REAL,
    pace_blend          REAL,
    margin_sd           REAL,
    total_sd            REAL,
    team_total_sd       REAL,
    ff_weight           REAL,
    mae_margin          REAL,
    mae_total           REAL,
    brier_ml            REAL,
    acc_ml              REAL,
    acc_spread          REAL,
    acc_total           REAL,
    acc_tt              REAL,
    n_games             INTEGER,
    is_active           INTEGER,
    notes               TEXT,
    rating_shrink       REAL
);

CREATE TABLE IF NOT EXISTS training_samples (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id             TEXT NOT NULL,
    game_date           TEXT,
    features_json       TEXT,
    actual_margin       REAL,
    actual_total        REAL,
    actual_home_score   INTEGER,
    actual_away_score   INTEGER,
    source              TEXT,
    created_at          TEXT
);

CREATE TABLE IF NOT EXISTS parlays (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at  TEXT,
    legs_json   TEXT,
    odds        REAL,
    prob        REAL,
    ev          REAL,
    stake       REAL,
    status      TEXT,
    payout      REAL,
    notes       TEXT
);

CREATE TABLE IF NOT EXISTS settings_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""

TABLES = [
    "teams",
    "team_stats",
    "games",
    "injuries_log",
    "predictions",
    "market_lines",
    "model_weights",
    "training_samples",
    "parlays",
    "settings_meta",
]

BATCH_SIZE = 1000


def to_hrana_value(val):
    """Convierte valor Python a formato Hrana tipado correcto."""
    if val is None:
        return {"type": "null"}
    elif isinstance(val, bool):
        return {"type": "integer", "value": "1" if val else "0"}
    elif isinstance(val, int):
        return {"type": "integer", "value": str(val)}
    elif isinstance(val, float):
        return {"type": "float", "value": val}
    elif isinstance(val, str):
        return {"type": "text", "value": val}
    elif isinstance(val, bytes):
        return {"type": "blob", "value": val.hex()}
    else:
        return {"type": "text", "value": str(val)}


def get_columns(conn, table):
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def execute_schema(session, api_url, headers):
    """Crea el esquema en Turso."""
    print("=== Creando esquema en Turso ===")
    statements = [s.strip() for s in SCHEMA.strip().split(";") if s.strip()]
    
    for i, stmt in enumerate(statements):
        payload = {"requests": [{"type": "execute", "stmt": {"sql": stmt}}]}
        try:
            resp = session.post(api_url, headers=headers, json=payload, timeout=30, verify=False)
            resp.raise_for_status()
            print(f"  Statement {i+1}/{len(statements_list)} OK")
        except Exception as e:
            print(f"  ERROR en statement {i+1}: {e}")
            if hasattr(e, 'response') and e.response is not None:
                print(f"  Response: {e.response.text[:500]}")
            return False
    print("Esquema creado correctamente")
    return True


def to_hrana_value(val):
    """Convierte valor Python a formato Hrana tipado correcto."""
    if val is None:
        return {"type": "null"}
    elif isinstance(val, bool):
        return {"type": "integer", "value": "1" if val else "0"}
    elif isinstance(val, int):
        return {"type": "integer", "value": str(val)}
    elif isinstance(val, float):
        return {"type": "float", "value": val}
    elif isinstance(val, str):
        return {"type": "text", "value": val}
    elif isinstance(val, bytes):
        return {"type": "blob", "value": val.hex()}
    else:
        return {"type": "text", "value": str(val)}


def get_columns(conn, table):
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def migrate_table(conn, session, api_url, headers, table, batch_size=1000):
    print(f"\n=== Migrando: {table} ===")
    
    cols = get_columns(conn, table)
    if not cols:
        print(f"  Tabla no existe, saltando")
        return 0
    
    total = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    if total == 0:
        print("  Vacía, saltando")
        return 0
    
    print(f"  Total filas: {total:,}")
    
    cols_str = ", ".join(cols)
    sql = f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['?'] * len(cols))})"
    
    offset = 0
    total_done = 0
    
    while True:
        rows = conn.execute(
            f"SELECT * FROM {table} LIMIT {BATCH_SIZE} OFFSET {offset}"
        ).fetchall()
        
        if not rows:
            break
        
        requests_payload = []
        for row in rows:
            args = [to_hrana_value(row[col]) for col in row.keys()]
            requests_payload.append({
                "type": "execute",
                "stmt": {
                    "sql": f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['?'] * len(cols))})",
                    "args": args
                }
            })
        
        payload = {"requests": requests_payload}
        
        try:
            resp = session.post(api_url, headers=headers, json=payload, timeout=60, verify=False)
            resp.raise_for_status()
        except Exception as e:
            print(f"  ERROR en lote: {e}")
            if hasattr(e, 'response') and e.response is not None:
                print(f"  Response: {e.response.text[:500]}")
            return total_done
        
        total_done += len(rows)
        offset += BATCH_SIZE
        print(f"  Migrados {total_done:,}/{total:,} ({100*total_done/total:.1f}%)")
        
        if len(rows) < BATCH_SIZE:
            break
    
    return total_done


def main():
    print("=== Migración completa SQLite -> Turso (con esquema + SSL robusto) ===")
    
    url = os.environ.get("TURSO_DATABASE_URL")
    token = os.environ.get("TURSO_AUTH_TOKEN")
    if not url or not token:
        print("ERROR: Define TURSO_DATABASE_URL y TURSO_AUTH_TOKEN")
        return 1
    
    if url.startswith("libsql://"):
        url = "https://" + url[9:]
    
    api_url = url.rstrip("/") + "/v2/pipeline"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    
    local_db = Path(__file__).parent / "nba_analytics.db"
    if not local_db.exists():
        print(f"ERROR: No existe {local_db}")
        return 1
    
    # Crear sesión SSL robusta
    session = create_session()
    
    print(f"BD local: {local_db}")
    print(f"API URL: {api_url}")
    conn = sqlite3.connect(str(local_db))
    conn.row_factory = sqlite3.Row
    
    try:
        # 1. Crear esquema
        if not execute_schema(session, api_url, headers):
            return 1
        
        # 2. Migrar datos
        for table in TABLES:
            migrated = migrate_table(conn, session, api_url, headers, table)
            print(f"  -> {table}: {migrated:,} filas")
        
        print("\n=== Verificando en Turso ===")
        for table in TABLES:
            payload = {"requests": [{"type": "execute", "stmt": {"sql": f"SELECT COUNT(*) as c FROM {table}"}}]}
            r = session.post(api_url, headers=headers, json=payload, timeout=10, verify=False)
            if r.status_code == 200:
                data = r.json()
                if data.get("results") and data["results"][0].get("rows"):
                    cnt = data["results"][0]["rows"][0][0]
                    print(f"  {table}: {cnt:,} filas")
        
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    import sys
    sys.exit(main())