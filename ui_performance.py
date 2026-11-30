# -*- coding: utf-8 -*-
"""
ui_performance.py
=================
Pestana de rendimiento: resumen de aciertos, pesos activos, historial de
versiones con opcion de revertir y ultimos partidos liquidados.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List

import customtkinter as ctk

from config import DEFAULT_WEIGHTS, MIN_GAMES_FOR_TRAINING
from ui_theme import (
    ACCENT,
    ACCENT_HOVER,
    BORDER,
    BORDER_SOFT,
    CARD,
    CARD_ALT,
    FONT,
    FONT_MONO,
    GREEN,
    MUTED,
    MUTED_DARK,
    ORANGE,
    PANEL,
    RED,
    TEXT,
    TEXT_SOFT,
    YELLOW,
    card,
    clear_children,
    fmt,
    fmt_pct,
    pill,
    result_mark,
    scrollable,
)


class PerformancePanel(ctk.CTkFrame):
    def __init__(
        self,
        master: Any,
        db: Any,
        on_calibrate: Callable[[], None],
        on_close_day: Callable[[], None],
        on_activate: Callable[[int], None],
        on_toast: Callable[[str], None],
    ):
        super().__init__(master, fg_color="transparent")
        self.db = db
        self.on_calibrate = on_calibrate
        self.on_close_day = on_close_day
        self.on_activate = on_activate
        self.on_toast = on_toast
        self._build()
        self.refresh()

    def _build(self) -> None:
        self.body = scrollable(self)
        self.body.pack(fill="both", expand=True)

        actions = ctk.CTkFrame(self.body, fg_color="transparent")
        actions.pack(fill="x", padx=6, pady=(6, 2))
        self.calibrate_btn = ctk.CTkButton(
            actions, text="Calibrar / Entrenar Modelo", height=32, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#ffffff",
            font=(FONT, 11, "bold"), command=self.on_calibrate,
        )
        self.calibrate_btn.pack(fill="x", pady=2)
        self.close_btn = ctk.CTkButton(
            actions, text="Cerrar jornada y liquidar", height=30, corner_radius=8,
            fg_color="transparent", border_width=1, border_color=BORDER,
            hover_color=CARD_ALT, text_color=TEXT_SOFT, font=(FONT, 11),
            command=self.on_close_day,
        )
        self.close_btn.pack(fill="x", pady=2)
        self.status_label = ctk.CTkLabel(
            actions, text="", font=(FONT, 9), text_color=MUTED, wraplength=320,
            justify="left",
        )
        self.status_label.pack(anchor="w", pady=(2, 0))

        self.summary_card = card(self.body)
        self.summary_card.pack(fill="x", padx=6, pady=6)
        head = ctk.CTkFrame(self.summary_card, fg_color="transparent")
        head.pack(fill="x", padx=12, pady=(10, 2))
        ctk.CTkLabel(head, text="Rendimiento", font=(FONT, 14, "bold"),
                     text_color=TEXT).pack(side="left")
        self.samples_pill = pill(head, "", MUTED)
        self.samples_pill.pack(side="right")
        self.summary_grid = ctk.CTkFrame(self.summary_card, fg_color="transparent")
        self.summary_grid.pack(fill="x", padx=8, pady=(0, 10))

        self.recent_card = card(self.body)
        self.recent_card.pack(fill="x", padx=6, pady=(0, 6))
        rhead = ctk.CTkFrame(self.recent_card, fg_color="transparent")
        rhead.pack(fill="x", padx=12, pady=(10, 2))
        ctk.CTkLabel(
            rhead, text="Acierto por mercado · últimos 7 días",
            font=(FONT, 13, "bold"), text_color=TEXT,
        ).pack(side="left")
        self.recent_grid = ctk.CTkFrame(self.recent_card, fg_color="transparent")
        self.recent_grid.pack(fill="x", padx=8, pady=(0, 10))

        self.weights_card = card(self.body)
        self.weights_card.pack(fill="x", padx=6, pady=(0, 6))
        whead = ctk.CTkFrame(self.weights_card, fg_color="transparent")
        whead.pack(fill="x", padx=12, pady=(10, 2))
        ctk.CTkLabel(whead, text="Pesos activos", font=(FONT, 14, "bold"),
                     text_color=TEXT).pack(side="left")
        self.version_pill = pill(whead, "v0", MUTED)
        self.version_pill.pack(side="right")
        self.weights_body = ctk.CTkFrame(self.weights_card, fg_color="transparent")
        self.weights_body.pack(fill="x", padx=12, pady=(0, 10))

        self.history_card = card(self.body)
        self.history_card.pack(fill="x", padx=6, pady=(0, 6))
        hhead = ctk.CTkFrame(self.history_card, fg_color="transparent")
        hhead.pack(fill="x", padx=12, pady=(10, 2))
        ctk.CTkLabel(hhead, text="Historial de versiones", font=(FONT, 14, "bold"),
                     text_color=TEXT).pack(side="left")
        ctk.CTkLabel(hhead, text="revertir = activar una version anterior",
                     font=(FONT, 9), text_color=MUTED).pack(side="left", padx=(6, 0), pady=(3, 0))
        self.history_body = ctk.CTkFrame(self.history_card, fg_color="transparent")
        self.history_body.pack(fill="x", padx=8, pady=(0, 10))

        self.results_card = card(self.body)
        self.results_card.pack(fill="x", padx=6, pady=(0, 10))
        rhead = ctk.CTkFrame(self.results_card, fg_color="transparent")
        rhead.pack(fill="x", padx=12, pady=(10, 2))
        ctk.CTkLabel(rhead, text="Últimos partidos liquidados", font=(FONT, 14, "bold"),
                     text_color=TEXT).pack(side="left")
        self.results_body = ctk.CTkFrame(self.results_card, fg_color="transparent")
        self.results_body.pack(fill="x", padx=8, pady=(0, 10))

    # ------------------------------------------------------------------
    def set_busy(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        try:
            self.calibrate_btn.configure(state=state)
            self.close_btn.configure(state=state)
        except Exception:
            pass

    def set_status(self, text: str, color: str = MUTED) -> None:
        self.status_label.configure(text=text, text_color=color)

    def refresh(self) -> None:
        try:
            summary = self.db.get_performance_summary()
            weights = self.db.get_active_weights()
            history = self.db.get_weight_history(12)
            rows = self.db.get_market_performance()
            recent_rows = self.db.get_market_performance(days=7)
            samples = self.db.count_training_samples()
        except Exception as exc:
            self.set_status(f"Error leyendo rendimiento: {exc}", RED)
            return
        tt_vals = []
        for row in rows:
            for key in ("res_home_tt", "res_away_tt"):
                value = row.get(key)
                if value is not None and int(value) >= 0:
                    tt_vals.append(int(value))
        if tt_vals:
            summary = dict(summary)
            summary["acc_tt"] = sum(tt_vals) / len(tt_vals)
        self._render_summary(summary)
        self._render_recent_markets(recent_rows)
        self._render_weights(weights, samples)
        self._render_history(history)
        self._render_results(rows)

    def _render_recent_markets(self, rows: List[Dict[str, Any]]) -> None:
        clear_children(self.recent_grid)
        categories = [
            ("Ganador", ("res_ml",)),
            ("Spread", ("res_spread",)),
            ("Over / Under", ("res_total",)),
            ("Team Totals", ("res_home_tt", "res_away_tt")),
        ]
        for idx, (label, keys) in enumerate(categories):
            outcomes = [
                int(row[key])
                for row in rows
                for key in keys
                if row.get(key) is not None and int(row[key]) >= 0
            ]
            accuracy = sum(outcomes) / len(outcomes) if outcomes else None
            frame = ctk.CTkFrame(self.recent_grid, fg_color=CARD_ALT, corner_radius=8)
            frame.grid(row=idx // 2, column=idx % 2, sticky="nsew", padx=3, pady=3)
            self.recent_grid.grid_columnconfigure(idx % 2, weight=1)
            ctk.CTkLabel(
                frame, text=label, font=(FONT, 9), text_color=MUTED, anchor="w",
            ).pack(anchor="w", padx=8, pady=(5, 0))
            value = "—" if accuracy is None else fmt_pct(accuracy)
            ctk.CTkLabel(
                frame, text=value, font=(FONT_MONO, 15, "bold"),
                text_color=(
                    GREEN if accuracy is not None and accuracy >= 0.55
                    else YELLOW if accuracy is not None and accuracy >= 0.48
                    else RED if accuracy is not None
                    else MUTED
                ),
                anchor="w",
            ).pack(anchor="w", padx=8)
            ctk.CTkLabel(
                frame, text=f"{len(outcomes)} selecciones liquidadas",
                font=(FONT, 8), text_color=MUTED_DARK, anchor="w",
            ).pack(anchor="w", padx=8, pady=(0, 5))

    def _render_summary(self, summary: Dict[str, Any]) -> None:
        clear_children(self.summary_grid)
        n = int(summary.get("n_games") or 0)
        self.samples_pill.configure(
            text=f"{n} liquidados", text_color=GREEN if n else MUTED
        )
        specs = [
            ("MAE margen", summary.get("mae_margin"), 2, ""),
            ("MAE total", summary.get("mae_total"), 2, ""),
            ("Brier ML", summary.get("brier_ml"), 3, ""),
            ("Acierto ML", summary.get("acc_ml"), 1, "%"),
            ("Acierto spread", summary.get("acc_spread"), 1, "%"),
            ("Acierto total", summary.get("acc_total"), 1, "%"),
            ("Acierto TT", summary.get("acc_tt"), 1, "%"),
            ("ROI ML", summary.get("roi_ml"), 2, "%"),
            ("ROI Spread", summary.get("roi_spread"), 2, "%"),
            ("ROI Total", summary.get("roi_total"), 2, "%"),
            ("ROI TT", summary.get("roi_tt"), 2, "%"),
            ("Muestras", self.db.count_training_samples(), 0, ""),
        ]
        for idx, (label, value, decimals, suffix) in enumerate(specs):
            frame = ctk.CTkFrame(self.summary_grid, fg_color=CARD_ALT, corner_radius=8)
            frame.grid(row=idx // 2, column=idx % 2, sticky="nsew", padx=3, pady=3)
            self.summary_grid.grid_columnconfigure(idx % 2, weight=1)
            ctk.CTkLabel(frame, text=label, font=(FONT, 9), text_color=MUTED,
                         anchor="w").pack(anchor="w", padx=8, pady=(5, 0))
            if value is None:
                text = "—"
            elif suffix == "%":
                text = fmt_pct(value, decimals)
            else:
                text = fmt(value, decimals)
            color = TEXT
            if label.startswith("Acierto") and value is not None:
                color = GREEN if float(value) >= 0.55 else (
                    YELLOW if float(value) >= 0.48 else RED
                )
            ctk.CTkLabel(frame, text=text, font=(FONT_MONO, 15, "bold"),
                         text_color=color, anchor="w").pack(anchor="w", padx=8, pady=(0, 5))

    def _render_weights(self, weights: Dict[str, Any], samples: int) -> None:
        clear_children(self.weights_body)
        version = int(weights.get("version") or 0)
        self.version_pill.configure(
            text=f"v{version}" if version else "v0 · por defecto",
            text_color=GREEN if version else MUTED,
        )
        items = [
            ("Temporada / L10", f"{fmt(weights.get('season_weight'), 2)} / "
                                f"{fmt(weights.get('l10_weight'), 2)}"),
            ("Localía", fmt(weights.get("home_court"), 2)),
            ("Castigo B2B", fmt(weights.get("b2b_penalty"), 2)),
            ("Bonus descanso", fmt(weights.get("rest_bonus"), 2)),
            ("Factor bajas", fmt(weights.get("injury_factor"), 2)),
            ("Mezcla ritmo", fmt(weights.get("pace_blend"), 2)),
            ("Regresión ratings", fmt(weights.get("rating_shrink"), 2)),
            ("SD margen / total", f"{fmt(weights.get('margin_sd'), 1)} / "
                                  f"{fmt(weights.get('total_sd'), 1)}"),
        ]
        grid = ctk.CTkFrame(self.weights_body, fg_color="transparent")
        grid.pack(fill="x")
        grid.grid_columnconfigure(0, weight=1)
        grid.grid_columnconfigure(1, weight=1)
        for idx, (label, value) in enumerate(items):
            frame = ctk.CTkFrame(grid, fg_color="transparent")
            frame.grid(row=idx // 2, column=idx % 2, sticky="ew", pady=1)
            ctk.CTkLabel(frame, text=label, font=(FONT, 9), text_color=MUTED,
                         anchor="w").pack(anchor="w")
            ctk.CTkLabel(frame, text=value, font=(FONT_MONO, 11, "bold"),
                         text_color=TEXT_SOFT, anchor="w").pack(anchor="w")
        needed = max(0, MIN_GAMES_FOR_TRAINING - samples)
        note = (
            f"{samples} muestras de entrenamiento."
            if needed == 0 else
            f"{samples} muestras. Faltan {needed} para calibrar."
        )
        ctk.CTkLabel(self.weights_body, text=note, font=(FONT, 9),
                     text_color=YELLOW if needed else MUTED, anchor="w").pack(
            fill="x", pady=(4, 0)
        )

    def _render_history(self, history: List[Dict[str, Any]]) -> None:
        clear_children(self.history_body)
        if not history:
            ctk.CTkLabel(self.history_body, text="Todavía no hay versiones calibradas.",
                         font=(FONT, 10), text_color=MUTED_DARK).pack(anchor="w", padx=4, pady=4)
            return
        for row in history:
            active = int(row.get("is_active") or 0) == 1
            frame = ctk.CTkFrame(
                self.history_body, fg_color=CARD_ALT if active else "transparent",
                corner_radius=7, border_width=1,
                border_color=GREEN if active else BORDER_SOFT,
            )
            frame.pack(fill="x", pady=2)
            left = ctk.CTkFrame(frame, fg_color="transparent")
            left.pack(side="left", fill="x", expand=True, padx=8, pady=4)
            title = ctk.CTkLabel(
                left,
                text=f"v{row.get('version')} · {(row.get('created_at') or '')[:16]}",
                font=(FONT, 10, "bold"), text_color=TEXT if active else TEXT_SOFT,
                anchor="w",
            )
            title.pack(anchor="w")
            detail = (
                f"MAE {fmt(row.get('mae_margin'), 2)} / {fmt(row.get('mae_total'), 2)}"
                f" · Brier {fmt(row.get('brier_ml'), 3)}"
                f" · ML {fmt_pct(row.get('acc_ml'))}"
            )
            ctk.CTkLabel(left, text=detail, font=(FONT, 9), text_color=MUTED,
                         anchor="w").pack(anchor="w")
            if active:
                ctk.CTkLabel(frame, text="ACTIVA", font=(FONT, 9, "bold"),
                             text_color=GREEN).pack(side="right", padx=8)
            else:
                ctk.CTkButton(
                    frame, text="Activar", width=58, height=24, corner_radius=6,
                    fg_color="transparent", border_width=1, border_color=BORDER,
                    hover_color=ACCENT, text_color=TEXT_SOFT, font=(FONT, 9),
                    command=lambda v=row.get("version"): self.on_activate(int(v)),
                ).pack(side="right", padx=6)

    def _render_results(self, rows: List[Dict[str, Any]]) -> None:
        clear_children(self.results_body)
        if not rows:
            ctk.CTkLabel(self.results_body, text="Sin partidos liquidados todavía.",
                         font=(FONT, 10), text_color=MUTED_DARK).pack(anchor="w", padx=4, pady=4)
            return
        for row in rows[:12]:
            frame = ctk.CTkFrame(self.results_body, fg_color=CARD_ALT, corner_radius=7)
            frame.pack(fill="x", pady=2)
            top = ctk.CTkFrame(frame, fg_color="transparent")
            top.pack(fill="x", padx=8, pady=(4, 0))
            ctk.CTkLabel(
                top,
                text=f"{row.get('away_abbr')} @ {row.get('home_abbr')}",
                font=(FONT, 10, "bold"), text_color=TEXT, anchor="w",
            ).pack(side="left")
            ctk.CTkLabel(
                top, text=str(row.get("game_date") or ""), font=(FONT, 9),
                text_color=MUTED,
            ).pack(side="right")
            actual_margin = row.get("actual_margin")
            actual_total = row.get("actual_total")
            text = (
                f"Margen {fmt(row.get('exp_margin'), 1, plus=True)} "
                f"(real {fmt(actual_margin, 0, plus=True)}) · "
                f"Total {fmt(row.get('exp_total'), 1)} "
                f"(real {fmt(actual_total, 0)})"
            )
            ctk.CTkLabel(frame, text=text, font=(FONT, 9), text_color=MUTED,
                         anchor="w").pack(fill="x", padx=8)
            marks = (
                f"ML {result_mark(row.get('res_ml'))}  "
                f"S {result_mark(row.get('res_spread'))}  "
                f"T {result_mark(row.get('res_total'))}  "
                f"v{row.get('model_version') or 0}"
            )
            ctk.CTkLabel(frame, text=marks, font=(FONT, 9, "bold"),
                         text_color=TEXT_SOFT, anchor="w").pack(fill="x", padx=8, pady=(0, 4))
