# -*- coding: utf-8 -*-
"""Local HTTP server and JSON API for the VOLCKER PARLAY dashboard."""

from __future__ import annotations

import json
import logging
import threading
import time
import webbrowser
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

from analytics_service import analyze_game
from config import APP_NAME, BASE_DIR, DB_PATH
from data_connectors import DataConnector
from database import Database
from model_engine import parlay_metrics, parse_odds
from training_engine import close_and_learn, performance_report

LOG = logging.getLogger("volcker.web")
WEB_DIR = BASE_DIR / "web"
SCHEDULE_REFRESH_SECONDS = 300
LIVE_REFRESH_SECONDS = 15


class Dashboard:
    def __init__(self) -> None:
        self.db = Database(DB_PATH)
        self.connector = DataConnector(self.db)
        self._refresh_lock = threading.Lock()
        self._refreshing = False
        self._last_attempt = 0.0
        self._refresh_result: Dict[str, Any] = {}
        self._refresh_error: Optional[str] = None

    def request_refresh(self, force: bool = False) -> bool:
        with self._refresh_lock:
            if self._refreshing:
                return False
            live_games = self.db.get_games(date.today().isoformat(), days=1)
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
        before = {
            game["game_id"]: str(game.get("status") or "").lower()
            for game in self.db.get_games(date.today().isoformat(), days=7)
        }
        try:
            self._refresh_result = self.connector.refresh_scores(
                date.today().isoformat(), days=7
            )
            finalized = [
                game for game in self.db.get_games(date.today().isoformat(), days=7)
                if str(game.get("status") or "").lower() == "final"
                and before.get(game["game_id"]) != "final"
            ]
            if finalized:
                self._refresh_result["postgame"] = close_and_learn(
                    self.db, connector=self.connector, auto_calibrate=True
                )
            self._refresh_error = self._refresh_result.get("error")
        except Exception as exc:
            self._refresh_error = f"{type(exc).__name__}: {exc}"
            LOG.exception("Falló la actualización de datos públicos")
        finally:
            with self._refresh_lock:
                self._refreshing = False

    def state(self, query: Dict[str, List[str]]) -> Dict[str, Any]:
        today = date.today()
        start = _valid_date(_first(query, "date"), today)
        days = max(1, min(14, _to_int(_first(query, "days"), 1)))
        self.request_refresh()
        games = _dedupe_games(self.db.get_games(start.isoformat(), days=days))
        selected_id = _first(query, "game_id")
        selected = next((game for game in games if game["game_id"] == selected_id), None)
        if selected is None and games:
            selected = games[0]
        analyses: Dict[str, Dict[str, Any]] = {}
        cards = []
        for game in games:
            analysis = analyze_game(self.db, game)
            analyses[str(game["game_id"])] = analysis
            cards.append(_game_card(game, analysis))
        detail = None
        if selected:
            analysis = analyses[str(selected["game_id"])]
            detail = _game_detail(selected, analysis)
        report: Dict[str, Any]
        try:
            report = performance_report(self.db)
        except Exception as exc:
            LOG.exception("No se pudo generar el reporte de rendimiento")
            report = {"error": f"{type(exc).__name__}: {exc}"}
        return {
            "app_name": APP_NAME,
            "date": start.isoformat(),
            "days": days,
            "games": cards,
            "selected": detail,
            "data": {
                "refreshing": self._refreshing,
                "last_sync": self.db.get_meta("last_live_sync"),
                "sources": self.db.get_meta("last_live_sources", []),
                "error": self._refresh_error or self.db.get_meta("last_live_error"),
            },
            "performance": _json_safe(report),
            "parlays": _json_safe(self.db.get_parlays(20)),
            "weights": _json_safe(self.db.get_active_weights()),
            "training_samples": self.db.count_training_samples(),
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
                legs, float(result["combined_odds"]), float(result["prob"]),
                float(result["ev"]), stake, notes="Guardado desde VOLCKER PARLAY",
            )
        return _json_safe(result)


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


