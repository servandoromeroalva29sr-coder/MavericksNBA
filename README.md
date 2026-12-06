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