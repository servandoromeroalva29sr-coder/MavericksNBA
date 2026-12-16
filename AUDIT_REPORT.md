# Auditoría técnica end-to-end — MAVERICKS V3.0 (Fase 1 · v2.2.0-AUDIT)

Alcance: conectores, motores (NBA/NHL/Fútbol), persistencia/slims/READ_ONLY,
API y bake diario. **Sin cambios visuales** (eso es Fase 2).
Método: checks ejecutables en `scripts/audit_mavericks.py` (28 chequeos sin red)
+ suite `tests/test_audit.py`. Resultado tras correcciones: **28 PASS, 0 WARN, 0 FAIL**.

## Matriz por área

| Área | Estado | Resumen |
|---|---|---|
| Conectores ESPN (pausas/headers/circuit breaker/`None→{}`) | PASS¹ | Secuencial con pacing 0.35s, UA navegador + `Accept: application/json`, 401/403 sin reintentos, parsers tolerantes a `None`/formas mixtas (score dict, strings vs objetos). ¹Ver limitaciones. |
| Motor NHL (Poisson/Dixon-Coles/proxies/OT-SO) | PASS | Regulación suma 1, 2 vías suma 1, `total_60 ≤ total_full`, shootout no suma al Total, shrinkage/PDO/portero documentados. |
| Motor NBA (`model_engine` + `analytics_service`) | PASS | Probabilidades calibradas existentes, labels de hora local en payload, picks congelados con precedencia snapshot > memoria > recálculo. |
| Motor Fútbol (`football_engine`) | PASS tras fix | 1X2 suma 1 (devig Power/Shin), EV/Kelly coherentes; cuotas redondeadas en esta fase. |
| Cuotas / no-vig / EV | **FAIL → corregido** | Salían decimales crudos de larga precisión en payloads (`1.9090909…`). Ahora redondeo a 2dp en la creación de cada fila (NBA `_game_card`, NHL `_row`, Fútbol `analyze_match`), **sin** tocar el EV (calculado con el valor crudo). Sin cuota: `ev_pct=None` + `odds_missing`, nunca `—` suelto. |
| DB / Slims | PASS | `integrity_check=ok` en ambas; predicciones sin duplicados por `game_id`; snapshots NHL sin huérfanos en slim. |
| API / contratos | PASS | Campos `pre/in/post` consistentes por deporte; `start_time_label` con AM/PM+zona; `frozen_missing` NHL y NBA; odds numéricas redondeadas. |
| READ_ONLY / sync | PASS | Hash del archivo idéntico antes/después de un GET con slim (verificado por el script); `/api/nhl/sync` 403 sin token y en READ_ONLY. |
| Bake / GitHub Actions | PASS | Cron 07:00/15:00 UTC + dispatch manual, `contents: write`, concurrencia, validación de ambas slims, commit solo si cambia, `nba_slim.db` por LFS y `nhl_slim.db` en imagen (`.dockerignore`). |
| Tests | PASS | Cobertura de cuotas incompletas, empates/OT-SO, B2B, sin portero/cuota, `NoneType`, fecha local vs UTC, `pre→in→post`, re-bake, READ_ONLY y shapes reales de ESPN (score dict, `probables`, linescores). |

## Hallazgos y correcciones aplicadas (esta fase)

1. **FAIL · Cuotas crudas en payload** — NHL emitía `1.9090909090909092` en markets/picks/odds y NBA en los campos numéricos de `_game_card`; Fútbol pasaba la cuota tal cual. **Fix:** redondeo a 2 decimales en el punto de creación de cada fila (`nhl_engine._row`, bloque de redondeo en `_game_card` con helper `_round_odds`, `football_engine.analyze_match`). El cálculo de EV/no-vig sigue usando el valor crudo.
2. **Verificado sin cambios (PASS)**: sumas de probabilidad NHL (regulación/2 vías), `total_60 ≤ total_full`, 1X2 de Fútbol suma 1, `ev_pct=None` sin cuota en los tres motores, máx. 2 picks y cero player props, integridad/duplicados/huérfanos en slims, hash estable en READ_ONLY, protecciones del sync y configuración del bake.
3. Hallazgos de fases previas ya corregidos y re-verificados por esta auditoría: `_format_odds` ya no devuelve `—`, `_get_odds_from_pred` tolera floats, parsers toleran score-dict/`None`, y la semántica naive de `tzutil` (hora pared Caracas) quedó documentada en el propio helper.

## Limitaciones reales (no resolubles solo con código)

- **Standings ESPN**: el endpoint público no expone entradas para hockey (404/vacío verificado); la tabla se calcula desde team stats (GP/W/L/OTL/PTS/GF/GA) con conferencia/división mapeadas. PP%/PK% de standings salen de proxies del modelo.
- **Métricas avanzadas NHL**: ESPN no publica bloqueos ni oportunidades PP/PK de temporada; xG/Corsi/HDCF/PDO/GSAx son proxies documentados (`metrics_source="proxy"`). El adaptador externo (`MAVERICKS_NHL_ADVANCED_SOURCE` + URL) existe y degrada a proxy en silencio, pero sin una fuente configurada no hay datos reales que importar.
- **Cuotas en vivo incompletas**: ESPN interrumpe líneas al empezar los juegos (ventanas sin ML/spread/total de un lado); la UI muestra `Línea pendiente`/`EV pendiente` y los picks congelados/snapshot cubren el hueco — no hay forma de inventar la cuota que ESPN no emite.
- **Relojes naive NBA**: los `start_time` guardados son hora pared del servidor de sincronización; se interpretan en `MAVERICKS_TZ` (Caracas). Los timestamps con `Z` (NHL) son exactos siempre.
- **Frescura de slims**: el primer auto-bake programado corre en la próxima ventana del cron (o al disparar el workflow a mano); entre tanto, la síntesis en memoria + TTL cubre las fechas nuevas sin escribir en READ_ONLY.

## Fase 2 (identificado, NO ejecutado aquí)

Congelado visual permanente de picks, transparencia del dashboard y del portal a pantalla completa, corrección de la píldora `MañanaHoy`, chips cortados en anchos intermedios y contradicción de Tendencias vs Top Picks — todo queda para la fase visual, sin tocar datos ni lógica.