def _game_card(game: Dict[str, Any], analysis: Dict[str, Any]) -> Dict[str, Any]:
    projection = analysis["projection"]
    probabilities = analysis["probabilities"]
    return {
        "game_id": game["game_id"],
        "date": game.get("game_date"),
        "time": game.get("start_time"),
        "home": game["home_abbr"],
        "away": game["away_abbr"],
        "status": game.get("status") or "Scheduled",
        "status_detail": game.get("status_detail"),
        "home_score": game.get("home_score"),
        "away_score": game.get("away_score"),
        "period": game.get("period"),
        "clock": game.get("clock"),
        "margin": round(float(projection.get("exp_margin") or 0), 1),
        "total": round(float(projection.get("exp_total") or 0), 1),
        "home_win_prob": round(float(probabilities.get("ml_home") or 0), 4),
        "lines_available": bool(analysis["market_lines"]),
        "source": game.get("source"),
        "lineups": game.get("lineups") or {},
    }


def _game_detail(game: Dict[str, Any], analysis: Dict[str, Any]) -> Dict[str, Any]:
    return {
        **_game_card(game, analysis),
        "venue": game.get("venue"),
        "summary": game.get("live_summary"),
        "last_score_update": game.get("updated_at"),
        "period_scores": game.get("period_scores") or {},
        "live_plays": game.get("live_plays") or [],
        "projection": analysis["projection"],
        "probabilities": analysis["probabilities"],
        "picks": analysis["picks"],
        "market_summary": analysis["market_summary"],
        "markets": analysis["markets"],
        "market_lines": analysis["market_lines"],
        "reasons": analysis["reasons"],
        "features": analysis["features"],
        "injuries": analysis["injuries"],
        "lineups": game.get("lineups") or {},
        "stats_available": analysis["stats_available"],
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
        server_version = "VolckerDashboard/1.0"

        def log_message(self, fmt: str, *args: Any) -> None:
            LOG.info("%s - %s", self.address_string(), fmt % args)

        def _send(self, status: int, content: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(content)))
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
                self._json(202, {"started": dashboard.request_refresh(force=True)})
                return
            if parsed.path == "/api/health":
                self._json(200, {"ok": True, "app": APP_NAME, "db": str(DB_PATH)})
                return
            path = WEB_DIR / ("index.html" if parsed.path == "/" else parsed.path.lstrip("/"))
            if not path.is_file() or WEB_DIR.resolve() not in path.resolve().parents:
                self._send(404, b"Not found", "text/plain; charset=utf-8")
                return
            content_type = {
                ".html": "text/html; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".js": "application/javascript; charset=utf-8",
            }.get(path.suffix, "application/octet-stream")
            self._send(200, path.read_bytes(), content_type)

        def do_POST(self) -> None:
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 128_000:
                    self._json(413, {"error": "Solicitud demasiado grande."})
                    return
                body = json.loads(self.rfile.read(length) or b"{}")
                if self.path == "/api/lines":
                    self._json(200, dashboard.save_lines(body))
                elif self.path == "/api/parlay":
                    self._json(200, dashboard.calculate_parlay(body))
                else:
                    self._json(404, {"error": "Ruta no encontrada."})
            except (ValueError, json.JSONDecodeError) as exc:
                self._json(400, {"error": str(exc)})
            except Exception as exc:
                LOG.exception("Falló una operación del dashboard")
                self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

    return Handler


def serve(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> None:
    dashboard = Dashboard()
    server = ThreadingHTTPServer((host, port), make_handler(dashboard))
    server.daemon_threads = True
    dashboard.request_refresh(force=True)
    url = f"http://{host}:{server.server_port}/"
    LOG.info("%s disponible en %s", APP_NAME, url)
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOG.info("Cerrando servidor local")
    finally:
        server.server_close()
        dashboard.db.close()
