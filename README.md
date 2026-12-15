# MAVERICKS 3.0

NBA prediction engine — 100% team markets (ML / Spread / Total). No player props.

## Arquitectura

| Módulo | Rol |
|--------|-----|
| `main.py` | Entrypoint: valida BD, arranca `web_app.serve()` |
| `web_app.py` | Servidor HTTP (`http.server`) + API JSON + render Jinja2 |
| `analytics_service.py` | Orquestación: features, lesiones, picks, explicaciones |
| `model_engine.py` | Motor: proyección Pace/ORtg/DRtg, probabilidades normales, calibración |
| `database.py` | SQLite (WAL): 18 tablas, queries, upserts |
| `data_connectors.py` | ESPN API, injuries, market lines |
| `training_engine.py` | Entrenamiento, pesos, liquidación (`settle_predictions`) |
| `scripts/update_slim_db.py` | Fase 1: In Progress→Final, settle, injuries, poda, VACUUM |
| `tests/test_fase3.py` | 11 pytest tests |

## Local

```powershell
# Arrancar servidor (Python 3.12 del sistema, NO .venv)
python main.py
# → http://127.0.0.1:8765/

# Tests
python -m pytest tests/ -v

# Actualizar slim DB (lesiones + liquidación + poda)
python scripts/update_slim_db.py
```

## Producción (Fly.io)

- URL: https://mavericks-nba-prediccion.fly.dev/
- Deploy: `fly deploy --depot=false -a mavericks-nba-prediccion`
- Volumen persistente: `/data/nba_analytics.db`
- Auto-update: GitHub Actions cada 2h (`update-slim-db.yml`) → push → Fly recarga

## Base de datos

- `nba_analytics.db` — BD local completa (SQLite WAL)
- `nba_slim.db` — snapshot liviano (10MB) para producción
- `injuries_log` / `team_stats` — poda automática >30 días
- `games` / `predictions` / snapshots FROZEN — **nunca se borran**

## Fuentes

- ESPN API: `site.web.api.espn.com` (lesiones, summary, scores)
- Sin suscripciones, sin player props, $0 costo

## NHL (sección «NHL» en la barra lateral)

Dominio separado de NBA, mismo paradigma (Moneyline 2 vías con OT/SO,
Puck Line, Total Over/Under y Team Totals; máx. 2 picks por partido,
sin player props). Vista: `/nhl` o clic en **NHL** bajo «Fútbol»;
API: `GET /api/state?sport=NHL&date=YYYY-MM-DD`.

| Pieza | Ruta |
|---|---|
| Conector ESPN secuencial (scoreboard/stats/injuries/summary porteros) | `data_connectors.py` (`NHLConnector`) |
| Modelo Poisson de goles esperados + portero/descanso | `nhl_engine.py` |
| Persistencia `nhl_*` (SQLite WAL, `sport='NHL'`) | `nhl_db.py` |
| Runner offline (sincroniza y guarda predicciones) | `python run_engine.py nhl 2026-12-15` |
| Sync web (solo no-READ_ONLY) | `GET /api/nhl/sync?date=YYYY-MM-DD` |

Variables de entorno:

- `MAVERICKS_NHL_DB` — ruta de la BD NHL (default `nhl_analytics.db`;
  en `MAVERICKS_READ_ONLY=1` se usa `nhl_slim.db` si existe).
- `MAVERICKS_READ_ONLY=1` — la web nunca escribe: si la slim no trae
  juegos del día, `/api/state?sport=NHL` sintetiza en memoria desde
  ESPN (portero probable/confirmado cuando ESPN lo publica; fallback
  al último portero conocido en BD cuando existe). La respuesta se
  cachea 180s en memoria (fecha+BD+mtime; `?fresh=1` la salta).
- `MAVERICKS_SYNC_TOKEN` — token exigido por `GET /api/nhl/sync`
  (header `X-Sync-Token` o `?token=`). Sin configurar, el sync queda
  deshabilitado; en producción se usa el runner offline.

Tests: `python -m pytest tests/test_nhl.py -v`