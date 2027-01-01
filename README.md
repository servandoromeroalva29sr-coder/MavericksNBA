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

## Producción (Render)

- Blueprint: `render.yaml` (servicio `mavericks-nba-prediccion`)
- Health check: `/api/health`
- Base de solo lectura: `nba_slim.db` (descargada desde Git LFS durante el checkout)
- Los pushes a `main` activan el auto-deploy configurado en Render.

## Espejo estático para móvil (GitHub Pages)

Abre [MAVERICKS Match Center](https://servandoromeroalva29sr-coder.github.io/MavericksNBA/)
desde el móvil para consultar el snapshot estático publicado. La página carga
`docs/data/state.json`, generado desde las bases slim; el workflow de publicación
valida que el HTML no conserve marcadores Jinja y que cada partido publicado
tenga picks.

El APK incluye su propio snapshot generado al compilar y no requiere
`127.0.0.1:8765` para mostrar los picks. El backend local queda como opción
para funciones en vivo, no como dependencia de lectura.

## Base de datos

- `nba_analytics.db` — BD local completa (SQLite WAL)
- `nba_slim.db` — snapshot liviano (10MB) para producción
- `nhl_slim.db` — snapshot liviano del motor NHL
- `injuries_log` / `team_stats` — poda automática >30 días
- `games` / `predictions` / snapshots FROZEN — **nunca se borran**

## Re-análisis privado de picks

El asistente ejecuta el re-análisis localmente cuando el propietario lo pide
en el chat; no hay botón público ni endpoint de re-análisis en la interfaz.
Cada partido conserva hasta dos selecciones: el Total (mercado o línea del
modelo) y el mejor mercado secundario disponible. Sin cuota real, se muestra
`Cuota pendiente` / `EV pendiente`; una selección con EV no positivo se marca
como informativa. No se inventan precios ni se recalculan picks como si fueran
pre-partido después de iniciado el juego. Para regenerar la base slim NBA:

```powershell
python run_engine.py 2026-12-16 --reanalyze --slim --reason "solicitud del propietario"
```

Para NHL:

```powershell
python run_engine.py nhl 2026-12-16 --reanalyze --slim --reason "solicitud del propietario"
```

Las fechas usan `MAVERICKS_TZ` (por defecto `America/Caracas`). El runner
registra el diff en `logs/reanalyze_audit.jsonl` y exporta la slim; estos
comandos son internos y no se exponen en la web.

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

- `MAVERICKS_TZ` — zona horaria de la app (default `America/Caracas`;
  si zoneinfo falla, fallback seguro UTC-4). Las horas NHL se muestran
  en esta zona (`8:00 p.m. (UTC-4)`) y los partidos se agrupan por
  fecha local en ella.
- `MAVERICKS_NHL_DB` — ruta de la BD NHL (default `nhl_analytics.db`;
  en `MAVERICKS_READ_ONLY=1` se usa `nhl_slim.db` si existe).
- `MAVERICKS_NHL_CACHE_TTL` — TTL en segundos de la caché en memoria
  de `/api/state?sport=NHL` (default 180; `?fresh=1` la salta).
- `MAVERICKS_READ_ONLY=1` — la web nunca escribe: si la slim no trae
  juegos del día, `/api/state?sport=NHL` sintetiza en memoria desde
  ESPN (portero probable/confirmado cuando ESPN lo publica; fallback
  al último portero conocido en BD cuando existe). La respuesta se
  cachea 180s en memoria (fecha+BD+mtime; `?fresh=1` la salta).
- `MAVERICKS_SYNC_TOKEN` — token exigido por `GET /api/nhl/sync`
  (header `X-Sync-Token` o `?token=`). Sin configurar, el sync queda
  deshabilitado; en producción se usa el runner offline.

Motor v1.3 (Poisson + Dixon-Coles): proxies avanzados desde ESPN
(Corsi/Fenwick, PDO, PP/PK estimados, xG proxy; `metrics_source="proxy"`
— o `"external"` si una fila trae fuente externa), shrinkage a la liga,
GSAx proxy + `goalie_delta` por portero, no-vig/EV con control de
antigüedad de cuota (`odds_stale` >120 min), OT/SO explícito
(`OT_DECISION_SHARE=0.62`: 62% de los empates se deciden en OT con gol
y el resto en shootout, que decide ML/Puck Line pero no suma al Total)
y contexto de
calendario (descanso, back-to-back, 3-en-4) y lesiones por posición.

Snapshots/backtest: el runner guarda un snapshot por mercado
(`nhl_snapshots`), liquida los juegos Finales y calcula Brier,
log-loss, ROI y CLV; ver `GET /api/nhl/performance` (franja en la
vista NHL, vacío controlado si aún no hay liquidados). Horneado de
slim para Render (READ_ONLY la lee si existe; si no, la web sintetiza):

```powershell
python run_engine.py nhl 2026-12-15 --slim   # genera nhl_slim.db (45 días, VACUUM)
```

En Render conviene hornear a diario en local y commitear el slim
(nunca bloquea: sin slim, la síntesis en vivo sigue funcionando).

Recuperación retroactiva de picks congelados (NHL): si un juego ya
pasó a `in`/`post` y sus picks cambiaron por cuotas en vivo, el bake
restaura los picks pre-partido exactos en este orden —
(1) snapshot más antiguo previo al inicio en `nhl_snapshots`
(`frozen_source='recovered_snapshot'`), (2) predicción de la slim
commiteada anterior en Git (`recovered_git`), y (3) si no hay fuente,
el payload marca `frozen_missing=true` con
`frozen_reason="Sin pick congelado registrado"` y la UI muestra ese
banner en vez de un pick recalculado (nada se inventa). El runner
imprime los conteos (`=== NHL RECUPERACIÓN: snapshots=N git=N
sin_snapshot=N ===`) al hornear; las predicciones guardadas en
`pre` nacen con `is_frozen=1, frozen_source='bake'`.

v1.4: scores en vivo en `/nhl` y en **En Vivo** (selector NBA/NHL,
auto-refresh 30s solo con juegos `in` y pestaña visible, caché live
20–30s), **Tabla de Posiciones** NHL por conferencia/división
(`/api/nhl/standings`, desde `nhl_standings` o fallback calculado
desde team stats — el endpoint de standings de ESPN no expone
entradas hoy), **Enfrentamientos/Matchups** NHL con selector
(`/api/nhl/h2h?home=&away=` desde schedules de ESPN, con fallback a
cruces en BD) y **Rendimiento/Aprendizaje** NHL conectados a
`nhl_snapshots` (`/api/nhl/performance` y `/api/nhl/learning`:
Brier, log-loss, ROI, CLV, calibración, desglose por mercado y estado
congelado/sintetizado; vacío controlado `n=0` estilizado).

Métricas avanzadas opcionales (`nhl_advanced.py`):
`MAVERICKS_NHL_ADVANCED_SOURCE` (`none` por defecto, `moneypuck`,
`nst` o `custom`) + `MAVERICKS_NHL_ADVANCED_URL` (endpoint JSON
propio `{SIGLA: {xgf_pg, xga_pg, corsi_pct, fenwick_pct, hdcf_pct,
pdo, pp_pct, pk_pct, goalies:{Nombre:{gsax}}}}`, timeout 4s, caché
1h). Con datos reales el payload marca `metrics_source="external"`
y el modelo los prioriza (xG, Corsi, GSAx de portero); si la fuente
falla o falta la URL, degrada en silencio a los proxies ESPN
(`metrics_source="proxy"`). Sin player props.

Flujo diario NHL: `python run_engine.py nhl YYYY-MM-DD --slim`
(sincroniza scoreboard/stats/lesiones/porteros/standings, liquida
snapshots de juegos Finales, guarda predicciones+snapshots y
exporta `nhl_slim.db` para Render READ_ONLY; sin slim nueva, la web
sintetiza en vivo con caché).

Automatización diaria (GitHub Actions): el workflow
`.github/workflows/nhl-daily-bake.yml` corre a las **07:00 y 15:00 UTC**
(03:00 y 11:00 Caracas), liquida ayer y hornea hoy con
`scripts/nhl_daily_bake.py` —**también NBA** (`run_engine.py <ayer/hoy> --slim`
tras un sync ESPN, para que `nba_slim.db` traiga predicciones pre-partido
persistidas y los picks sobrevivan como congelados al pasar a en vivo) —,
valida ambas slims y commitea solo si cambió alguna
(`chore: auto-bake slims YYYY-MM-DD [skip ci]`, disparando el deploy
de Render). Manual: pestaña Actions → *NHL daily bake* → *Run workflow*
(opcionalmente con `date` y `dry_run`). Requiere permiso
`contents: write` (declarado en el workflow; en ajustes del repo →
Actions → Workflow permissions debe permitir escritura). Render sigue
en `MAVERICKS_READ_ONLY=1`: nunca escribe las slims desplegadas; sin
bake del día, la web sirve picks desde el snapshot en memoria de la
fase pre-partido (TTL por fecha, solo lectura).

Tests: `python -m pytest tests/test_nhl.py -v`

## Deploy en PythonAnywhere (cuenta volker, plan gratuito Beginner)

1. Clonar el repo y descargar bases slim (Git LFS):

```bash
cd /home/volker
git clone https://github.com/servandoromeroalva29sr-coder/MavericksNBA.git MAVERICKS
cd MAVERICKS
git lfs install && git lfs pull
```

2. Crear virtualenv e instalar dependencias:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements-pythonanywhere.txt
```

3. En la pestaña **Web** de PythonAnywhere:

- **WSGI file:** `/var/www/volker_pythonanywhere_com_wsgi.py` (contenido en `pythonanywhere_wsgi.py`)
- **Working directory:** `/home/volker/MAVERICKS`
- **Python version:** 3.12
- **Variables de entorno:**
  - `MAVERICKS_READ_ONLY=1`
  - `MAVERICKS_TZ=America/Caracas`
  - `MAVERICKS_NO_BACKUP=1`
  - `MAVERICKS_DB=/home/volker/MAVERICKS/nba_slim.db`
  - `MAVERICKS_NHL_DB=/home/volker/MAVERICKS/nhl_slim.db`
  - `MAVERICKS_FOOTBALL_DB=/home/volker/MAVERICKS/football_slim.db`

4. El script `deploy_pythonanywhere.sh` resume los comandos de consola (copiar y pegar).

5. Modo offline: el plan gratuito bloquea llamadas salientes a ESPN/OddsAPI. La app lee solo las bases slim horneadas por GitHub Actions y nunca intenta consultar internet en vivo. Sin cuotas reales, se muestra `Sin cuota de mercado / EV pendiente` con badge `Modelo sin cuota (Informativo)`.

## Uso en local (Windows)

Solo hay que hacer doble clic en **`INICIAR_MAVERICKS.bat`**:

- Activa el entorno virtual `.venv`
- Configura `MAVERICKS_TZ=America/Caracas`
- Ejecuta `git pull --rebase origin main` + `git lfs pull` (si falla por cambios locales, avisa y continúa)
- Levanta `web_app.py` en el puerto **8765** (`http://127.0.0.1:8765/`)
- Abre automáticamente el navegador
- Muestra la IP local para acceder desde el móvil en la misma Wi-Fi (`http://<IP-LOCAL>:8765/`)

Para detener el servidor si queda colgado: **`DETENER_MAVERICKS.bat`**.

Notas:
- No requiere `MAVERICKS_READ_ONLY=1` (los refrescos en vivo funcionan).
- Puerto configurable con la variable de entorno `PORT` (default `8765`).
- El acceso desde móvil en LAN está soportado porque el servidor hace bind a `0.0.0.0`.

## Producción (Render)