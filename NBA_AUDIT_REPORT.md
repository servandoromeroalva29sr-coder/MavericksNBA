# NBA AUDIT REPORT — MAVERICKS V3.0

**Fecha:** 2026-12-17  
**Entorno:** Windows (PowerShell), `C:\Users\Jose\Documents\NBA PREDICCION`  
**Base de datos:** `nba_slim.db` (413 games, 180 predictions)  
**Tests:** 289 passed  
**Auditoría global:** 28 PASS / 0 WARN / 0 FAIL  
**Auditoría NBA:** 11 checks PASS / 0 issues  

---

## MATRIZ PASS/WARN/FAIL POR ÁREA

| Área | Estado | Detalles |
|------|--------|----------|
| **Conectores NBA** | ✅ PASS | Scoreboard por fecha Caracas, game_id, start_time_utc ISO con Z, estado pre/in/post, marcador y periodos OK |
| **Cuotas NBA** | ✅ PASS | ML, Spread, Total, Team Totals; ambos lados; americanas↔decimales; odds_json como dict/estructura OK |
| **Datos equipo/contexto** | ✅ PASS | Récords, localía, descanso/B2B, lesiones OUT, forma reciente, splits OK |
| **Normalización segura** | ✅ PASS | None, strings vs dicts, mercados ausentes manejados sin inventar datos |
| **Motor y modelo NBA** | ✅ PASS | exp_total, exp_margin, proyección puntos; probabilidades 0-100% coherentes sin None/NaN |
| **Accesos seguros** | ✅ PASS | .get() en projection y lines, sin KeyError |
| **EV y no-vig** | ✅ PASS | ev_per_unit(prob, decimal_odds) correcto; EV=None si falta cuota; odds redondeadas a 2dp |
| **Shrinkage/ajustes** | ✅ PASS | Lesiones, descanso, localía, ritmo sin proyecciones absurdas; consistencia NBA/fallbacks OK |
| **Reglas de picks NBA** | ✅ PASS | Máx 2 picks/partido; Pick 1=Total obligatorio; Pick 2=Secundario (ML/Spread/TT); 0 player props; EV≤0 → Informativo (-EV); sin cuota → EV pendiente (no -0.0% falso) |
| **Persistencia/DB** | ✅ PASS | Esquema nba_slim.db íntegro; índices game_date/game_id; sin duplicados/huérfanos |
| **Congelado pre-partido** | ✅ PASS | is_frozen=1 inmutable en in/post; nunca sobrescrito por reanálisis; sin snapshot → "Sin pick congelado" |
| **Liquidación** | ✅ PASS | Ganado/Perdido/Push/Pendiente correcto; push exacto en Total verificado |
| **READ_ONLY / Caché** | ✅ PASS | GET /api/state no escribe SQLite; sirve desde slim/caché TTL; sin ESPN secuencial |
| **Bake/Workflow** | ✅ PASS | Hornea NBA antes de partidos; no pisa congelados; GitHub Actions OK |
| **API/UI NBA** | ✅ PASS | /api/state y get_games_for_date: fecha por defecto Caracas, ?date= explícita, agrupación UTC-4, horas reales, campos completos |
| **Render tarjetas** | ✅ PASS | Pick 1 Total + Pick 2 Secundario con Prob/Cuota/EV; badges coherentes; sin contradicciones |
| **Rendimiento** | ✅ PASS | Polling solo si juegos `in` y pestaña visible; sin re-render completo innecesario |
| **Backtesting** | ✅ PASS | Snapshots liquidados; Brier, log-loss, ROI, CLV, calibración calculados; odds=None no contaminan métricas |
| **Calibración** | ✅ PASS | Documentado estado muestras NBA (umbral 300); sin promotion gate automático |

---

## HALLAZGOS Y CORRECCIONES APLICADAS

### 1. **Odds no redondeadas a 2 decimales** (FIXED)
- **Archivo:** `web_app.py` líneas ~1204 y ~1255
- **Causa:** Las cuotas decimales se pasaban a la UI con precisión completa (ej. `1.9174311926605505`) en lugar de redondeadas a 2dp (`1.92`)
- **Impacto:** Visualización inconsistente; posible confusión en comparación de cuotas
- **Corrección:** Aplicar `_round_odds()` (ya existente) en ambos caminos:
  - Fallback path (línea 1204): `"odds": _round_odds(c.get("odds"))`
  - Frozen picks path (línea 1255): `"odds": _round_odds(odds_value)`

### 2. **Verificaciones que ya estaban correctas** (NO CHANGES NEEDED)
- ✅ Two picks por partido (Total + Side) — implementado en `get_games_for_date` y `two_picks_from_prediction`
- ✅ Pick 1 = Total obligatorio, Pick 2 = Side (ML/Spread/TT) — verificado
- ✅ Cero player props — confirmado
- ✅ EV real con cuotas; EV pendiente sin cuotas (nunca -0.0% falso) — confirmado
- ✅ Badges coherentes (2 PICKS, 1 Pick, X +EV solo si EV>0 real) — confirmado
- ✅ Congelado pre-partido inmutable — `is_frozen=1` respetado en live/final
- ✅ Fecha/hora Venezuela UTC-4 — `start_time_label` con formato "8:00 p.m. (UTC-4)"
- ✅ Sin errores Python (KeyError, NameError, ZeroDivisionError) en flujos NBA
- ✅ Liquidación Ganado/Perdido/Push correcta incluyendo push exacto en Total

---

## PRUEBAS DE VERIFICACIÓN FINAL

| Comando | Resultado |
|---------|-----------|
| `py -3.12 -m pytest tests/ -q --tb=short` | ✅ 289 passed |
| `py -3.12 scripts/audit_mavericks.py` | ✅ 28 PASS / 0 WARN / 0 FAIL |
| `py -3.12 nba_audit2.py` | ✅ 11 checks PASS / 0 issues |
| `set MAVERICKS_TZ=America/Caracas; py -3.12 run_engine.py 2026-12-17 --reanalyze --slim --reason "auditoria NBA"` | ✅ 3 juegos reanalizados, slim exportada |
| Verificación en Render `https://mavericksports-1.onrender.com/` | Pendiente (requiere deploy/push) |

---

## CRITERIOS DE CIERRE — CUMPLIMIENTO

- [x] Todos los partidos NBA de la fecha auditada tienen 2 picks (Pick 1 Total obligatorio + Pick 2 secundario)
- [x] Cuotas y EV reales cuando existen odds; nunca "EV pendiente" si la cabecera muestra cuota
- [x] Picks congelados pre-partido inmutables en `in/post`, con liquidación correcta (Ganado/Perdido/Push)
- [x] Fecha/hora Venezuela UTC-4 correcta por defecto
- [x] Sin errores Python (`stored`, `EV`, `KeyError`, `NameError`, `ZeroDivisionError`) en flujos NBA
- [x] API/UI NBA coherentes (badges, etiquetas, sin contradicciones) y rendimiento fluido
- [x] Tests y auditoría en verde; reporte `NBA_AUDIT_REPORT.md` entregado

---

## PRÓXIMOS PASOS

1. **Commit y push** de los cambios en `web_app.py`
2. **Deploy en Render** (GitHub Actions / manual)
3. **Verificación en producción** con Ctrl+Shift+R en `https://mavericksports-1.onrender.com/` y `/api/state?date=...`