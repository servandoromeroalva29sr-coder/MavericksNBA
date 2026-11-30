# -*- coding: utf-8 -*-
"""
ui_parlay.py
============
Constructor de parleys con cuota combinada, probabilidad correlacionada,
EV, Kelly y avisos de correlacion por partido.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

import customtkinter as ctk

from model_engine import parlay_metrics
from ui_theme import (
    ACCENT,
    ACCENT_HOVER,
    BORDER,
    BORDER_SOFT,
    CARD,
    CARD_ALT,
    EMPTY,
    FONT,
    FONT_MONO,
    GREEN,
    MUTED,
    MUTED_DARK,
    PANEL,
    RED,
    TEXT,
    TEXT_SOFT,
    YELLOW,
    card,
    clear_children,
    ev_color,
    fmt,
    fmt_odds,
    fmt_pct,
    pill,
    scrollable,
)


class ParlayPanel(ctk.CTkFrame):
    def __init__(
        self,
        master: Any,
        on_remove: Callable[[str], None],
        on_clear: Callable[[], None],
        on_save: Callable[[Dict[str, Any], float], None],
        on_toast: Callable[[str], None],
        default_stake: float = 10.0,
        ev_threshold: float = 2.0,
    ):
        super().__init__(master, fg_color="transparent")
        self.on_remove = on_remove
        self.on_clear = on_clear
        self.on_save = on_save
        self.on_toast = on_toast
        self.ev_threshold = ev_threshold
        self.legs: Dict[str, Dict[str, Any]] = {}
        self.last_result: Dict[str, Any] = {}
        self._build(default_stake)

    def _build(self, default_stake: float) -> None:
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=12, pady=(10, 4))
        ctk.CTkLabel(head, text="Resumen del parlay", font=(FONT, 16, "bold"),
                     text_color=TEXT).pack(side="left")
        self.count_pill = pill(head, "0 selecciones", MUTED)
        self.count_pill.pack(side="left", padx=(8, 0))
        ctk.CTkButton(
            head, text="Limpiar", width=64, height=26, corner_radius=6,
            fg_color="transparent", border_width=1, border_color=BORDER,
            hover_color=CARD_ALT, text_color=MUTED, font=(FONT, 10),
            command=self._clear,
        ).pack(side="right")

        self.legs_frame = scrollable(self, height=190)
        self.legs_frame.pack(fill="x", padx=8, pady=(2, 4))
        self.empty_label = ctk.CTkLabel(
            self.legs_frame,
            text="Añade selecciones con el botón + de la tabla de mercados.",
            font=(FONT, 10), text_color=MUTED_DARK, wraplength=260, justify="left",
        )
        self.empty_label.pack(anchor="w", padx=8, pady=10)

        stake_row = ctk.CTkFrame(self, fg_color="transparent")
        stake_row.pack(fill="x", padx=12, pady=(2, 4))
        ctk.CTkLabel(stake_row, text="Stake", font=(FONT, 11, "bold"),
                     text_color=TEXT_SOFT).pack(side="left")
        self.stake_var = ctk.StringVar(value=f"{default_stake:g}")
        self.stake_entry = ctk.CTkEntry(
            stake_row, textvariable=self.stake_var, width=72, height=26,
            fg_color=PANEL, border_color=BORDER, text_color=TEXT,
            font=(FONT_MONO, 11), justify="center",
        )
        self.stake_entry.pack(side="left", padx=(6, 4))
        self.stake_entry.bind("<Return>", lambda e: self.recompute())
        self.stake_entry.bind("<FocusOut>", lambda e: self.recompute())
        ctk.CTkLabel(stake_row, text="unidades", font=(FONT, 10),
                     text_color=MUTED).pack(side="left")

        self.metrics_card = card(self, fg_color=CARD_ALT)
        self.metrics_card.pack(fill="x", padx=10, pady=(4, 6))
        grid = ctk.CTkFrame(self.metrics_card, fg_color="transparent")
        grid.pack(fill="x", padx=10, pady=8)
        grid.grid_columnconfigure(0, weight=1)
        grid.grid_columnconfigure(1, weight=1)
        self.metric_labels: Dict[str, Any] = {}
        specs = [
            ("odds", "Cuota combinada"), ("prob", "P. correlacionada"),
            ("indep", "P. independiente"), ("corr", "Δ correlación"),
            ("ev", "EV / stake"),
            ("kelly", "Kelly"), ("payout", "Pago potencial"),
        ]
        for idx, (key, label) in enumerate(specs):
            frame = ctk.CTkFrame(grid, fg_color="transparent")
            frame.grid(row=idx // 2, column=idx % 2, sticky="ew", pady=2)
            ctk.CTkLabel(frame, text=label, font=(FONT, 9), text_color=MUTED,
                         anchor="w").pack(anchor="w")
            value = ctk.CTkLabel(frame, text="—", font=(FONT_MONO, 13, "bold"),
                                 text_color=TEXT, anchor="w")
            value.pack(anchor="w")
            self.metric_labels[key] = value

        self.warn_box = ctk.CTkTextbox(
            self, height=92, fg_color=PANEL, border_width=1, border_color=BORDER_SOFT,
            text_color=YELLOW, font=(FONT, 10), wrap="word",
        )
        self.warn_box.pack(fill="x", padx=10, pady=(2, 4))
        self.warn_box.insert("1.0", "Sin alertas. Añade al menos 2 selecciones.")
        self.warn_box.configure(state="disabled")

        self.save_btn = ctk.CTkButton(
            self, text="Guardar parlay", height=32, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#ffffff",
            font=(FONT, 11, "bold"), state="disabled", command=self._save,
        )
        self.save_btn.pack(fill="x", padx=10, pady=(2, 10))

    # ------------------------------------------------------------------
    def set_legs(self, legs: Dict[str, Dict[str, Any]]) -> None:
        self.legs = legs or {}
        self._render_legs()
        self.recompute()

    def add_leg(self, leg: Dict[str, Any]) -> bool:
        uid = str(leg.get("uid") or "")
        if not uid:
            return False
        self.legs[uid] = leg
        self._render_legs()
        self.recompute()
        return True

    def remove_leg(self, uid: str) -> None:
        self.legs.pop(uid, None)
        self._render_legs()
        self.recompute()

    def clear(self) -> None:
        self.legs.clear()
        self._render_legs()
        self.recompute()

    def _clear(self) -> None:
        self.on_clear()

    def _render_legs(self) -> None:
        clear_children(self.legs_frame)
        if not self.legs:
            self.empty_label = ctk.CTkLabel(
                self.legs_frame,
                text="Añade selecciones con el botón + de la tabla de mercados.",
                font=(FONT, 10), text_color=MUTED_DARK, wraplength=260, justify="left",
            )
            self.empty_label.pack(anchor="w", padx=8, pady=10)
            self.count_pill.configure(text="0 selecciones", text_color=MUTED)
            return
        self.count_pill.configure(
            text=f"{len(self.legs)} selecciones", text_color=ACCENT
        )
        for uid, leg in list(self.legs.items()):
            row = ctk.CTkFrame(self.legs_frame, fg_color=CARD_ALT, corner_radius=7)
            row.pack(fill="x", pady=2)
            left = ctk.CTkFrame(row, fg_color="transparent")
            left.pack(side="left", fill="x", expand=True, padx=(8, 2), pady=4)
            ctk.CTkLabel(
                left, text=leg.get("label") or leg.get("market") or "Selección",
                font=(FONT, 10, "bold"), text_color=TEXT, anchor="w",
            ).pack(anchor="w")
            ctk.CTkLabel(
                left,
                text=f"{leg.get('game_label') or leg.get('game_id')} · "
                     f"P {fmt_pct(leg.get('prob'))} · cuota {fmt_odds(leg.get('odds'))}",
                font=(FONT, 9), text_color=MUTED, anchor="w",
            ).pack(anchor="w")
            ctk.CTkButton(
                row, text="✕", width=24, height=24, corner_radius=6,
                fg_color="transparent", hover_color=RED, text_color=MUTED,
                font=(FONT, 11, "bold"),
                command=lambda u=uid: self.on_remove(u),
            ).pack(side="right", padx=(0, 5))

    def _stake(self) -> float:
        try:
            value = float((self.stake_var.get() or "10").replace(",", "."))
            return max(0.0, value)
        except ValueError:
            return 10.0

    def recompute(self) -> Dict[str, Any]:
        legs: List[Dict[str, Any]] = list(self.legs.values())
        result = parlay_metrics(legs, stake=self._stake() or 1.0)
        self.last_result = result
        if not result.get("ok"):
            self.metric_labels["odds"].configure(text="—", text_color=TEXT)
            self.metric_labels["prob"].configure(text="—", text_color=TEXT)
            self.metric_labels["indep"].configure(text="—", text_color=TEXT)
            self.metric_labels["corr"].configure(text="—", text_color=TEXT)
            self.metric_labels["ev"].configure(text="—", text_color=TEXT)
            self.metric_labels["kelly"].configure(text="—", text_color=TEXT)
            self.metric_labels["payout"].configure(text="—", text_color=TEXT)
            warnings = result.get("warnings") or []
            if result.get("error"):
                warnings = [result["error"]] + warnings
            self._set_warnings(warnings, YELLOW)
            self.save_btn.configure(state="disabled")
            return result

        self.metric_labels["odds"].configure(
            text=fmt_odds(result.get("combined_odds")), text_color=TEXT
        )
        self.metric_labels["prob"].configure(
            text=fmt_pct(result.get("prob"), 2),
            text_color=GREEN if (result.get("prob") or 0) >= 0.35 else YELLOW,
        )
        self.metric_labels["indep"].configure(
            text=fmt_pct(result.get("prob_independent"), 2), text_color=MUTED
        )
        correlation_effect = result.get("correlation_effect")
        self.metric_labels["corr"].configure(
            text=(
                EMPTY if correlation_effect is None
                else fmt(float(correlation_effect) * 100, 2, plus=True, suffix=" pp")
            ),
            text_color=(
                GREEN if (correlation_effect or 0) > 0
                else RED if (correlation_effect or 0) < 0
                else MUTED
            ),
        )
        ev_pct = result.get("ev_pct")
        self.metric_labels["ev"].configure(
            text=fmt(ev_pct, 1, plus=True, suffix="%"),
            text_color=ev_color(ev_pct, self.ev_threshold),
        )
        kelly = result.get("kelly")
        self.metric_labels["kelly"].configure(
            text=EMPTY if kelly is None else fmt(float(kelly) * 100, 1, suffix="%"),
            text_color=TEXT_SOFT,
        )
        payout = result.get("payout")
        self.metric_labels["payout"].configure(
            text=fmt(payout, 2), text_color=TEXT
        )
        warnings = result.get("warnings") or []
        color = YELLOW if warnings else GREEN
        self._set_warnings(warnings or ["Sin alertas de correlación."], color)
        self.save_btn.configure(state="normal")
        return result

    def _set_warnings(self, warnings: List[str], color: str) -> None:
        self.warn_box.configure(state="normal", text_color=color, border_color=color)
        self.warn_box.delete("1.0", "end")
        self.warn_box.insert("1.0", "\n".join(f"• {w}" for w in warnings))
        self.warn_box.configure(state="disabled")

    def _save(self) -> None:
        result = self.last_result
        if not result.get("ok"):
            self.on_toast("Añade al menos 1 selección con cuota.")
            return
        self.on_save(result, self._stake())
