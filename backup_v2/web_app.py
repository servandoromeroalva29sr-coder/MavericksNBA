# -*- coding: utf-8 -*-
"""Local HTTP server and JSON API for the MAVERICKS dashboard."""

from __future__ import annotations

import json
import logging
import threading
import time
import webbrowser
import os
import hmac
from collections import OrderedDict
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlencode, urlparse

from analytics_service import (
    _is_pre_game,
    _market_pick_view,
    _pick_result_from_scores,
    _primary_market_picks,
    analyze_game,
    effective_prediction_lines,
    explain_pick_value,
    explain_parlay,
    two_picks_from_prediction,
)
from agents import agents_status, ask
from config import APP_NAME, BASE_DIR, DB_PATH, normalize_abbr, team_name, local_today
from data_connectors import (
    DataConnector,
    LiveConnector,
    ESPN,
    NBA_SCOREBOARD,
    _parse_espn_event,
    _parse_nba_scoreboard,
    fetch_json_backoff,
)
from database import Database, _ROAdapter, _ROAdapter
from model_engine import (
    calibrate_probability,
    ev_per_unit,
    parlay_metrics,
    parse_odds,
)
from training_engine import close_and_learn, performance_report, settle_predictions, calibrate

LOG = logging.getLogger("mavericks.web")
WEB_DIR = BASE_DIR / "web"
SCHEDULE_REFRESH_SECONDS = 20
LIVE_REFRESH_SECONDS = 6
REFRESH_TIMEOUT_SECONDS = 45  # Máximo tiempo de espera para fuentes públicas

# ---- Caché en memoria de análisis por partido (acotada, keyed por updated_at) ----
_ANALYSIS_CACHE: "OrderedDict[tuple, Dict[str, Any]]" = OrderedDict()
_ANALYSIS_CACHE_LOCK = threading.Lock()
_ANALYSIS_CACHE_MAX = 512

# ---- Seguridad P0: modo solo lectura, token y rate-limit ----
READ_ONLY = os.environ.get("MAVERICKS_READ_ONLY") == "1"
AUTH_TOKEN = os.environ.get("MAVERICKS_TOKEN") or ""
_RATE_LOCK = threading.Lock()
_RATE_BUCKETS: Dict[str, List[float]] = {}
_RATES_LIMITS = {"/api/refresh": (3, 60), "/api/explain": (10, 60)}

# ---- Adaptador de solo lectura (mode=ro + PRAGMA query_only=ON) ----
_RO_ADAPTER: Optional[_ROAdapter] = None
_RO_ADAPTER_LOCK = threading.Lock()


def _get_ro_adapter() -> _ROAdapter:
    """Devuelve el adaptador de solo lectura (singleton)."""
    global _RO_ADAPTER
    with _RO_ADAPTER_LOCK:
        if _RO_ADAPTER is None:
            _RO_ADAPTER = Database.readonly_adapter(DB_PATH)
        return _RO_ADAPTER


def _rate_ok(client_ip: str, path: str) -> bool:
    limit = _RATES_LIMITS.get(path)
    if not limit:
        return True
    max_n, window = limit
    now = time.monotonic()
    with _RATE_LOCK:
        bucket = [t for t in _RATE_BUCKETS.get(client_ip, []) if now - t < window]
        if len(bucket) >= max_n:
            _RATE_BUCKETS[client_ip] = bucket
            return False
        bucket.append(now)
        _RATE_BUCKETS[client_ip] = bucket
        return True


def _cached_analyze(db: "Database", game: Dict[str, Any], ro_adapter: Optional[_ROAdapter] = None) -> Dict[str, Any]:
    """Devuelve el análisis del partido cacheado por (game_id, updated_at).
    Acotado (LRU) para evitar crecimiento ilimitado; respeta congelamiento
    porque la clave incluye updated_at (live/final no cambian tras congelar)."""
    gid = str(game.get("game_id") or "")
    key = (gid, str(game.get("updated_at") or ""))
    with _ANALYSIS_CACHE_LOCK:
        cached = _ANALYSIS_CACHE.get(key)
        if cached is not None:
            _ANALYSIS_CACHE.move_to_end(key)
            return cached
    analysis = analyze_game(db, game, ro_adapter=ro_adapter)
    with _ANALYSIS_CACHE_LOCK:
        _ANALYSIS_CACHE[key] = analysis
        _ANALYSIS_CACHE.move_to_end(key)
        while len(_ANALYSIS_CACHE) > _ANALYSIS_CACHE_MAX:
            _ANALYSIS_CACHE.popitem(last=False)
    return analysis


