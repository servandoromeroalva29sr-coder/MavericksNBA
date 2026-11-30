# MAVERICKS

Dashboard web local para mercados de equipo de la NBA: Moneyline, Spread,
Total del partido y Team Totals. No incluye props de jugadores.

## Ejecutar

Requisitos: Windows y Python 3.12 o compatible.

```powershell
cd "C:\Users\Jose\Documents\NBA PREDICCION"
.\.venv\Scripts\python.exe main.py
```

También puede hacerse doble clic en `run.bat`. El navegador abre
`http://127.0.0.1:8765/`.

No se necesita API key ni servicio externo pagado. The Odds API puede
añadirse opcionalmente mediante `ODDS_API_KEY`, pero no es necesaria para
usar el calendario, las estadísticas públicas o las líneas manuales.

## Fuentes y actualización

- ESPN scoreboard público como fuente principal de calendario, marcador,
  cuarto/reloj, estado final y líneas publicadas por ESPN.
- NBA CDN como fuente secundaria de marcador/fallback.
- ESPN team statistics público para Pace, puntos, eficiencia y Four Factors.
- ESPN injury reports público, filtrados por equipo y partido.
- SQLite conserva calendario, resultados, líneas manuales, lesiones,
  predicciones, pesos, parlays y muestras de entrenamiento.

Cuando una línea real no está disponible, la interfaz muestra
`Sin línea publicada`. Nunca presenta una línea sugerida por el modelo como
línea real. Las entradas manuales se distinguen como `Manual` y tienen
prioridad sobre importaciones automáticas.

Los partidos en vivo solicitan ESPN con un intervalo mínimo de 25 segundos.
El navegador consulta el estado cada 15 segundos sin cachear la respuesta
HTTP. La hora de sincronización, estado, periodo, reloj y fuente se muestran
en la cabecera. El servidor protege contra datos atrasados: no permite que
una fuente registre un estado Final/periodo anterior más avanzado que el
estado existente y combina marcadores conservando el periodo o reloj más
avanzado.

## Interfaz

- Barra superior con Dashboard, Líneas y Mercados, Parley y Rendimiento.
- Selector Hoy, Mañana, 7 días y fecha manual.
- Lista cronológica de partidos con estado y marcador.
- Cabecera amplia del partido seleccionado.
- Predicciones claras: ganador, spread, total y team totals.
- Comparativa entre proyección y línea real, diferencia (`Δ`), probabilidad,
  probabilidad implícita, EV y etiqueta de valor.
- Bajas activas visibles primero y bajas sin impacto cuantificado en secundario.
- Constructor de parley con cuota, probabilidad independiente/correlacionada,
  EV, Kelly y pago potencial.
- Rendimiento reciente por Moneyline, Spread, Total y Team Totals.
- Al finalizar un partido, cada selección guardada se marca como acierto, fallo,
  push o no evaluada; spreads, totales y team totals sin línea real no se puntúan.
- Historial corto de predicciones finalizadas con selección, marcador y resultado,
  además del estado de aprendizaje y la versión activa del modelo.

## Líneas manuales

En el panel **Líneas y mercados**, despliega
**Ingresar o ajustar líneas manualmente**:

- Línea: `-5.5`, `223.5`, `112.5`.
- Cuota: americana `-110` / `+105` o decimal `1.91` / `2.05`.

Al guardar se guardan en SQLite para ese partido. Las líneas manuales no se
sobrescriben al refrescar fuentes automáticas.

## Modelo y calibración

El motor combina:

- Temporada y forma L5/L10.
- Pace, ORtg, DRtg, Net Rating.
- Splits local/visitante.
- Descanso y back-to-back.
- Four Factors: eFG%, turnovers, rebote ofensivo y FT rate.
- Impacto agregado y incertidumbre por bajas.

Al finalizar un partido, el flujo post-partido liquida predicciones,
reconstruye muestras compatibles y ejecuta calibración controlada con
validación temporal cuando hay datos suficientes. Las versiones candidatas
se guardan en `model_weights`; no hay garantía de mejora si no existe
muestra suficiente o la validación no supera el modelo vigente.
La liquidación se reintenta después de una actualización aunque el servidor
haya perdido la transición a estado final. Cada mercado solo cuenta en el
rendimiento histórico si tenía una línea real guardada; la proyección base no
se presenta como una apuesta ganada o perdida.

## Archivos principales

```text
main.py              punto de entrada web
run.bat              lanzador Windows
web_app.py           servidor HTTP, API JSON y orquestación
analytics_service.py combinación de partidos, lesiones, modelo y líneas
data_connectors.py   ESPN/NBA públicos, calendario, marcador y estadísticas
database.py          esquema SQLite y persistencia
model_engine.py      proyección, mercados, EV, Kelly y correlaciones
training_engine.py   liquidación, muestras y calibración
config.py            marca, rutas, pesos y ajustes
web/index.html       estructura del dashboard
web/style.css        diseño responsive estilo deportivo
web/app.js           navegación, estado en vivo y formularios
```

## Verificar que todo corre limpio

```powershell
cd "C:\Users\Jose\Documents\NBA PREDICCION"
.\.venv\Scripts\python.exe -c "import web_app, analytics_service, model_engine"
node --check web\app.js
.\.venv\Scripts\python.exe test_market_picks.py
.\.venv\Scripts\python.exe test_prediction_settlement.py
```

Todos deben terminar en `OK` / `imports OK` sin errores. Luego arranca con
`.\.venv\Scripts\python.exe main.py` y abre `http://127.0.0.1:8765/`.

Archivo: `nba_analytics.db`.

Las tablas principales son `teams`, `team_stats`, `games`,
`injuries_log`, `predictions`, `market_lines`, `model_weights`,
`training_samples`, `parlays` y `settings_meta`.