class Dashboard:
    def __init__(self) -> None:
        self.db = Database(DB_PATH)
        self.connector = DataConnector(self.db)
        self._refresh_lock = threading.Lock()
        self._refreshing = False
        self._last_attempt = 0.0
        self._refresh_result: Dict[str, Any] = {}
        self._refresh_error: Optional[str] = None
        self._live_cache: Dict[str, Dict[str, Any]] = {}
        self._live_cache_at = 0.0

    def _live_overlay(self, days: List[str]) -> Dict[str, Dict[str, Any]]:
        """Overlay de resultados EN VIVO/lectura (ESPN/NBA scoreboard) sin escribir
        la BD: respeta el modo solo lectura y la inmutabilidad de snapshots.
        Cacheado ~45 s. Prueba varias fuentes públicas ante bloqueos (403)."""
        now = time.time()
        if self._live_cache and (now - self._live_cache_at) < 45:
            return self._live_cache
        overlay: Dict[str, Dict[str, Any]] = {}
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
            "Referer": "https://www.espn.com/",
            "Accept": "application/json, text/plain, */*",
        }
        # 1) ESPN (dos hosts) por día solicitado.
        for day in days:
            compact = day.replace("-", "")
            for host, src in (
                (ESPN, "espn_live"),
                ("https://site.web.api.espn.com/apis/site/v2/sports/basketball/nba", "espnweb_live"),
            ):
                url = f"{host}/scoreboard?{urlencode({'dates': compact})}"
                try:
                    payload = fetch_json_backoff(
                        url, headers=headers, timeout=8.0, max_attempts=2, source=src
                    )
                except Exception as exc:
                    LOG.debug("Live overlay %s no disponible (%s): %s", src, day, exc)
                    payload = None
                if not payload:
                    continue
                for event in (payload.get("events") or []):
                    try:
                        game, _ = _parse_espn_event(event, day)
                    except Exception:
                        continue
                    gid = str(game.get("game_id") or "")
                    if gid:
                        overlay[gid] = game
                if overlay:
                    break
            if overlay:
                break
        # 2) NBA CDN (scoreboard de hoy) como respaldo.
        if not overlay:
            try:
                payload = fetch_json_backoff(
                    NBA_SCOREBOARD, headers=headers, timeout=8.0, max_attempts=2, source="nba_live"
                )
            except Exception as exc:
                LOG.debug("Live overlay nba_live no disponible: %s", exc)
                payload = None
            if payload:
                today = local_today().isoformat()
                for game in _parse_nba_scoreboard(payload, today):
                    gid = str(game.get("game_id") or "")
                    if gid:
                        overlay[gid] = game
        self._live_cache = overlay
        self._live_cache_at = now
        if overlay:
            LOG.info("Live overlay activo: %d partidos", len(overlay))
        return overlay

    def request_refresh(self, force: bool = False) -> bool:
        with self._refresh_lock:
            if self._refreshing:
                return False
            # Incluye ayer (juegos nocturnos aún en curso) además de hoy.
            today_local = local_today()
            live_games = self.db.get_games(
                (today_local - timedelta(days=1)).isoformat(), days=2
            )
            live = any(str(game.get("status") or "").lower() == "in progress"
                       for game in live_games)
            minimum = 0 if force else LIVE_REFRESH_SECONDS if live else SCHEDULE_REFRESH_SECONDS
            if time.monotonic() - self._last_attempt < minimum:
                return False
            self._refreshing = True
            self._last_attempt = time.monotonic()
        thread = threading.Thread(target=self._refresh_worker, daemon=True)
        thread.start()
        return True

    def _refresh_worker(self) -> None:
        # Cubre ayer + hoy + próximos días para liquidar finales recientes.
        today_local = local_today()
        start = (today_local - timedelta(days=1)).isoformat()
        before = {
            game["game_id"]: str(game.get("status") or "").lower()
            for game in self.db.get_games(start, days=8)
        }
        try:
            self._refresh_result = self.connector.refresh_scores(start, days=8)
            # Cierre automático de programados (CLV) sin tocar live/final.
            try:
                self.db.capture_closing_for_scheduled()
            except Exception as exc:
                LOG.debug("capture_closing falló: %s", exc)

            # Capturar Top 3 diario si aún no existe para hoy (se dispara en la primera actualización del día)
            today_iso = today_local.isoformat()
            if not self.db.get_daily_top3(today_iso):
                # Calcular Top 3 de juegos programados de hoy
                today_games = [g for g in self.db.get_games(today_iso, days=1)
                               if str(g.get("status") or "").lower() in ("scheduled", "pre", "pregame")]
                if today_games:
                    ro = _get_ro_adapter()
                    top3_picks = []
                    for game in today_games:
                        analysis = _cached_analyze(self.db, game, ro_adapter=ro)
                        for mkt in analysis.get("markets", []):
                            if mkt.get("ev_pct") is not None and mkt.get("ev_pct", 0) > 0:
                                top3_picks.append({
                                    "game_id": game["game_id"],
                                    "matchup": f"{game['away_abbr']} @ {game['home_abbr']}",
                                    "market": mkt.get("market"),
                                    "selection": mkt.get("selection"),
                                    "label": mkt.get("label"),
                                    "prob": mkt.get("prob"),
                                    "odds": mkt.get("odds"),
                                    "ev_pct": mkt.get("ev_pct"),
                                    "line": mkt.get("line"),
                                })
                    # Ordenar por EV y tomar top 3 (uno por partido)
                    top3_picks.sort(key=lambda x: x.get("ev_pct", 0), reverse=True)
                    seen_games = set()
                    final_top3 = []
                    for pick in top3_picks:
                        if pick["game_id"] not in seen_games:
                            seen_games.add(pick["game_id"])
                            final_top3.append(pick)
                        if len(final_top3) >= 3:
                            break
                    if final_top3:
                        self.db.save_daily_top3(today_iso, final_top3)
                        LOG.info("Top 3 diario guardado para %s: %d picks", today_iso, len(final_top3))

                    # Capturar Parley diario (3 y 6 picks) si aún no existe para hoy
                    if not self.db.get_daily_parlay(today_iso):
                        # Generar Parley de 3 (top 3 picks con más valor del día)
                        parley_3 = final_top3[:3] if len(final_top3) >= 3 else final_top3
                        
                        # Generar Parley soñador de 6 (top 6 picks con más valor, máx 2 por partido: Total + mejor Lado)
                        parley_6 = []
                        if final_top3:
                            # Reusar la lógica de renderDreamParley pero tomar hasta 6
                            cands = []
                            for game in today_games:
                                analysis = _cached_analyze(self.db, game, ro_adapter=ro)
                                for mkt in analysis.get("markets", []):
                                    if mkt.get("ev_pct") is not None and mkt.get("ev_pct", 0) > 0:
                                        cands.append({ "ev": mkt.get("ev_pct", 0), "g": game, "r": mkt })
                            cands.sort(key=lambda x: x["ev"], reverse=True)
                            seen_games = set()
                            seen_markets = set()
                            for c in cands:
                                g = c["g"]
                                mkt = c["r"]
                                market = mkt.get("market")
                                if market == "total" or (market != "total" and "side" not in seen_markets):
                                    if market == "spread" or market == "ml":
                                        seen_markets.add("side")
                                    seen_games.add(g["game_id"])
                                    parley_6.append({
                                        "game_id": g["game_id"],
                                        "matchup": f"{g['away_abbr']} @ {g['home_abbr']}",
                                        "market": mkt.get("market"),
                                        "selection": mkt.get("selection"),
                                        "label": mkt.get("label"),
                                        "prob": mkt.get("prob"),
                                        "odds": mkt.get("odds"),
                                        "ev_pct": mkt.get("ev_pct"),
                                        "line": mkt.get("line"),
                                    })
                                    if "total" in seen_markets and "side" in seen_markets:
                                        break
                            if len(parley_6) > 6:
                                parley_6 = parley_6[:6]
                            self.db.save_daily_parlay(today_iso, parley_3, parley_6)
                            LOG.info("Parley diario guardado para %s: 3=%d, 6=%d", today_iso, len(parley_3), len(parley_6))

            finalized = [
                game for game in self.db.get_games(start, days=8)
                if str(game.get("status") or "").lower() == "final"
                and before.get(game["game_id"]) != "final"
            ]
            final_predictions_pending = [
                prediction for prediction in self.db.get_unsettled_predictions()
                if str(prediction.get("status") or "").lower() == "final"
                and prediction.get("home_score") is not None
                and prediction.get("away_score") is not None
            ]
            if finalized or final_predictions_pending:
                self._refresh_result["postgame"] = close_and_learn(
                    self.db, connector=self.connector, auto_calibrate=True
                )
            # Save sync metadata
            self.db.set_meta("last_live_sync", self._refresh_result.get("last_sync"))
            self.db.set_meta("last_live_sources", self._refresh_result.get("sources", []))
            self._refresh_error = self._refresh_result.get("error")
        except Exception as exc:
            self._refresh_error = f"{type(exc).__name__}: {exc}"
            LOG.exception("Falló la actualización de datos públicos")
        finally:
            with self._refresh_lock:
                self._refreshing = False

    def state(self, query: Dict[str, List[str]]) -> Dict[str, Any]:
        today = local_today()
        start = _valid_date(_first(query, "date"), today)
        days = max(1, min(14, _to_int(_first(query, "days"), 1)))
        self.request_refresh()
        games = self.db.get_games(start.isoformat(), days=days)
        # Overlay en vivo (solo lectura): actualiza marcador/estado sin tocar la
        # BD para ver resultados en directo y liquidar picks de juegos que
        # terminaron después del snapshot horneado.
        overlay = self._live_overlay(
            [(start + timedelta(days=i)).isoformat() for i in range(days)]
        )
        if overlay:
            merged: List[Dict[str, Any]] = []
            for game in games:
                live = overlay.get(str(game.get("game_id")))
                if live:
                    game = {
                        **game,
                        "status": live.get("status") or game.get("status"),
                        "status_detail": live.get("status_detail") or game.get("status_detail"),
                        "home_score": live.get("home_score") if live.get("home_score") is not None else game.get("home_score"),
                        "away_score": live.get("away_score") if live.get("away_score") is not None else game.get("away_score"),
                        "period": live.get("period") if live.get("period") is not None else game.get("period"),
                        "clock": live.get("clock") or game.get("clock"),
                        "live_summary": live.get("live_summary") or game.get("live_summary"),
                    }
                merged.append(game)
            games = merged
        games = _dedupe_games(games)
        selected_id = _first(query, "game_id")
        selected = next((game for game in games if game["game_id"] == selected_id), None)
        if selected is None and games:
            selected = games[0]
        analyses: Dict[str, Dict[str, Any]] = {}
        cards = []
        ro = _get_ro_adapter()
        for game in games:
            analysis = _cached_analyze(self.db, game, ro_adapter=ro)
            analyses[str(game["game_id"])] = analysis
            prediction = self.db.get_prediction(str(game["game_id"]))
            cards.append(_game_card(game, analysis, prediction))
        detail = None
        if selected:
            analysis = analyses[str(selected["game_id"])]
            detail = _game_detail(
                selected, analysis, self.db.get_prediction(str(selected["game_id"]))
            )
        report: Dict[str, Any]
        try:
            report = performance_report(self.db)
        except Exception as exc:
            LOG.exception("No se pudo generar el reporte de rendimiento")
            report = {"error": f"{type(exc).__name__}: {exc}"}
        # Resumen del día (programados/en vivo/final, cierres, +EV, alta confianza)
        day_summary = {
            "scheduled": sum(1 for c in cards if str(c.get("status") or "").lower() in ("scheduled", "pre", "pregame", "")),
            "live": sum(1 for c in cards if "progress" in str(c.get("status") or "").lower() or str(c.get("status") or "").lower() == "live"),
            "final": sum(1 for c in cards if "final" in str(c.get("status") or "").lower()),
            "closing": sum(1 for c in cards if c.get("has_closing")),
            "ev": sum(1 for c in cards if c.get("best_ev") is not None and float(c.get("best_ev") or 0) > 5),
            "high_conf": sum(1 for c in cards if (c.get("home_win_prob") or 0) >= 0.65 or (c.get("home_win_prob") or 1) <= 0.35),
            "total": len(cards),
        }
        return {
            "app_name": APP_NAME,
            "date": start.isoformat(),
            "days": days,
            "games": cards,
            "selected": detail,
            "day_summary": day_summary,
            "read_only": READ_ONLY,
            "data": {
                "refreshing": self._refreshing,
                "last_sync": self.db.get_meta("last_live_sync"),
                "sources": self.db.get_meta("last_live_sources", []),
                "error": self._refresh_error or self.db.get_meta("last_live_error"),
            },
            "performance": _json_safe(report),
            "daily_learning": _json_safe(
                self.get_daily_learning(start.isoformat(), overlay=overlay)
            ),
            "learning_insights": _json_safe(self.get_learning_insights(12)),
            "parlays": _json_safe(self.db.get_parlays(20)),
            "weights": _json_safe(self.db.get_active_weights()),
            "training_samples": self.db.count_training_samples(),
            "daily_top3": _json_safe(self.db.get_daily_top3(start.isoformat())),
            "daily_parlay": _json_safe(self.db.get_daily_parlay(start.isoformat())),
        }

    def save_lines(self, body: Dict[str, Any]) -> Dict[str, Any]:
        game_id = str(body.get("game_id") or "")
        game = self.db.get_game(game_id)
        if not game:
            raise ValueError("Partido inexistente o ya no disponible.")
        updates = body.get("lines")
        if not isinstance(updates, list):
            raise ValueError("Se esperaba una lista de líneas.")
        allowed_markets = {"ml", "spread", "total", "tt_home", "tt_away"}
        allowed_selections = {"home", "away", "over", "under"}
        saved = 0
        for item in updates:
            if not isinstance(item, dict):
                raise ValueError("Formato de línea inválido.")
            market = str(item.get("market") or "")
            selection = str(item.get("selection") or "")
            if market not in allowed_markets or selection not in allowed_selections:
                raise ValueError("Mercado o selección no permitidos.")
            if (market == "ml" and selection not in {"home", "away"}) or (
                market in {"total", "tt_home", "tt_away"} and selection not in {"over", "under"}
            ):
                raise ValueError("Selección incompatible con el mercado.")
            line = _optional_float(item.get("line"))
            odds_decimal, odds_label = parse_odds(item.get("odds"))
            if line is None and odds_decimal is None:
                continue
            if self.db.save_market_line(
                game_id, market, selection, line, odds_decimal,
                odds_label, source="manual", respect_manual=False,
                bookmaker=str(item.get("bookmaker") or "Manual"),
            ):
                saved += 1
        return {"saved": saved}

    def save_injury(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Guarda un ajuste manual del impacto de una baja y lo deja como último dato."""
        game_id = str(body.get("game_id") or "")
        game = self.db.get_game(game_id)
        if not game:
            raise ValueError("Partido inexistente o ya no disponible.")
        team = normalize_abbr(body.get("team_abbr"))
        allowed_teams = {
            normalize_abbr(game["home_abbr"]),
            normalize_abbr(game["away_abbr"]),
        }
        if team not in allowed_teams:
            raise ValueError("El equipo no pertenece a este partido.")
        name = str(body.get("player_name") or "").strip()
        if not name:
            raise ValueError("Indica el nombre del jugador.")
        player_context: Dict[str, Any] = {}
        for item in self.db.get_latest_injuries(game_id):
            same_team = normalize_abbr(item.get("team_abbr")) == team
            same_name = str(item.get("player_name") or "").strip().lower() == name.lower()
            if same_team and same_name:
                name = str(item.get("player_name") or name).strip()
                player_context = item.get("player_context") or {}
                break
        impact = _optional_float(body.get("impact_pts"))
        if impact is None:
            raise ValueError("Indica el impacto estimado en puntos.")
        if impact < 0 or impact > 40:
            raise ValueError("El impacto debe estar entre 0 y 40 puntos.")
        status = str(body.get("status") or "out").strip().lower()
        if status not in {
            "out", "doubtful", "questionable", "day-to-day", "probable", "available"
        }:
            raise ValueError("Estado de disponibilidad no permitido.")
        reason = str(body.get("reason") or "").strip() or "Ajuste manual de impacto"
        record = {
            "game_id": game_id,
            "team_abbr": team,
            "player_name": name,
            "status": status,
            "impact_pts": impact,
            "off_impact_pts": round(impact * 0.72, 2),
            "def_impact_pts": round(impact * 0.28, 2),
            "reason": reason,
            "source": "manual",
            "manual": True,
            "is_key_player": bool(impact > 0),
            "player_context": player_context,
        }
        saved = self.db.save_injury_snapshot(
            [record], game_id=game_id, source="manual"
        )
        return {
            "saved": len(saved),
            "team_abbr": team,
            "player_name": name,
            "impact_pts": impact,
        }

    def calculate_parlay(self, body: Dict[str, Any]) -> Dict[str, Any]:
        legs = body.get("legs") or []
        if not isinstance(legs, list):
            raise ValueError("Las selecciones del parley deben ser una lista.")
        for leg in legs:
            if not isinstance(leg, dict) or leg.get("market") not in {
                "ml", "spread", "total", "tt_home", "tt_away"
            }:
                raise ValueError("El parley solo admite mercados de equipo.")
        stake = max(0.0, _to_float(body.get("stake"), 10.0))
        result = parlay_metrics(legs, stake=stake)
        if body.get("save") and result.get("ok"):
            self.db.save_parlay(
                result["legs"], float(result["combined_odds"]), float(result["prob"]),
                float(result["ev"]), stake, notes="Guardado desde MAVERICKS",
            )
        return _json_safe(result)

    def explain_pick(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Explica con IA local (Ollama) por qué el pick calculado tiene valor."""
        game_id = str(body.get("game_id") or "")
        game = self.db.get_game(game_id)
        if not game:
            raise ValueError("Partido inexistente o ya no disponible.")
        pick_key = body.get("pick_key")
        pick_key = str(pick_key) if pick_key not in (None, "") else None
        force_refresh = bool(body.get("force_refresh"))
        analysis = analyze_game(self.db, game)
        return _json_safe(explain_pick_value(game, analysis, pick_key, db=self.db, force_refresh=force_refresh))

    def capture_closing(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Registra/actualiza el cierre de partidos programados (no toca live/final)."""
        return _json_safe(self.db.capture_closing_for_scheduled())

    def live_details(self, game_id: str) -> Dict[str, Any]:
        """Detalles en vivo (ESPN): cuarto/reloj, líderes, última jugada, box.
        Solo contexto; no modifica cuotas ni picks (respeta congelamiento)."""
        if not game_id:
            return {}
        try:
            return _json_safe(LiveConnector().summary(str(game_id)))
        except Exception as exc:
            return {"error": f"{type(exc).__name__}: {exc}"}

    def _with_live_finals(
        self,
        game_date: str,
        settled: List[Dict[str, Any]],
        overlay: Optional[Dict[str, Dict[str, Any]]],
    ) -> List[Dict[str, Any]]:
        """Añade a `settled` los partidos FINALIZADOS (vía overlay en vivo o BD)
        que aún no estaban liquidados, con su marcador real, para que Aprendizaje
        muestre los picks de ayer sin esperar a rehornear el snapshot."""
        seen = {str(p.get("game_id")) for p in settled}
        for game in self.db.get_games(game_date, days=1):
            gid = str(game.get("game_id"))
            if gid in seen:
                continue
            live = (overlay or {}).get(gid)
            status = (live or {}).get("status") or game.get("status")
            if str(status or "").lower() != "final":
                continue
            home_score = live.get("home_score") if live and live.get("home_score") is not None else game.get("home_score")
            away_score = live.get("away_score") if live and live.get("away_score") is not None else game.get("away_score")
            if home_score is None or away_score is None:
                continue
            pred = self.db.get_prediction(gid)
            if not pred:
                continue
            merged = dict(pred)
            merged["actual_home_score"] = home_score
            merged["actual_away_score"] = away_score
            merged["home_abbr"] = (live or {}).get("home_abbr") or game.get("home_abbr") or merged.get("home_abbr")
            merged["away_abbr"] = (live or {}).get("away_abbr") or game.get("away_abbr") or merged.get("away_abbr")
            settled.append(merged)
            seen.add(gid)
        return settled

    def get_daily_learning(
        self,
        game_date: Optional[str] = None,
        overlay: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Get learning summary for a specific date (defaults to yesterday)."""
        if game_date is None:
            game_date = (local_today() - timedelta(days=1)).isoformat()
        if overlay is None:
            overlay = self._live_overlay([game_date])

        settled = list(self.db.get_settled_predictions_for_date(game_date) or [])
        settled = self._with_live_finals(game_date, settled, overlay)
        if not settled:
            # Sin liquidados en la fecha pedida (p. ej. hoy aún sin finalizar):
            # usar el último día con partidos liquidados como respaldo.
            row = self.db.query_one(
                "SELECT MAX(g.game_date) d FROM predictions p "
                "JOIN games g ON g.game_id=p.game_id WHERE p.settled=1"
            )
            last_date = row.get("d") if row else None
            if last_date and last_date != game_date:
                game_date = last_date
                overlay = self._live_overlay([game_date])
                settled = list(self.db.get_settled_predictions_for_date(game_date) or [])
                settled = self._with_live_finals(game_date, settled, overlay)
        if not settled:
            return {
                "date": game_date,
                "has_data": False,
                "message": f"No hay partidos liquidados para {game_date}.",
            }
        
        # Calculate summary stats
        total = len(settled)
        ml_hits = sum(1 for p in settled if p.get("res_ml") == 1)
        ml_misses = sum(1 for p in settled if p.get("res_ml") == 0)
        spread_hits = sum(1 for p in settled if p.get("res_spread") == 1)
        spread_misses = sum(1 for p in settled if p.get("res_spread") == 0)
        total_hits = sum(1 for p in settled if p.get("res_total") == 1)
        total_misses = sum(1 for p in settled if p.get("res_total") == 0)
        tt_hits = sum(1 for p in settled if p.get("res_home_tt") == 1 or p.get("res_away_tt") == 1)
        tt_misses = sum(1 for p in settled if p.get("res_home_tt") == 0 or p.get("res_away_tt") == 0)
        
        # Calculate Brier score average
        brier_scores = [p.get("brier_ml") for p in settled if p.get("brier_ml") is not None]
        avg_brier = round(sum(brier_scores) / len(brier_scores), 4) if brier_scores else None
        
        # Calculate average margin/total errors
        margin_errors = [p.get("err_margin") for p in settled if p.get("err_margin") is not None]
        total_errors = [p.get("err_total") for p in settled if p.get("err_total") is not None]
        avg_margin_err = round(sum(abs(e) for e in margin_errors) / len(margin_errors), 2) if margin_errors else None
        avg_total_err = round(sum(abs(e) for e in total_errors) / len(total_errors), 2) if total_errors else None
        
        # Get model version used
        model_version = settled[0].get("model_version") if settled else None
        
        # Game details
        games_detail = []
        picks_hits = 0
        picks_evaluated = 0
        for p in settled:
            home_abbr = p.get("home_abbr", "").upper() if p.get("home_abbr") else "LOCAL"
            away_abbr = p.get("away_abbr", "").upper() if p.get("away_abbr") else "VISITANTE"
            has_spread = p.get("spread_line") is not None
            has_total = p.get("total_line") is not None
            p_eff = effective_prediction_lines(self.db, p)
            has_spread = p_eff.get("spread_line") is not None
            has_total = p_eff.get("total_line") is not None
            two_picks = two_picks_from_prediction(p_eff, home_abbr, away_abbr)
            evaluated_picks = [x for x in two_picks if x.get("result") in ("hit", "miss", "push")]
            game_hits = sum(1 for x in evaluated_picks if x.get("result") == "hit")
            picks_hits += game_hits
            picks_evaluated += len(evaluated_picks)
            games_detail.append({
                "game_id": p.get("game_id"),
                "matchup": f"{away_abbr} @ {home_abbr}",
                "score": f"{p.get('actual_away_score')}–{p.get('actual_home_score')}",
                "margin": p.get("actual_margin"),
                "total": p.get("actual_total"),
                "predicted_margin": p.get("exp_margin"),
                "predicted_total": p.get("exp_total"),
                "margin_error": p.get("err_margin"),
                "total_error": p.get("err_total"),
                "ml_result": "hit" if p.get("res_ml") == 1 else ("miss" if p.get("res_ml") == 0 else "push"),
                "spread_result": ("hit" if p.get("res_spread") == 1 else 
                                  ("miss" if p.get("res_spread") == 0 else 
                                   ("push" if has_spread else "not_evaluated"))),
                "total_result": ("hit" if p.get("res_total") == 1 else 
                                 ("miss" if p.get("res_total") == 0 else 
                                  ("push" if has_total else "not_evaluated"))),
                "brier_ml": p.get("brier_ml"),
                "picks": two_picks,
                "hits": game_hits,
                "evaluated": len(evaluated_picks),
            })
        
        return {
            "date": game_date,
            "has_data": True,
            "model_version": model_version,
            "summary": {
                "total_games": total,
                "ml": {"hits": ml_hits, "misses": ml_misses, "accuracy": round(ml_hits / (ml_hits + ml_misses), 3) if (ml_hits + ml_misses) > 0 else 0},
                "spread": {"hits": spread_hits, "misses": spread_misses, "accuracy": round(spread_hits / (spread_hits + spread_misses), 3) if (spread_hits + spread_misses) > 0 else 0},
                "total": {"hits": total_hits, "misses": total_misses, "accuracy": round(total_hits / (total_hits + total_misses), 3) if (total_hits + total_misses) > 0 else 0},
                "team_totals": {"hits": tt_hits, "misses": tt_misses, "accuracy": round(tt_hits / (tt_hits + tt_misses), 3) if (tt_hits + tt_misses) > 0 else 0},
                "picks": {
                    "hits": picks_hits,
                    "evaluated": picks_evaluated,
                    "accuracy": round(picks_hits / picks_evaluated, 3) if picks_evaluated > 0 else 0,
                },
                "avg_brier": avg_brier,
                "avg_margin_error": avg_margin_err,
                "avg_total_error": avg_total_err,
            },
            "games": games_detail,
        }

    def get_parlays_history(self, game_date: Optional[str] = None) -> Dict[str, Any]:
        """Get parlays for a specific date with leg evaluation."""
        if game_date is None:
            game_date = (local_today() - timedelta(days=1)).isoformat()
        
        parlays = self.db.get_parlays_by_date(game_date)
        
        evaluated_parlays = []
        for parlay in parlays:
            evaluation = self.db.evaluate_parlay_legs(parlay.get("id"))
            if "error" not in evaluation:
                evaluated_parlays.append(evaluation)
        
        return {
            "date": game_date,
            "has_data": len(evaluated_parlays) > 0,
            "parlays": evaluated_parlays,
        }

    def get_learning_insights(self, limit: int = 12) -> Dict[str, Any]:
        """Get model learning insights from recent failures."""
        from training_engine import learning_insights
        try:
            insights = learning_insights(self.db, limit=limit)
            return _json_safe(insights)
        except Exception as exc:
            LOG.exception("No se pudo generar insights de aprendizaje")
            return {"error": f"{type(exc).__name__}: {exc}", "lessons": [], "patterns": []}

    def get_pick_performance(self, days: int = 30, market: Optional[str] = None) -> Dict[str, Any]:
        """Get pick performance history across all markets from 2026-11-25 onwards."""
        # Fixed start date: 2026-11-25 (yesterday)
        cutoff = "2026-11-25"
        
        # Get settled predictions from the last N days (join with games for date)
        rows = self.db.query("""
            SELECT p.*, g.game_date 
            FROM predictions p 
            JOIN games g ON g.game_id = p.game_id
            WHERE p.settled = 1 AND g.game_date >= ?
            ORDER BY g.game_date DESC, p.game_id
        """, (cutoff,))
        
        if not rows:
            return {
                "days": days,
                "has_data": False,
                "message": f"No hay picks liquidados en los últimos {days} días."
            }
        
        # Filter by market if specified
        if market:
            # We need to check the outcomes for the specific market
            pass
        
        # Process each prediction
        performance = {
            "ml": {"hits": 0, "misses": 0, "pushes": 0, "total": 0, "ev_sum": 0.0, "ev_count": 0},
            "spread": {"hits": 0, "misses": 0, "pushes": 0, "total": 0, "ev_sum": 0.0, "ev_count": 0},
            "total": {"hits": 0, "misses": 0, "pushes": 0, "total": 0, "ev_sum": 0.0, "ev_count": 0},
            "tt_home": {"hits": 0, "misses": 0, "pushes": 0, "total": 0, "ev_sum": 0.0, "ev_count": 0},
            "tt_away": {"hits": 0, "misses": 0, "pushes": 0, "total": 0, "ev_sum": 0.0, "ev_count": 0},
        }
        
        games_detail = []
        
        for p in rows:
            gid = p.get("game_id")
            game = self.db.get_game(gid) or {}
            home_abbr = game.get("home_abbr", "").upper() if game.get("home_abbr") else "LOCAL"
            away_abbr = game.get("away_abbr", "").upper() if game.get("away_abbr") else "VISITANTE"
            
            # Get EV data
            ev_data = {}
            if p.get("ev_json"):
                try:
                    import json
                    ev_data = json.loads(p["ev_json"])
                except:
                    pass
            
            # Process each market
            markets_to_check = [
                ("ml", "res_ml", "prob_home_ml", "prob_away_ml", "ml:home", "ml:away"),
                ("spread", "res_spread", "prob_home_spread", "prob_away_spread", "spread:home", "spread:away"),
                ("total", "res_total", "prob_over", "prob_under", "total:over", "total:under"),
                ("tt_home", "res_home_tt", "prob_home_tt_over", "prob_home_tt_under", "tt_home:over", "tt_home:under"),
                ("tt_away", "res_away_tt", "prob_away_tt_over", "prob_away_tt_under", "tt_away:over", "tt_away:under"),
            ]
            
            game_markets = []
            
            for mkt_key, res_key, prob_home_key, prob_away_key, ev_key_home, ev_key_away in markets_to_check:
                result = p.get(res_key)
                if result is None:
                    continue
                
                prob_home = p.get(prob_home_key) or 0
                prob_away = p.get(prob_away_key) or 0
                
                # Determine which side was picked
                picked_home = prob_home >= prob_away
                picked_prob = prob_home if picked_home else prob_away
                
                # Get EV for the picked side
                ev_key = ev_key_home if picked_home else ev_key_away
                ev = ev_data.get(ev_key)
                if ev is None:
                    ev = 0.0
                else:
                    try:
                        ev = float(ev)
                    except (TypeError, ValueError):
                        ev = 0.0
                
                perf = performance[mkt_key]
                perf["total"] += 1
                perf["ev_sum"] += ev
                perf["ev_count"] += 1
                
                if result == 1:
                    perf["hits"] += 1
                    outcome = "hit"
                elif result == 0:
                    perf["misses"] += 1
                    outcome = "miss"
                else:
                    perf["pushes"] += 1
                    outcome = "push"
                
                game_markets.append({
                    "market": mkt_key,
                    "selection": home_abbr if (mkt_key != "total" and picked_home) else (away_abbr if mkt_key != "total" else ("OVER" if picked_home else "UNDER")),
                    "probability": round(picked_prob, 4),
                    "result": outcome,
                    "ev": round(ev, 4) if ev is not None else 0.0,
                    "line": p.get(f"{mkt_key}_line") if mkt_key != "ml" else None,
                })
            
            if game_markets:
                games_detail.append({
                    "game_id": gid,
                    "date": p.get("game_date"),
                    "matchup": f"{away_abbr} @ {home_abbr}",
                    "score": f"{game.get('away_score', 0)}–{game.get('home_score', 0)}" if game.get("home_score") is not None else None,
                    "markets": game_markets,
                })
        
        # Calculate summary
        summary = {}
        for mkt, data in performance.items():
            total = data["total"]
            if total > 0:
                decided = data["hits"] + data["misses"]
                summary[mkt] = {
                    "total": total,
                    "hits": data["hits"],
                    "misses": data["misses"],
                    "pushes": data["pushes"],
                    "hit_rate": round(data["hits"] / decided, 4) if decided > 0 else 0,
                    "avg_ev": round(data["ev_sum"] / data["ev_count"], 4) if data["ev_count"] > 0 else 0,
                }
            else:
                summary[mkt] = {"total": 0, "hits": 0, "misses": 0, "pushes": 0, "hit_rate": 0, "avg_ev": 0}
        
        # Overall
        all_hits = sum(d["hits"] for d in performance.values())
        all_misses = sum(d["misses"] for d in performance.values())
        all_pushes = sum(d["pushes"] for d in performance.values())
        all_total = sum(d["total"] for d in performance.values())
        all_decided = all_hits + all_misses
        
        return {
            "start_date": "2026-11-25",
            "has_data": True,
            "summary": summary,
            "overall": {
                "total": all_total,
                "hits": all_hits,
                "misses": all_misses,
                "pushes": all_pushes,
                "hit_rate": round(all_hits / all_decided, 4) if all_decided > 0 else 0,
            },
            "games": games_detail,
        }


def explain_parlay(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _json_safe(explain_parlay(body or {}))


def _clamp_pct(value: Any) -> Optional[float]:
    probability = calibrate_probability(value)
    return round(probability, 4) if probability is not None else None


def _two_pick_total_label(analysis: Dict[str, Any]) -> Optional[str]:
    for p in (analysis.get("two_picks") or []):
        if p.get("market") == "total":
            prob = p.get("prob")
            return f"{p.get('label')} · {round(float(prob) * 100, 1)}%" if prob is not None else p.get("label")
    return None


def _two_pick_side(analysis: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    for p in (analysis.get("two_picks") or []):
        if p.get("market") in ("ml", "spread"):
            return p
    return None


def _sanitize_probs(probs: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(probs, dict):
        return {}
    probability_keys = {
        "ml_home", "ml_away", "spread_home", "spread_away",
        "over", "under", "home_tt_over", "home_tt_under",
        "away_tt_over", "away_tt_under",
    }
    return {
        key: _clamp_pct(value) if key in probability_keys else value
        for key, value in probs.items()
    }


def _dedupe_games(games: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep ESPN numeric event IDs; discard synthetic legacy team/date aliases."""
    winners: Dict[tuple, Dict[str, Any]] = {}
    for game in games:
        key = (
            str(game.get("game_date") or ""),
            tuple(sorted((str(game.get("home_abbr") or ""), str(game.get("away_abbr") or "")))),
        )
        if not all(key):
            continue
        candidate = winners.get(key)
        game_id = str(game.get("game_id") or "")
        if candidate is None:
            winners[key] = game
            continue
        candidate_id = str(candidate.get("game_id") or "")
        candidate_numeric = candidate_id.isdigit()
        candidate_numeric = candidate_numeric
        if game_id.isdigit() and not candidate_numeric:
            winners[key] = game
    ordered = list(winners.values())
    ordered.sort(key=lambda g: (
        str(g.get("game_date") or ""),
        str(g.get("start_time") or "99:99"),
        str(g.get("game_id") or ""),
    ))
    return ordered


def _two_picks_with_results(
    game: Dict[str, Any],
    analysis: Dict[str, Any],
    prediction: Optional[Dict[str, Any]],
    total_line: Optional[float] = None,
    spread_line: Optional[float] = None,
    settle: Optional[bool] = None,
) -> List[Dict[str, Any]]:
    """Anota `result` (hit/miss/push) en los 2 picks del partido para liquidar
    X/2 en finalizados. Fuente única para tarjeta, Rendimiento y Aprendizaje.
    `settle` fuerza la liquidación (p. ej. overlay en vivo) aunque no haya fila
    de predicción guardada."""
    home_score = game.get("home_score")
    away_score = game.get("away_score")
    if settle is None:
        settle = bool(prediction and int(prediction.get("settled") or 0))
    do_settle = bool(settle and home_score is not None and away_score is not None)
    picks: List[Dict[str, Any]] = []
    for raw in (analysis.get("two_picks") or []):
        pick = dict(raw)
        market = pick.get("market")
        selection = pick.get("selection")
        line = pick.get("line")
        if line is None:
            if market == "total":
                line = total_line
            elif market == "spread":
                line = spread_line
        result = None
        if do_settle:
            result = _pick_result_from_scores(market, selection, line, home_score, away_score)
            if result is None and prediction is not None:
                res_key = {"total": "res_total", "spread": "res_spread", "ml": "res_ml"}.get(market)
                if res_key and prediction.get(res_key) is not None:
                    value = int(prediction.get(res_key))
                    result = "hit" if value == 1 else "push" if value == -1 else "miss"
        pick["result"] = result
        pick["line"] = line
        picks.append(pick)
    return picks


def _pick_reason(
    pick: Dict[str, Any],
    game: Dict[str, Any],
    analysis: Dict[str, Any],
    prediction: Optional[Dict[str, Any]],
    exp_total: Optional[float],
    exp_margin: Optional[float],
) -> str:
    """Razón determinista (1-2 frases) y 100% fiel a los datos reales para un
    pick. Omite limpiamente cualquier factor ausente (sin None ni rellenos)."""
    market = pick.get("market")
    selection = pick.get("selection")
    line = pick.get("line")
    prob = pick.get("prob")
    home = game.get("home_abbr") or "LOCAL"
    away = game.get("away_abbr") or "VISITANTE"
    team = home if selection == "home" else away if selection == "away" else None
    parts: List[str] = []

    if market == "total" and line is not None:
        if exp_total is not None:
            rel = "por encima" if float(exp_total) > float(line) else "por debajo"
            parts.append(f"Proyecta {float(exp_total):.1f} pts, {rel} de la línea {float(line):.1f}")
        if prob is not None:
            side = "OVER" if selection == "over" else "UNDER"
            parts.append(f"{side} al {float(prob) * 100:.0f}%")
    elif market == "spread" and line is not None:
        if exp_margin is not None:
            parts.append(
                f"Proyecta un margen {float(exp_margin):+.1f} y {team or home} va {float(line):+.1f}"
            )
        if prob is not None:
            parts.append(f"Al {float(prob) * 100:.0f}%")
    elif market == "ml":
        if prob is not None:
            parts.append(f"Da {float(prob) * 100:.0f}% a {team or (home if selection == 'home' else away)}")

    feats = (analysis or {}).get("features") or {}
    injuries = (analysis or {}).get("injuries") or []
    factors: List[str] = []
    for abbr, key in ((home, "home"), (away, "away")):
        impact = float((feats.get(key) or {}).get("inj_total") or 0)
        if impact < 6:
            impact = sum(
                float(i.get("impact_pts") or 0)
                for i in injuries
                if i.get("team_abbr") == abbr
            )
        if impact >= 6:
            factors.append(f"{abbr} con {impact:.0f} pts por bajas")
        if int((feats.get(key) or {}).get("b2b") or 0):
            factors.append(f"{abbr} en back-to-back")
        season = (feats.get(key) or {}).get("season_ortg")
        recent = (feats.get(key) or {}).get("recent_ortg")
        if season is not None and recent is not None and abs(float(recent) - float(season)) >= 4:
            factors.append(
                f"{abbr} {'mejor' if float(recent) > float(season) else 'peor'} ofensiva reciente"
            )
    if factors:
        parts.append("; ".join(factors[:2]))

    text = ". ".join(p for p in parts if p)
    return (text + ".") if text else ""


def _game_card(
    game: Dict[str, Any],
    analysis: Dict[str, Any],
    prediction: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    projection = analysis["projection"]
    probabilities = analysis["probabilities"]
    markets = analysis.get("markets") or []
    market_lines = analysis.get("market_lines") or {}
    # Ranking por valor y coherencia: EV/edge contra el mercado, un lado por
    # mercado. Evita que el pick principal sea siempre el hándicap positivo o
    # siempre el favorito por pura probabilidad bruta.
    ranked = _primary_market_picks(markets, projection, limit=10)
    value_pool = [
        row for row in ranked
        if row.get("odds") and row.get("ev_pct") is not None
    ]
    best_ev = max(
        value_pool,
        key=lambda row: float(row.get("ev_pct") or -1e9),
        default=None,
    )
    picks_list = analysis.get("picks") or []
    top_pick_row = ranked[0] if ranked else None
    primary_pick = None
    if top_pick_row:
        primary_pick = next(
            (
                pick for pick in picks_list
                if pick.get("key") and pick.get("key") == top_pick_row.get("key")
            ),
            None,
        )
        if primary_pick is None and top_pick_row.get("market") in {"tt_home", "tt_away"}:
            primary_pick = next(
                (pick for pick in picks_list if pick.get("market") == "team_totals"),
                None,
            )
        if primary_pick is None:
            primary_pick = _market_pick_view(game, top_pick_row)
    pick_locked = not _is_pre_game(game)
    # Extract actual market lines for display
    def get_line(market: str, selection: str) -> Optional[float]:
        item = market_lines.get(f"{market}:{selection}")
        return item.get("line") if item else None
    def get_odds(market: str, selection: str) -> Optional[float]:
        item = market_lines.get(f"{market}:{selection}")
        return item.get("odds") if item else None
    spread_line = get_line("spread", "home")
    if spread_line is None:
        away_spread = get_line("spread", "away")
        if away_spread is not None:
            spread_line = -away_spread
    total_line = get_line("total", "over")
    if total_line is None:
        total_line = get_line("total", "under")
    home_tt_line = get_line("tt_home", "over")
    if home_tt_line is None:
        home_tt_line = get_line("tt_home", "under")
    away_tt_line = get_line("tt_away", "over")
    if away_tt_line is None:
        away_tt_line = get_line("tt_away", "under")
    ml_home_odds = get_odds("ml", "home")
    ml_away_odds = get_odds("ml", "away")
    spread_odds = get_odds("spread", "home") or get_odds("spread", "away")
    total_odds = get_odds("total", "over") or get_odds("total", "under")
    home_tt_odds = get_odds("tt_home", "over") or get_odds("tt_home", "under")
    away_tt_odds = get_odds("tt_away", "over") or get_odds("tt_away", "under")

    # Discrepancia entre campos: si `market_lines` no trae una línea pero la
    # predicción guardada sí (o viceversa), se toma la que exista para no
    # mostrar "Sin línea" cuando el dato real está disponible.
    if prediction:
        if spread_line is None and prediction.get("spread_line") is not None:
            spread_line = float(prediction.get("spread_line"))
        if total_line is None and prediction.get("total_line") is not None:
            total_line = float(prediction.get("total_line"))
        if home_tt_line is None and prediction.get("home_tt_line") is not None:
            home_tt_line = float(prediction.get("home_tt_line"))
        if away_tt_line is None and prediction.get("away_tt_line") is not None:
            away_tt_line = float(prediction.get("away_tt_line"))
        pred_odds = prediction.get("odds") or {}
        if ml_home_odds is None:
            ml_home_odds = (pred_odds.get("ml:home") or {}).get("odds")
        if ml_away_odds is None:
            ml_away_odds = (pred_odds.get("ml:away") or {}).get("odds")
        if spread_odds is None:
            spread_odds = (pred_odds.get("spread:home") or {}).get("odds") or (pred_odds.get("spread:away") or {}).get("odds")
        if total_odds is None:
            total_odds = (pred_odds.get("total:over") or {}).get("odds") or (pred_odds.get("total:under") or {}).get("odds")

    # EXACTAMENTE 2 picks (Total + mejor Lado) con liquidación X/2 en finalizados.
    is_final = str(game.get("status") or "").lower() == "final"
    has_score = game.get("home_score") is not None and game.get("away_score") is not None
    two_picks = _two_picks_with_results(
        game, analysis, prediction, total_line, spread_line, settle=is_final
    )
    two_side = next((p for p in two_picks if p.get("market") in ("ml", "spread")), None)
    total_pick = next((p for p in two_picks if p.get("market") == "total"), None)
    settled_final = bool(is_final and has_score)
    evaluated_picks = [p for p in two_picks if p.get("result") in ("hit", "miss", "push")]
    settlement = {
        "settled": settled_final,
        "pending": not settled_final,
        "score": (
            f"{game.get('away_score')}–{game.get('home_score')}"
            if has_score
            else None
        ),
        "hits": sum(1 for p in evaluated_picks if p.get("result") == "hit"),
        "evaluated": len(evaluated_picks),
        "outcomes": two_picks,
    }

    # Calculate deltas (model projection - market line)
    exp_margin = float(projection.get("exp_margin") or 0)
    exp_total = float(projection.get("exp_total") or 0)
    home_pts = float(projection.get("home_pts") or 0)
    away_pts = float(projection.get("away_pts") or 0)

    # Razón determinista por pick (1-2 frases, solo datos reales).
    for _pick in two_picks:
        _pick["reason"] = _pick_reason(
            _pick, game, analysis, prediction, exp_total, exp_margin
        )
    
    spread_delta = (exp_margin + spread_line) if spread_line is not None else None
    total_delta = (exp_total - total_line) if total_line is not None else None
    home_tt_delta = (home_pts - home_tt_line) if home_tt_line is not None else None
    away_tt_delta = (away_pts - away_tt_line) if away_tt_line is not None else None
    
    # Team records from features
    features = analysis.get("features") or {}
    home_stats = features.get("home", {})
    away_stats = features.get("away", {})
    home_wins = int(home_stats.get("wins") or 0)
    home_losses = int(home_stats.get("losses") or 0)
    away_wins = int(away_stats.get("wins") or 0)
    away_losses = int(away_stats.get("losses") or 0)
    home_record = f"{home_wins}-{home_losses}" if (home_wins + home_losses) > 0 else "—"
    away_record = f"{away_wins}-{away_losses}" if (away_wins + away_losses) > 0 else "—"
    
    # Line movements and opening lines from market_analysis
    market_analysis = analysis.get("market_analysis") or {}
    movements = market_analysis.get("movements") or []
    
    # Build opening lines and movements for each market
    def get_opening_line(market_key: str) -> Optional[float]:
        for m in movements:
            if m.get("market") == market_key:
                return m.get("first_line")
        return None
    
    def get_movement_summary(market_key: str) -> Optional[Dict[str, Any]]:
        for m in movements:
            if m.get("market") == market_key:
                return {
                    "line_change": m.get("line_change"),
                    "time_span_hours": m.get("time_span_hours"),
                    "updates_count": m.get("updates_count"),
                    "direction": m.get("direction"),
                    "significant": m.get("significant", False),
                }
        return None
    
    # Market keys: spread:home, spread:away, total:over, total:under, ml:home, ml:away
    opening_spread = get_opening_line("spread:home")
    opening_total = get_opening_line("total:over")
    opening_ml_home = get_opening_line("ml:home")
    opening_ml_away = get_opening_line("ml:away")
    
    movement_spread = get_movement_summary("spread:home")
    movement_total = get_movement_summary("total:over")
    movement_ml = get_movement_summary("ml:home") or get_movement_summary("ml:away")
    
    # Consensus data
    consensus = analysis.get("consensus") or {}
    
    return {
        "game_id": game["game_id"],
        "date": game.get("game_date"),
        "time": game.get("start_time"),
        "home": game["home_abbr"],
        "away": game["away_abbr"],
        "home_name": team_name(game["home_abbr"]),
        "away_name": team_name(game["away_abbr"]),
        "home_record": home_record,
        "away_record": away_record,
        "home_wins": home_wins,
        "home_losses": home_losses,
        "away_wins": away_wins,
        "away_losses": away_losses,
        "status": game.get("status") or "Scheduled",
        "status_detail": game.get("status_detail"),
        "home_score": game.get("home_score"),
        "away_score": game.get("away_score"),
        "period": game.get("period"),
        "clock": game.get("clock"),
        "margin": round(exp_margin, 1),
        "total": round(exp_total, 1),
        "projected_home_pts": round(home_pts, 1),
        "projected_away_pts": round(away_pts, 1),
        "home_win_prob": _clamp_pct(
            next((r.get("prob") for r in markets if r.get("key") == "ml:home" and r.get("prob") is not None),
                 probabilities.get("ml_home"))
        ),
        "best_ev": round(float(best_ev.get("ev_pct")), 1) if best_ev else None,
        "best_ev_label": best_ev.get("label") if best_ev else None,
        "best_ev_key": best_ev.get("key") if best_ev else None,
        "pick_label": (two_side.get("label") if two_side else (primary_pick.get("conclusion") if primary_pick else None)),
        "pick_market": (two_side.get("market") if two_side else (primary_pick.get("market") if primary_pick else None)),
        "pick2_label": (
            f"{total_pick.get('label')} · {round(float(total_pick.get('prob')) * 100, 1)}%"
            if total_pick and total_pick.get("prob") is not None
            else (total_pick.get("label") if total_pick else None)
        ),
        "pick2_market": "total",
        "pick_probability": (
            round(float(primary_pick.get("probability")), 4)
            if primary_pick and primary_pick.get("probability") is not None else None
        ),
        "pick_confidence": primary_pick.get("confidence") if primary_pick else None,
        "pick_market_line": bool(primary_pick.get("market_line")) if primary_pick else False,
        "pick_locked": pick_locked,
        "pick_snapshot_at": prediction.get("created_at") if prediction else None,
        "pick_snapshot_late": bool(
            prediction and prediction.get("notes") == "late_snapshot"
        ),
        "lines_frozen": bool(
            analysis.get("frozen") or any(
                item.get("frozen") for item in market_lines.values()
            )
        ),
        "lines_available": bool(market_lines) or any(
            value is not None
            for value in (spread_line, total_line, home_tt_line, away_tt_line, ml_home_odds, ml_away_odds)
        ),
        "has_closing": bool(
            prediction and (
                prediction.get("closing_spread") is not None
                or prediction.get("closing_total") is not None
            )
        ),
        "closing_spread": (prediction or {}).get("closing_spread"),
        "closing_total": (prediction or {}).get("closing_total"),
        "spread_line": spread_line,
        "total_line": total_line,
        "home_tt_line": home_tt_line,
        "away_tt_line": away_tt_line,
        "ml_home_odds": ml_home_odds,
        "ml_away_odds": ml_away_odds,
        "spread_odds": spread_odds,
        "total_odds": total_odds,
        "home_tt_odds": home_tt_odds,
        "away_tt_odds": away_tt_odds,
        "spread_delta": round(spread_delta, 1) if spread_delta is not None else None,
        "total_delta": round(total_delta, 1) if total_delta is not None else None,
        "home_tt_delta": round(home_tt_delta, 1) if home_tt_delta is not None else None,
        "away_tt_delta": round(away_tt_delta, 1) if away_tt_delta is not None else None,
        "home_b2b": int((analysis.get("features") or {}).get("home", {}).get("b2b") or 0),
        "away_b2b": int((analysis.get("features") or {}).get("away", {}).get("b2b") or 0),
        "home_injuries": len([i for i in (analysis.get("injuries") or []) if i.get("team_abbr") == game["home_abbr"] and i.get("impact_pts", 0) > 0]),
        "away_injuries": len([i for i in (analysis.get("injuries") or []) if i.get("team_abbr") == game["away_abbr"] and i.get("impact_pts", 0) > 0]),
        "odds_ml_home": next((r.get("odds") for r in markets if r.get("key") == "ml:home"), None),
        "odds_ml_away": next((r.get("odds") for r in markets if r.get("key") == "ml:away"), None),
        "odds_spread_home": next((r.get("odds") for r in markets if r.get("key") == "spread:home"), None),
        "odds_over": next((r.get("odds") for r in markets if r.get("key") == "total:over"), None),
        "odds_under": next((r.get("odds") for r in markets if r.get("key") == "total:under"), None),
        "total_odds": next((r.get("odds") for r in markets if r.get("key") in ("total:over", "total:under") and r.get("selection") == next((m.get("selection") for m in markets if m.get("market") == "total" and m.get("selection") in ("over", "under")), None)), None),
        "source": game.get("source"),
        "lineups": game.get("lineups") or {},
        "settlement": settlement,
        # New fields for enhanced display
        "opening_spread": opening_spread,
        "opening_total": opening_total,
        "opening_ml_home": opening_ml_home,
        "opening_ml_away": opening_ml_away,
        "movement_spread": movement_spread,
        "movement_total": movement_total,
        "movement_ml": movement_ml,
        "consensus": consensus,
        "market_analysis": market_analysis,
        "markets": markets,
        "covers": analysis.get("covers") or {},
        "primary_picks": analysis.get("primary_picks") or [],
        "picks": analysis.get("picks") or [],
        "two_picks": two_picks,
        "projection": projection,
        "total_line": total_line,
        "total_odds": total_odds,
    }


def _game_detail(
    game: Dict[str, Any],
    analysis: Dict[str, Any],
    prediction: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    card = _game_card(game, analysis, prediction)
    settlement = card["settlement"]
    started = not _is_pre_game(game)
    # Unificar en EXACTAMENTE 2 picks (Total + mejor Lado) también en el detalle.
    picks = card.get("two_picks") or analysis["picks"]
    primary_picks = _primary_market_picks(
        picks,
        {
            "exp_margin": (
                prediction.get("exp_margin")
                if started and prediction
                else (analysis.get("projection") or {}).get("exp_margin")
            )
        },
    )
    return {
        **card,
        "venue": game.get("venue"),
        "summary": game.get("live_summary"),
        "last_score_update": game.get("updated_at"),
        "period_scores": game.get("period_scores") or {},
        "live_plays": game.get("live_plays") or [],
        "projection": analysis["projection"],
        "probabilities": _sanitize_probs(analysis["probabilities"]),
        "picks": picks,
        "primary_picks": primary_picks,
        "market_summary": analysis["market_summary"],
        "market_analysis": analysis.get("market_analysis", {}),
        "consensus": analysis.get("consensus", {}),
        "line_history": analysis.get("line_history", []),
        "markets": analysis["markets"],
        "market_lines": analysis["market_lines"],
        "reasons": analysis["reasons"],
        "features": analysis["features"],
        "injuries": analysis["injuries"],
        "lineups": game.get("lineups") or {},
        "stats_available": analysis["stats_available"],
        # CLV & Kelly metrics (for settled games)
        "clv_spread": prediction.get("clv_spread") if prediction else None,
        "clv_total": prediction.get("clv_total") if prediction else None,
        "clv_ml": prediction.get("clv_ml") if prediction else None,
        "clv_spread_pct": prediction.get("clv_spread_pct") if prediction else None,
        "clv_total_pct": prediction.get("clv_total_pct") if prediction else None,
        "clv_ml_pct": prediction.get("clv_ml_pct") if prediction else None,
        "clv_spread_fair_prob": prediction.get("clv_spread_fair_prob") if prediction else None,
        "clv_total_fair_prob": prediction.get("clv_total_fair_prob") if prediction else None,
        "clv_ml_fair_prob": prediction.get("clv_ml_fair_prob") if prediction else None,
        "clv_spread_beat": prediction.get("clv_spread_beat") if prediction else None,
        "clv_total_beat": prediction.get("clv_total_beat") if prediction else None,
        "clv_ml_beat": prediction.get("clv_ml_beat") if prediction else None,
        "kelly_spread_stake": prediction.get("kelly_spread_stake") if prediction else None,
        "kelly_spread_ev": prediction.get("kelly_spread_ev") if prediction else None,
        "kelly_total_stake": prediction.get("kelly_total_stake") if prediction else None,
        "kelly_total_ev": prediction.get("kelly_total_ev") if prediction else None,
        "kelly_ml_stake": prediction.get("kelly_ml_stake") if prediction else None,
        "kelly_ml_ev": prediction.get("kelly_ml_ev") if prediction else None,
    }


def _final_prediction_picks(
    game: Dict[str, Any],
    prediction: Dict[str, Any],
    settlement: Dict[str, Any],
) -> List[Dict[str, Any]]:
    home, away = game["home_abbr"], game["away_abbr"]
    outcomes = {
        row["market"]: row
        for row in settlement.get("outcomes", [])
    }

    def probability_confidence(probability: Optional[float]) -> str:
        if probability is None:
            return "Sin línea"
        if probability >= 0.68:
            return "Alta"
        if probability >= 0.58:
            return "Media"
        return "Baja"

    def outcome_detail(market: str, fallback: str) -> str:
        row = outcomes.get(market)
        if not settlement.get("settled"):
            return f"{fallback} · Resultado final pendiente de liquidación."
        if not row or row.get("result") == "not_evaluated":
            return f"{fallback} · No evaluable: no había línea real guardada."
        return fallback

    def ev_detail(key: str, probability: Optional[float]) -> Optional[Dict[str, str]]:
        odds = (prediction.get("odds") or {}).get(key) or {}
        decimal_odds = odds.get("odds")
        ev = (
            ev_per_unit(probability, decimal_odds)
            if probability is not None else None
        )
        if ev is None:
            return None
        return {
            "value_label": "EV positivo" if float(ev) > 0 else "EV negativo",
            "value_detail": (
                f"Cuota {odds.get('odds_input') or 'N/D'} · EV {float(ev) * 100:+.1f}%"
            ),
        }

    ml_selection = "home" if float(prediction.get("prob_home_ml") or 0) >= \
        float(prediction.get("prob_away_ml") or 0) else "away"
    ml_key = f"ml:{ml_selection}"
    ml_label = f"{home if ml_selection == 'home' else away} Moneyline"
    ml_probability = calibrate_probability(
        prediction.get("prob_home_ml" if ml_selection == "home" else "prob_away_ml")
    ) or 0.0
    ml_pick = {
        "title": "Ganador · Moneyline",
        "conclusion": f"{ml_label} · {ml_probability:.1%}",
        "detail": outcome_detail("ml", "Pronóstico guardado antes del partido."),
        "confidence": probability_confidence(ml_probability),
        "probability": ml_probability,
        "market": "ml",
        "selection": ml_selection,
        "market_line": True,
        "model_delta": None,
    }
    ml_pick.update(ev_detail(ml_key, ml_probability) or {})

    margin = float(prediction.get("exp_margin") or 0)
    spread_home_prob = calibrate_probability(prediction.get("prob_home_spread")) or 0.0
    spread_away_prob = calibrate_probability(prediction.get("prob_away_spread")) or 0.0
    spread_selection = "home" if spread_home_prob >= spread_away_prob else "away"
    spread_probability = max(spread_home_prob, spread_away_prob)
    spread_line = prediction.get("spread_line")
    if spread_line is None:
        spread_conclusion = (
            f"Proyección: {away if margin < 0 else home} -{abs(margin):.1f} pts"
        )
        spread_detail = "Sin línea real antes del partido; no se evaluó cobertura."
        spread_probability_value = None
        spread_key = None
        spread_delta = None
    else:
        selected_line = float(spread_line if spread_selection == "home" else -spread_line)
        spread_key = f"spread:{spread_selection}"
        spread_label = (
            f"{home if spread_selection == 'home' else away} Spread {selected_line:+.1f}"
        )
        spread_conclusion = f"{spread_label} · {spread_probability:.1%}"
        model_selected_margin = margin if spread_selection == "home" else -margin
        spread_detail = outcome_detail(
            "spread",
            f"Margen proyectado {model_selected_margin:+.1f} · "
            f"Δ contra la línea {model_selected_margin + selected_line:+.1f} pts",
        )
        spread_probability_value = spread_probability
        spread_delta = model_selected_margin + selected_line
    spread_pick = {
        "title": "Spread · hándicap",
        "conclusion": spread_conclusion,
        "detail": spread_detail,
        "confidence": probability_confidence(spread_probability_value),
        "probability": spread_probability_value,
        "market": "spread",
        "selection": spread_selection,
        "market_line": spread_line is not None,
        "model_delta": spread_delta,
    }
    if spread_key:
        spread_pick.update(ev_detail(spread_key, spread_probability_value) or {})

    over = calibrate_probability(prediction.get("prob_over")) or 0.0
    under = calibrate_probability(prediction.get("prob_under")) or 0.0
    total_selection = "over" if over >= under else "under"
    total_probability = max(over, under)
    total_line = prediction.get("total_line")
    if total_line is None:
        total_conclusion = f"{float(prediction.get('exp_total') or 0):.1f} pts proyectados"
        total_detail = "Total real no publicado antes del partido; no se asignó Over/Under."
        total_probability_value = None
        total_key = None
        total_delta = None
    else:
        total_key = f"total:{total_selection}"
        total_conclusion = (
            f"{total_selection.upper()} {float(total_line):.1f} · {total_probability:.1%}"
        )
        total_detail = outcome_detail(
            "total",
            f"Total proyectado {float(prediction.get('exp_total') or 0):.1f} · "
            f"Δ {float(prediction.get('exp_total') or 0) - float(total_line):+.1f} pts",
        )
        total_probability_value = total_probability
        total_delta = (
            float(prediction.get("exp_total") or 0) - float(total_line)
        )
        if total_selection == "under":
            total_delta = -total_delta
    total_pick = {
        "title": "Total del partido",
        "conclusion": total_conclusion,
        "detail": total_detail,
        "confidence": probability_confidence(total_probability_value),
        "probability": total_probability_value,
        "market": "total",
        "selection": total_selection,
        "market_line": total_line is not None,
        "model_delta": total_delta,
    }
    if total_key:
        total_pick.update(ev_detail(total_key, total_probability_value) or {})

    team_total_labels = []
    team_total_details = []
    team_total_ev = []
    team_probabilities = []
    for market, team, line_key, projected_key, over_key, under_key, result_key in (
        ("tt_home", home, "home_tt_line", "home_pts",
         "prob_home_tt_over", "prob_home_tt_under", "tt_home"),
        ("tt_away", away, "away_tt_line", "away_pts",
         "prob_away_tt_over", "prob_away_tt_under", "tt_away"),
    ):
        line = prediction.get(line_key)
        projected = float(prediction.get(projected_key) or 0)
        over_prob = calibrate_probability(prediction.get(over_key)) or 0.0
        under_prob = calibrate_probability(prediction.get(under_key)) or 0.0
        selection = "over" if over_prob >= under_prob else "under"
        probability = max(over_prob, under_prob)
        if line is None:
            team_total_labels.append(f"{team} {projected:.1f} pts proyectados")
            team_total_details.append(f"{team}: Team Total sin línea real; no evaluado")
            continue
        line_value = float(line)
        key = f"{market}:{selection}"
        team_total_labels.append(
            f"{team} {selection.upper()} {line_value:.1f} · {probability:.1%}"
        )
        team_total_details.append(outcome_detail(
            result_key,
            f"{team}: proyección {projected:.1f} · Δ {projected - line_value:+.1f} pts",
        ))
        team_total_ev.append((key, probability))
        team_probabilities.append(probability)
    team_pick = {
        "title": "Team Totals",
        "conclusion": " · ".join(team_total_labels),
        "detail": " | ".join(team_total_details),
        "confidence": probability_confidence(
            max(team_probabilities) if team_probabilities else None
        ),
        "probability": max(team_probabilities) if team_probabilities else None,
        "market": "team_totals",
    }
    available_ev = [
        (
            key,
            ev_per_unit(
                probability,
                ((prediction.get("odds") or {}).get(key) or {}).get("odds"),
            ),
            probability,
        )
        for key, probability in team_total_ev
    ]
    available_ev = [item for item in available_ev if item[1] is not None]
    if available_ev:
        key, _value, probability = max(available_ev, key=lambda item: item[1])
        extra = ev_detail(key, probability)
        if extra:
            team_pick.update(extra)
    return [ml_pick, spread_pick, total_pick, team_pick]


def _prediction_outcomes(
    prediction: Optional[Dict[str, Any]],
    home: str,
    away: str,
    home_score: Optional[int] = None,
    away_score: Optional[int] = None,
) -> Dict[str, Any]:
    if not prediction:
        return {"settled": False, "pending": False, "outcomes": []}
    if not int(prediction.get("settled") or 0):
        return {"settled": False, "pending": True, "outcomes": []}

    def outcome(result: Any) -> str:
        if result is None:
            return "not_evaluated"
        result = int(result)
        return "hit" if result == 1 else "push" if result == -1 else "miss"

    def selected(prob_home: Any, prob_away: Any) -> str:
        return "home" if float(prob_home or 0) >= float(prob_away or 0) else "away"

    ml_selection = selected(prediction.get("prob_home_ml"), prediction.get("prob_away_ml"))
    spread_selection = selected(
        prediction.get("prob_home_spread"), prediction.get("prob_away_spread")
    )
    total_selection = (
        "over" if float(prediction.get("prob_over") or 0) >=
        float(prediction.get("prob_under") or 0) else "under"
    )
    home_tt_selection = (
        "over" if float(prediction.get("prob_home_tt_over") or 0) >=
        float(prediction.get("prob_home_tt_under") or 0) else "under"
    )
    away_tt_selection = (
        "over" if float(prediction.get("prob_away_tt_over") or 0) >=
        float(prediction.get("prob_away_tt_under") or 0) else "under"
    )
    spread_line = prediction.get("spread_line")
    total_line = prediction.get("total_line")
    home_tt_line = prediction.get("home_tt_line")
    away_tt_line = prediction.get("away_tt_line")

    # EV pre-partido congelado por clave de mercado (para la evaluacion de picks).
    ev_map = prediction.get("ev") or {}
    def frozen_ev(key: str) -> Optional[float]:
        value = ev_map.get(key)
        if value is None:
            return None
        try:
            return round(float(value) * 100.0, 2)
        except (TypeError, ValueError):
            return None

    entries = [
        {
            "market": "ml",
            "label": f"{home if ml_selection == 'home' else away} Moneyline",
            "probability": calibrate_probability(prediction.get(
                "prob_home_ml" if ml_selection == "home" else "prob_away_ml"
            )),
            "result": outcome(prediction.get("res_ml")),
            "ev_pct": frozen_ev(f"ml:{ml_selection}"),
        },
        {
            "market": "spread",
            "label": (
                f"{home if spread_selection == 'home' else away} Spread "
                f"{float(spread_line if spread_selection == 'home' else -spread_line):+.1f}"
                if spread_line is not None else "Spread · sin línea real"
            ),
            "probability": calibrate_probability(prediction.get(
                "prob_home_spread" if spread_selection == "home" else "prob_away_spread"
            )),
            "result": outcome(
                prediction.get("res_spread") if spread_line is not None else None
            ),
            "ev_pct": frozen_ev(f"spread:{spread_selection}"),
        },
        {
            "market": "total",
            "label": (
                f"{total_selection.upper()} {float(total_line):.1f}"
                if total_line is not None else "Total · sin línea real"
            ),
            "probability": calibrate_probability(prediction.get(
                "prob_over" if total_selection == "over" else "prob_under"
            )),
            "result": outcome(
                prediction.get("res_total") if total_line is not None else None
            ),
            "ev_pct": frozen_ev(f"total:{total_selection}"),
        },
        {
            "market": "tt_home",
            "label": (
                f"{home} Team Total {home_tt_selection.upper()} {float(home_tt_line):.1f}"
                if home_tt_line is not None else f"{home} Team Total · sin línea real"
            ),
            "probability": calibrate_probability(prediction.get(
                "prob_home_tt_over" if home_tt_selection == "over"
                else "prob_home_tt_under"
            )),
            "result": outcome(
                prediction.get("res_home_tt") if home_tt_line is not None else None
            ),
            "ev_pct": frozen_ev(f"tt_home:{home_tt_selection}"),
        },
        {
            "market": "tt_away",
            "label": (
                f"{away} Team Total {away_tt_selection.upper()} {float(away_tt_line):.1f}"
                if away_tt_line is not None else f"{away} Team Total · sin línea real"
            ),
            "probability": calibrate_probability(prediction.get(
                "prob_away_tt_over" if away_tt_selection == "over"
                else "prob_away_tt_under"
            )),
            "result": outcome(
                prediction.get("res_away_tt") if away_tt_line is not None else None
            ),
            "ev_pct": frozen_ev(f"tt_away:{away_tt_selection}"),
        },
    ]
    evaluated = [row for row in entries if row["result"] in {"hit", "miss", "push"}]
    return {
        "settled": True,
        "pending": False,
        "score": (
            f"{away_score}–{home_score}"
            if home_score is not None and away_score is not None else None
        ),
        "hits": sum(row["result"] == "hit" for row in evaluated),
        "evaluated": len(evaluated),
        "outcomes": entries,
    }


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return None
    return value


def _valid_date(raw: Optional[str], fallback: date) -> date:
    try:
        return date.fromisoformat(raw) if raw else fallback
    except ValueError:
        return fallback


def _first(query: Dict[str, List[str]], key: str) -> Optional[str]:
    return query.get(key, [None])[0]


def _to_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _optional_float(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace(",", "."))
    except ValueError as exc:
        raise ValueError(f"Línea no numérica: {value}") from exc


def make_handler(dashboard: Dashboard) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "MavericksDashboard/1.0"

        def log_message(self, fmt: str, *args: Any) -> None:
            LOG.info("%s - %s", self.address_string(), fmt % args)

        def _send(self, status: int, content: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(content)))
            # Cabeceras de seguridad
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(content)

        def _json(self, status: int, value: Any) -> None:
            self._send(status, json.dumps(_json_safe(value), ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/api/state":
                try:
                    self._json(200, dashboard.state(parse_qs(parsed.query)))
                except Exception as exc:
                    LOG.exception("Error armando estado del dashboard")
                    self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
                return
            if parsed.path == "/api/refresh":
                if READ_ONLY:
                    self._json(403, {"error": "Servidor en modo solo lectura."})
                    return
                self._json(202, {"started": dashboard.request_refresh(force=True)})
                return
            if parsed.path == "/api/live":
                q = parse_qs(parsed.query)
                self._json(200, dashboard.live_details((q.get("game_id", [""])[0])))
                return
            if parsed.path == "/api/health":
                self._json(200, {"ok": True, "app": APP_NAME, "db": str(DB_PATH)})
                return
            if parsed.path == "/api/agents":
                q = parse_qs(parsed.query)
                game_id = q.get("game_id", [None])[0]
                game = dashboard.db.get_game(game_id) if game_id else None
                # Usar adaptador de solo lectura para consistencia
                ro = _get_ro_adapter()
                self._json(200, agents_status(ro, game))
                return
            if parsed.path == "/api/daily_learning":
                query = parse_qs(parsed.query)
                game_date = query.get("date", [None])[0]
                self._json(200, dashboard.get_daily_learning(game_date))
                return
            if parsed.path == "/api/parlays_history":
                query = parse_qs(parsed.query)
                game_date = query.get("date", [None])[0]
                self._json(200, dashboard.get_parlays_history(game_date))
                return
            if parsed.path == "/api/learning_insights":
                query = parse_qs(parsed.query)
                limit = int(query.get("limit", ["12"])[0])
                self._json(200, dashboard.get_learning_insights(limit))
                return
            if parsed.path == "/api/pick_performance":
                query = parse_qs(parsed.query)
                days = int(query.get("days", ["30"])[0])
                market = query.get("market", [None])[0]
                self._json(200, dashboard.get_pick_performance(days, market))
                return
            path = WEB_DIR / ("index.html" if parsed.path == "/" else parsed.path.lstrip("/"))
            if not path.is_file() or WEB_DIR.resolve() not in path.resolve().parents:
                self._send(404, b"Not found", "text/plain; charset=utf-8")
                return
            content_type = {
                ".html": "text/html; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".js": "application/javascript; charset=utf-8",
                ".svg": "image/svg+xml",
                ".png": "image/png",
                ".ico": "image/x-icon",
            }.get(path.suffix, "application/octet-stream")
            self._send(200, path.read_bytes(), content_type)

        def do_POST(self) -> None:
            # --- Seguridad P0 ---
            client_ip = self.headers.get("CF-Connecting-IP") or (
                self.client_address[0] if self.client_address else ""
            )
            if AUTH_TOKEN:
                provided = self.headers.get("X-Auth-Token") or ""
                if not hmac.compare_digest(provided, AUTH_TOKEN):
                    self._json(403, {"error": "Token inválido o ausente."})
                    return
            if READ_ONLY:
                self._json(403, {"error": "Servidor en modo solo lectura (MAVERICKS_READ_ONLY=1)."})
                return
            if not _rate_ok(client_ip, self.path):
                self._json(429, {"error": "Demasiadas peticiones; espera un momento."})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 128_000:
                    self._json(413, {"error": "Solicitud demasiado grande."})
                    return
                body = json.loads(self.rfile.read(length) or b"{}")
                if self.path == "/api/lines":
                    self._json(200, dashboard.save_lines(body))
                elif self.path == "/api/injury":
                    self._json(200, dashboard.save_injury(body))
                elif self.path == "/api/parlay":
                    self._json(200, dashboard.calculate_parlay(body))
                elif self.path == "/api/explain":
                    self._json(200, dashboard.explain_pick(body))
                elif self.path == "/api/explain_parlay":
                    self._json(200, dashboard.explain_parlay(body))
                elif self.path == "/api/closing":
                    self._json(200, dashboard.capture_closing(body))
                else:
                    self._json(404, {"error": "Ruta no encontrada."})
            except (ValueError, json.JSONDecodeError) as exc:
                self._json(400, {"error": str(exc)})
            except Exception as exc:
                LOG.exception("Falló una operación del dashboard")
                self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

    return Handler


def _start_periodic_backup(db: "Database", interval_sec: int = 6 * 3600) -> None:
    """Hilo ligero opcional: respaldo WAL seguro periódico con backup_live()
    (valida integrity_check/foreign_key_check/conteos y promueve atómicamente).
    No bloquea lecturas/escrituras activas. Se puede desactivar con
    MAVERICKS_NO_BACKUP=1."""
    import os
    if os.environ.get("MAVERICKS_NO_BACKUP") == "1":
        return

    def _loop():
        while True:
            try:
                time.sleep(max(600, int(interval_sec)))
                path = db.backup_live()
                LOG.info("Respaldo WAL periódico validado -> %s", path)
            except Exception as exc:  # nunca romper el hilo
                LOG.warning("Respaldo periódico falló: %s", exc)

    t = threading.Thread(target=_loop, name="mavericks-backup", daemon=True)
    t.start()


def _start_refresh_loop(dashboard: "Dashboard", interval_sec: int = 8) -> None:
    """Refresco periódico del servidor (independiente del sondeo del navegador).
    Mantiene marcadores/líneas frescos aunque la pestaña esté en segundo plano.
    request_refresh() ya limita la cadencia (6 s en vivo / 20 s programado)."""

    def _loop():
        while True:
            try:
                time.sleep(max(3, int(interval_sec)))
                dashboard.request_refresh()
            except Exception as exc:
                LOG.warning("Refresh loop falló: %s", exc)

    threading.Thread(target=_loop, name="mavericks-refresh", daemon=True).start()


def serve(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> None:
    dashboard = Dashboard()
    server = ThreadingHTTPServer((host, port), make_handler(dashboard))
    server.daemon_threads = True
    dashboard.request_refresh(force=True)
    _start_periodic_backup(dashboard.db)
    _start_refresh_loop(dashboard)
    url = f"http://{host}:{server.server_port}/"
    LOG.info("%s disponible en %s", APP_NAME, url)
    if READ_ONLY:
        LOG.warning("Modo SOLO LECTURA activo (POST/refresh rechazados con 403)")
    if AUTH_TOKEN:
        LOG.info("Token de autenticación requerido (X-Auth-Token)")
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOG.info("Cerrando servidor local")
    finally:
        server.server_close()
        dashboard.db.close()


def backfill(days: int = 30) -> Dict[str, Any]:
    """
    Backfill histórico: ingiere y liquida los últimos `days` días (pasados) para
    crecer la muestra de calibración. Respeta congelamiento y 0 duplicados.
    Úsalo: python web_app.py backfill 30
    """
    db = Database()
    connector = DataConnector(db)
    today = local_today()
    settled_total = 0
    per_day = []
    try:
        for i in range(1, max(1, int(days)) + 1):
            d = (today - timedelta(days=i)).isoformat()
            try:
                connector.refresh_scores(d, days=1)
            except Exception as exc:
                LOG.debug("backfill %s falló: %s", d, exc)
            res = settle_predictions(db)
            settled_total += int(res.get("settled") or 0)
            per_day.append({"date": d, "settled": res.get("settled")})
        # Recalibrar una vez con toda la muestra nueva (walk-forward).
        cal = calibrate(db)
        return {"ok": True, "days": int(days), "settled": settled_total,
                "per_day": per_day, "calibration": {"ok": cal.get("ok"),
                "activated": cal.get("activated"), "n": cal.get("n")}}
    finally:
        db.close()


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "backfill":
        n = int(sys.argv[2]) if len(sys.argv) > 2 else 30
        out = backfill(n)
        print("Backfill:", out)
    else:
        serve()
