# -*- coding: utf-8 -*-
"""
ui_analysis.py
==============
Panel central de analisis profundo para mercados de EQUIPO:

  - banner del partido con logos, nombres completos, hora o marcador;
  - panel "Predicciones claras" con ganador, spread, total y team totals;
  - tarjeta destacada "Mayor ventaja (+EV)";
  - comparativa explicita modelo vs. lineas del mercado;
  - estadisticas, bajas con impacto visible y edicion rapida;
  - tabla de los 10 mercados con linea, modelo, diferencia, EV y Kelly.

No se realiza ninguna llamada de red desde este modulo: todo sale de los
datos ya calculados por app_ui/model_engine.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Dict, List, Optional

import customtkinter as ctk

from config import normalize_abbr, team_name
from model_engine import best_value_row, market_comparison, parse_odds
from ui_dialogs import ManualPlayerDialog
from ui_theme import (
    ACCENT,
    ACCENT_GLOW,
    ACCENT_HOVER,
    ACCENT_TINT,
    BG_SOFT,
    BLUE_STATUS,
    BORDER,
    BORDER_SOFT,
    CARD,
    CARD_ALT,
    EMPTY,
    FONT,
    FONT_EMOJI,
    FONT_MONO,
    GREEN,
    MUTED,
    MUTED_DARK,
    NEUTRAL_BLUE,
    NEUTRAL_BLUE_BORDER,
    NEUTRAL_BLUE_SOFT,
    ORANGE,
    PANEL,
    RED,
    RED_DARK,
    TEXT,
    TEXT_SOFT,
    YELLOW,
    YELLOW_DARK,
    card,
    clear_children,
    confidence_info,
    edge_color,
    ev_color,
    fmt,
    fmt_line,
    fmt_odds,
    fmt_pct,
    game_status_info,
    pill,
    prob_color,
    scrollable,
    status_color,
    status_short,
    team_logo_image,
    traffic_color,
    traffic_for_impact,
    value_info,
)


class AnalysisPanel(ctk.CTkFrame):
    def __init__(
        self,
        master: Any,
        on_odds_change: Callable[[str, str, str, Optional[float], Optional[float], str], None],
        on_lines_change: Callable[[Optional[Dict[str, float]]], None],
        on_manual_toggle: Callable[[str, str, bool], None],
        on_manual_add: Callable[[str, str, float], None],
        on_add_parlay: Callable[[Dict[str, Any]], None],
        on_save_prediction: Callable[[], None],
        on_toast: Callable[[str], None],
        ev_threshold: float = 2.0,
    ):
        super().__init__(master, fg_color="transparent")
        self.on_odds_change = on_odds_change
        self.on_lines_change = on_lines_change
        self.on_manual_toggle = on_manual_toggle
        self.on_manual_add = on_manual_add
        self.on_add_parlay = on_add_parlay
        self.on_save_prediction = on_save_prediction
        self.on_toast = on_toast
        self.ev_threshold = ev_threshold

        self.game: Dict[str, Any] = {}
        self.features: Dict[str, Any] = {}
        self.proj: Dict[str, Any] = {}
        self.probs: Dict[str, Any] = {}
        self.rows: List[Dict[str, Any]] = []
        self.odds: Dict[str, Dict[str, Any]] = {}
        self.manual_out: Dict[str, set] = {}
        self.manual_players: Dict[str, list] = {}
        self.lines_override: Optional[Dict[str, float]] = None
        self.recalculated = False
        self.market_widgets: List[Dict[str, Any]] = []

        self.body = scrollable(self)
        self.body.pack(fill="both", expand=True)
        self._build_header()
        self._build_predictions()
        self._build_market_compare()
        self._build_stats()
        self._build_injuries()
        self._build_markets()
        self.show_empty("Selecciona un partido de la lista para ver el análisis.")

    # ==================================================================
    # CONSTRUCCION ESTATICA
    # ==================================================================
    def _build_header(self) -> None:
        self.header_card = card(self.body, fg_color=CARD, border_width=0)
        self.header_card.pack(fill="x", padx=4, pady=(4, 8))

        top = ctk.CTkFrame(self.header_card, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=(12, 2))
        self.matchup_label = ctk.CTkLabel(
            top, text="—", font=(FONT, 20, "bold"), text_color=TEXT, anchor="w"
        )
        self.matchup_label.pack(side="left")
        self.status_pill = pill(top, "SIN DATOS", MUTED, CARD_ALT)
        self.status_pill.pack(side="left", padx=(10, 0))
        self.recalc_pill = pill(top, "PROYECCIÓN RECALCULADA POR BAJA", YELLOW, YELLOW_DARK)
        self.recalc_pill.pack(side="right")
        self.recalc_pill.pack_forget()

        self.sub_label = ctk.CTkLabel(
            self.header_card, text="", font=(FONT, 10), text_color=MUTED, anchor="w"
        )
        self.sub_label.pack(fill="x", padx=16, pady=(0, 6))

        self.banner = ctk.CTkFrame(
            self.header_card, fg_color=BG_SOFT, corner_radius=12, border_width=0
        )
        self.banner.pack(fill="x", padx=12, pady=(0, 12))
        self.banner.grid_columnconfigure(0, weight=1)
        self.banner.grid_columnconfigure(1, weight=0, minsize=128)
        self.banner.grid_columnconfigure(2, weight=1)

        self.team_banners: Dict[str, Dict[str, Any]] = {
            "away": self._team_banner(self.banner, 0, "away"),
            "home": self._team_banner(self.banner, 2, "home"),
        }

        center = ctk.CTkFrame(self.banner, fg_color="transparent")
        center.grid(row=0, column=1, sticky="nsew", padx=4, pady=10)
        self.center_main = ctk.CTkLabel(
            center, text="—", font=(FONT_MONO, 28, "bold"), text_color=TEXT
        )
        self.center_main.pack()
        self.center_caption = ctk.CTkLabel(
            center, text="", font=(FONT, 9, "bold"), text_color=MUTED
        )
        self.center_caption.pack()
        self.center_sub = ctk.CTkLabel(
            center, text="", font=(FONT, 9), text_color=MUTED, wraplength=120,
            justify="center",
        )
        self.center_sub.pack()

    def _team_banner(self, parent: Any, column: int, side: str) -> Dict[str, Any]:
        align = "w" if side == "away" else "e"
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        frame.grid(row=0, column=column, sticky="nsew", padx=10, pady=10)

        logo_holder = ctk.CTkFrame(frame, fg_color="transparent", width=56, height=56)
        logo_holder.pack_propagate(False)
        if side == "away":
            logo_holder.pack(side="left", padx=(0, 9))
        else:
            logo_holder.pack(side="right", padx=(9, 0))
        logo = ctk.CTkLabel(
            logo_holder, text="", width=52, height=52,
            fg_color="transparent", corner_radius=26,
        )
        logo.pack(expand=True)

        text = ctk.CTkFrame(frame, fg_color="transparent")
        text.pack(side="left" if side == "away" else "right", fill="x", expand=True)
        name = ctk.CTkLabel(
            text, text="—", font=(FONT, 13, "bold"), text_color=TEXT,
            anchor=align, justify=align, wraplength=175,
        )
        name.pack(fill="x")
        meta = ctk.CTkLabel(
            text, text="", font=(FONT, 10), text_color=MUTED, anchor=align
        )
        meta.pack(fill="x")
        form = ctk.CTkLabel(
            text, text="", font=(FONT, 9), text_color=MUTED_DARK, anchor=align
        )
        form.pack(fill="x")
        return {
            "frame": frame, "logo": logo, "name": name, "meta": meta,
            "form": form, "logo_image": None,
        }

    def _build_predictions(self) -> None:
        self.pred_card = card(self.body, fg_color=CARD, border_width=0)
        self.pred_card.pack(fill="x", padx=4, pady=(0, 8))

        head = ctk.CTkFrame(self.pred_card, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(12, 2))
        ctk.CTkLabel(
            head, text="Predicciones claras", font=(FONT, 14, "bold"), text_color=TEXT
        ).pack(side="left")
        ctk.CTkLabel(
            head, text="lectura directa del modelo", font=(FONT, 10), text_color=MUTED
        ).pack(side="left", padx=(8, 0), pady=(3, 0))

        self.ai_btn = ctk.CTkButton(
            head, text="Explicar valor con IA", width=158, height=28, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#ffffff",
            font=(FONT, 10, "bold"), command=self._explain_with_ai,
        )
        self.ai_btn.pack(side="right")
        self.ai_model_label = ctk.CTkLabel(
            head, text="", font=(FONT, 8), text_color=MUTED
        )
        self.ai_model_label.pack(side="right", padx=(0, 8))

        grid = ctk.CTkFrame(self.pred_card, fg_color="transparent")
        grid.pack(fill="x", padx=12, pady=(2, 6))
        grid.grid_columnconfigure(0, weight=1)
        grid.grid_columnconfigure(1, weight=1)
        specs = [
            ("winner", "GANADOR PROYECTADO"),
            ("spread", "SPREAD PROYECTADO"),
            ("total", "TOTAL PROYECTADO"),
            ("tt", "TEAM TOTALS"),
        ]
        self.pred_tiles: Dict[str, Dict[str, Any]] = {}
        for idx, (key, title) in enumerate(specs):
            tile = ctk.CTkFrame(
                grid, fg_color=CARD_ALT, corner_radius=10, border_width=0
            )
            tile.grid(row=idx // 2, column=idx % 2, sticky="nsew", padx=4, pady=4)
            title_lbl = ctk.CTkLabel(
                tile, text=title, font=(FONT, 8, "bold"), text_color=MUTED_DARK,
                anchor="w",
            )
            title_lbl.pack(fill="x", padx=11, pady=(9, 0))
            main_lbl = ctk.CTkLabel(
                tile, text="—", font=(FONT, 16, "bold"), text_color=TEXT, anchor="w"
            )
            main_lbl.pack(fill="x", padx=11)
            sub_lbl = ctk.CTkLabel(
                tile, text="", font=(FONT, 9), text_color=MUTED, anchor="w",
                wraplength=260, justify="left",
            )
            sub_lbl.pack(fill="x", padx=11)
            bottom = ctk.CTkFrame(tile, fg_color="transparent")
            bottom.pack(fill="x", padx=11, pady=(3, 9))
            prob_lbl = ctk.CTkLabel(
                bottom, text="", font=(FONT_MONO, 9, "bold"), text_color=TEXT_SOFT,
                anchor="w",
            )
            prob_lbl.pack(side="left")
            conf_lbl = pill(bottom, "—", MUTED, BG_SOFT)
            conf_lbl.pack(side="right")
            self.pred_tiles[key] = {
                "frame": tile, "main": main_lbl, "sub": sub_lbl,
                "prob": prob_lbl, "conf": conf_lbl,
            }

        # Tarjeta destacada: mayor ventaja +EV.
        self.best_card = ctk.CTkFrame(
            self.pred_card, fg_color=ACCENT_TINT, corner_radius=10,
            border_width=1, border_color=ACCENT_GLOW,
        )
        self.best_card.pack(fill="x", padx=12, pady=(2, 12))
        best_top = ctk.CTkFrame(self.best_card, height=2, fg_color=ACCENT)
        best_top.pack(fill="x", padx=1, pady=(1, 0))

        best_body = ctk.CTkFrame(self.best_card, fg_color="transparent")
        best_body.pack(fill="x", padx=12, pady=9)
        left = ctk.CTkFrame(best_body, fg_color="transparent")
        left.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            left, text="MAYOR VENTAJA +EV", font=(FONT, 8, "bold"),
            text_color=ACCENT_GLOW, anchor="w",
        ).pack(fill="x")
        self.best_label = ctk.CTkLabel(
            left, text="Sin cuotas ingresadas", font=(FONT, 13, "bold"),
            text_color=TEXT, anchor="w",
        )
        self.best_label.pack(fill="x")
        self.best_sub = ctk.CTkLabel(
            left, text="", font=(FONT, 9), text_color=TEXT_SOFT, anchor="w",
            wraplength=380, justify="left",
        )
        self.best_sub.pack(fill="x")

        right = ctk.CTkFrame(best_body, fg_color="transparent")
        right.pack(side="right", padx=(8, 0))
        self.best_ev = ctk.CTkLabel(
            right, text="—", font=(FONT_MONO, 20, "bold"), text_color=MUTED
        )
        self.best_ev.pack(anchor="e")
        self.best_pill = pill(right, "SIN CUOTA", MUTED, BG_SOFT)
        self.best_pill.pack(anchor="e", pady=(1, 3))
        self.best_add = ctk.CTkButton(
            right, text="Añadir al parley", width=112, height=24, corner_radius=6,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#ffffff",
            font=(FONT, 9, "bold"), state="disabled",
        )
        self.best_add.pack(anchor="e")

        self.ai_card = ctk.CTkFrame(
            self.pred_card, fg_color=BG_SOFT, corner_radius=10,
            border_width=1, border_color=BORDER,
        )
        self.ai_card.pack(fill="x", padx=12, pady=(0, 12))
        ai_head = ctk.CTkFrame(self.ai_card, fg_color="transparent")
        ai_head.pack(fill="x", padx=12, pady=(8, 2))
        ctk.CTkLabel(
            ai_head, text="Por qué tiene valor · IA local", font=(FONT, 9, "bold"),
            text_color=ACCENT_GLOW, anchor="w",
        ).pack(side="left")
        self.ai_status = ctk.CTkLabel(
            ai_head, text="", font=(FONT, 8), text_color=MUTED, anchor="e"
        )
        self.ai_status.pack(side="right")
        self.ai_text = ctk.CTkLabel(
            self.ai_card, text="", font=(FONT, 10), text_color=TEXT_SOFT,
            anchor="w", justify="left", wraplength=760,
        )
        self.ai_text.pack(fill="x", padx=12, pady=(0, 10))

    def _build_market_compare(self) -> None:
        self.compare_card = card(self.body, fg_color=CARD, border_width=0)
        self.compare_card.pack(fill="x", padx=4, pady=(0, 8))
        head = ctk.CTkFrame(self.compare_card, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(12, 2))
        ctk.CTkLabel(
            head, text="Modelo vs. mercado", font=(FONT, 14, "bold"),
            text_color=TEXT,
        ).pack(side="left")
        ctk.CTkLabel(
            head, text="diferencia de línea, probabilidad implícita y valor",
            font=(FONT, 10), text_color=MUTED,
        ).pack(side="left", padx=(8, 0), pady=(3, 0))
        self.compare_container = ctk.CTkFrame(
            self.compare_card, fg_color="transparent"
        )
        self.compare_container.pack(fill="x", padx=10, pady=(2, 12))

    def _build_stats(self) -> None:
        self.stats_card = card(self.body, fg_color=CARD, border_width=0)
        self.stats_card.pack(fill="x", padx=4, pady=(0, 8))
        head = ctk.CTkFrame(self.stats_card, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(12, 2))
        ctk.CTkLabel(
            head, text="Comparativa de equipos", font=(FONT, 14, "bold"),
            text_color=TEXT,
        ).pack(side="left")
        ctk.CTkLabel(
            head, text="temporada + L10/L5 + localía", font=(FONT, 10),
            text_color=MUTED,
        ).pack(side="left", padx=(8, 0), pady=(3, 0))
        self.stats_container = ctk.CTkFrame(self.stats_card, fg_color="transparent")
        self.stats_container.pack(fill="x", padx=10, pady=(0, 12))

    def _build_injuries(self) -> None:
        self.inj_card = card(self.body, fg_color=CARD, border_width=0)
        self.inj_card.pack(fill="x", padx=4, pady=(0, 8))
        head = ctk.CTkFrame(self.inj_card, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(12, 2))
        ctk.CTkLabel(
            head, text="Lesiones y bajas aplicadas", font=(FONT, 14, "bold"),
            text_color=TEXT,
        ).pack(side="left")
        self.inj_caption = ctk.CTkLabel(
            head, text="", font=(FONT, 10), text_color=MUTED
        )
        self.inj_caption.pack(side="left", padx=(8, 0), pady=(3, 0))

        cols = ctk.CTkFrame(self.inj_card, fg_color="transparent")
        cols.pack(fill="x", padx=10, pady=(0, 12))
        cols.grid_columnconfigure(0, weight=1)
        cols.grid_columnconfigure(1, weight=1)
        self.inj_columns: Dict[str, Dict[str, Any]] = {}
        for idx, side in enumerate(("away", "home")):
            frame = ctk.CTkFrame(cols, fg_color="transparent")
            frame.grid(row=0, column=idx, sticky="nsew", padx=6)
            title = ctk.CTkFrame(frame, fg_color="transparent")
            title.pack(fill="x")
            logo = ctk.CTkLabel(title, text="", width=20, height=20)
            logo.pack(side="left", padx=(0, 4))
            label = ctk.CTkLabel(
                title, text="—", font=(FONT, 11, "bold"), text_color=TEXT_SOFT
            )
            label.pack(side="left")
            add = ctk.CTkButton(
                title, text="+ baja", width=58, height=22, corner_radius=6,
                fg_color="transparent", border_width=1, border_color=BORDER,
                hover_color=CARD_ALT, text_color=MUTED, font=(FONT, 9),
                command=lambda s=side: self._open_manual(s),
            )
            add.pack(side="right")
            total = ctk.CTkLabel(
                frame, text="", font=(FONT, 9), text_color=MUTED, anchor="w"
            )
            total.pack(fill="x", pady=(1, 4))
            list_frame = ctk.CTkFrame(frame, fg_color="transparent")
            list_frame.pack(fill="x")
            self.inj_columns[side] = {
                "logo": logo, "title": label, "total": total, "list": list_frame,
            }

    def _build_markets(self) -> None:
        self.market_card = card(self.body, fg_color=CARD, border_width=0)
        self.market_card.pack(fill="x", padx=4, pady=(0, 12))
        head = ctk.CTkFrame(self.market_card, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(12, 2))
        ctk.CTkLabel(
            head, text="Mercados de equipo", font=(FONT, 14, "bold"),
            text_color=TEXT,
        ).pack(side="left")
        ctk.CTkLabel(
            head, text="Moneyline · Spread · Total · Team Totals",
            font=(FONT, 10), text_color=MUTED,
        ).pack(side="left", padx=(8, 0), pady=(3, 0))
        self.save_btn = ctk.CTkButton(
            head, text="Guardar proyección", width=140, height=28, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#ffffff",
            font=(FONT, 10, "bold"), command=self._save,
        )
        self.save_btn.pack(side="right")
        self.saved_label = ctk.CTkLabel(
            head, text="", font=(FONT, 9), text_color=GREEN
        )
        self.saved_label.pack(side="right", padx=(0, 8))

        lines = ctk.CTkFrame(
            self.market_card, fg_color=CARD_ALT, corner_radius=8, border_width=0
        )
        lines.pack(fill="x", padx=12, pady=(6, 4))
        ctk.CTkLabel(
            lines, text="Líneas de mercado", font=(FONT, 9, "bold"),
            text_color=MUTED,
        ).pack(side="left", padx=(9, 4))
        self.line_vars: Dict[str, ctk.StringVar] = {}
        self.line_entries: Dict[str, ctk.CTkEntry] = {}
        specs = [
            ("spread_home", "Spread"),
            ("total", "Total"),
            ("home_tt", "TT local"),
            ("away_tt", "TT visit."),
        ]
        for key, label in specs:
            ctk.CTkLabel(
                lines, text=label, font=(FONT, 8), text_color=MUTED
            ).pack(side="left", padx=(4, 1))
            var = ctk.StringVar(value="")
            entry = ctk.CTkEntry(
                lines, textvariable=var, width=54, height=26, fg_color=PANEL,
                border_color=BORDER, text_color=TEXT, font=(FONT_MONO, 9),
                justify="center",
            )
            entry.pack(side="left", padx=(0, 3))
            entry.bind("<Return>", lambda e: self._apply_lines())
            self.line_vars[key] = var
            self.line_entries[key] = entry
        ctk.CTkButton(
            lines, text="Aplicar", width=56, height=26, corner_radius=6,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#ffffff",
            font=(FONT, 9, "bold"), command=self._apply_lines,
        ).pack(side="left", padx=(3, 2))
        ctk.CTkButton(
            lines, text="Auto", width=42, height=26, corner_radius=6,
            fg_color="transparent", border_width=1, border_color=BORDER,
            hover_color=CARD, text_color=MUTED, font=(FONT, 9),
            command=self._reset_lines,
        ).pack(side="left", padx=(0, 6))

        self.table_header = ctk.CTkFrame(self.market_card, fg_color="transparent")
        self.table_header.pack(fill="x", padx=14, pady=(6, 0))
        headers = [
            "Selección", "Línea", "Modelo", "Dif.", "Prob.", "Cuota",
            "Impl.", "Ventaja", "EV", "Kelly", "",
        ]
        widths = [0, 44, 50, 44, 46, 62, 46, 50, 54, 44, 28]
        for col, (text, width) in enumerate(zip(headers, widths)):
            self.table_header.grid_columnconfigure(
                col, weight=1 if col == 0 else 0, minsize=width
            )
            ctk.CTkLabel(
                self.table_header, text=text, font=(FONT, 8, "bold"),
                text_color=MUTED_DARK, anchor="w" if col == 0 else "center",
            ).grid(row=0, column=col, sticky="ew", padx=1)

        self.market_container = ctk.CTkFrame(self.market_card, fg_color="transparent")
        self.market_container.pack(fill="x", padx=10, pady=(2, 4))
        ctk.CTkLabel(
            self.market_card,
            text="Dif. = línea de mercado − línea del modelo. Verde = margen a favor "
                 "de esa selección.",
            font=(FONT, 8), text_color=MUTED_DARK, anchor="w",
        ).pack(fill="x", padx=16, pady=(0, 10))

    # ==================================================================
    # RENDER PRINCIPAL
    # ==================================================================
    def show_empty(self, message: str) -> None:
        self.game = {}
        self.features = {}
        self.proj = {}
        self.probs = {}
        self.rows = []
        self.matchup_label.configure(text="Sin partido seleccionado")
        self.sub_label.configure(text=message)
        self.status_pill.configure(text="—", text_color=MUTED, fg_color=CARD_ALT)
        self.recalc_pill.pack_forget()
        self.center_main.configure(text="—", text_color=TEXT)
        self.center_caption.configure(text="", text_color=MUTED)
        self.center_sub.configure(text="")
        for side in ("away", "home"):
            tb = self.team_banners[side]
            tb["logo"].configure(image=None, text="—", fg_color="transparent")
            tb["name"].configure(text="—")
            tb["meta"].configure(text="")
            tb["form"].configure(text="")
        for tile in self.pred_tiles.values():
            tile["main"].configure(text="—", text_color=TEXT)
            tile["sub"].configure(text="")
            tile["prob"].configure(text="", text_color=TEXT_SOFT)
            tile["conf"].configure(text="—", text_color=MUTED)
        self.best_label.configure(text="Sin cuotas ingresadas")
        self.best_sub.configure(text="")
        self.best_ev.configure(text="—", text_color=MUTED)
        self.best_pill.configure(text="SIN CUOTA", text_color=MUTED)
        self.best_add.configure(state="disabled")
        self.ai_text.configure(text="")
        self.ai_status.configure(text="")
        self.ai_model_label.configure(text="")
        clear_children(self.compare_container)
        ctk.CTkLabel(
            self.compare_container,
            text="Selecciona un partido para comparar el modelo con el mercado.",
            font=(FONT, 9), text_color=MUTED_DARK, anchor="w",
        ).pack(fill="x", padx=4, pady=4)
        clear_children(self.stats_container)
        for side in ("away", "home"):
            clear_children(self.inj_columns[side]["list"])
            self.inj_columns[side]["logo"].configure(image=None, text="")
            self.inj_columns[side]["title"].configure(text="—")
            self.inj_columns[side]["total"].configure(text="")
        clear_children(self.market_container)
        self.market_widgets = []
        self.saved_label.configure(text="")

    def render(
        self,
        game: Dict[str, Any],
        features: Dict[str, Any],
        proj: Dict[str, Any],
        probs: Dict[str, Any],
        rows: List[Dict[str, Any]],
        odds: Dict[str, Dict[str, Any]],
        injuries: List[Dict[str, Any]],
        manual_out: Dict[str, set],
        manual_players: Dict[str, list],
        lines_override: Optional[Dict[str, float]],
        recalculated: bool,
        saved: bool = False,
    ) -> None:
        self.game = game or {}
        self.features = features or {}
        self.proj = proj or {}
        self.probs = probs or {}
        self.rows = rows or []
        self.odds = odds or {}
        self.manual_out = manual_out or {}
        self.manual_players = manual_players or {}
        self.lines_override = lines_override
        self.recalculated = recalculated
        self.injuries = injuries or []

        home = normalize_abbr(self.game.get("home_abbr"))
        away = normalize_abbr(self.game.get("away_abbr"))
        h = self.features.get("home") or {}
        a = self.features.get("away") or {}

        self.matchup_label.configure(text=f"{away} @ {home}")
        status = str(self.game.get("status") or "Scheduled")
        status_info = game_status_info(status)
        self.status_pill.configure(
            text=status_info["label"],
            text_color=status_info["color"],
            fg_color=status_info["bg"],
        )
        self.sub_label.configure(
            text=f"{self.game.get('game_date', '')} · "
                 f"{self.game.get('start_time') or 'hora por confirmar'} · "
                 f"{self.game.get('venue') or 'sede por confirmar'} · "
                 f"modelo v{self._version()}"
        )
        if self.recalculated:
            self.recalc_pill.pack(side="right")
        else:
            self.recalc_pill.pack_forget()

        self._render_banner(away, home, a, h)
        self._render_predictions(away, home, a, h)
        self._render_market_compare()
        self._render_stats(h, a, away, home)
        self._render_injuries(injuries, away, home, h, a)
        self._render_market_table(rows)
        self._sync_lines(probs)
        self.saved_label.configure(text="Proyección guardada" if saved else "")

    def update_dynamic(
        self, proj: Dict[str, Any], probs: Dict[str, Any],
        rows: List[Dict[str, Any]],
    ) -> None:
        """Actualiza predicciones/EV sin destruir las entradas de cuota."""
        self.proj = proj or {}
        self.probs = probs or {}
        self.rows = rows or []
        home = normalize_abbr(self.game.get("home_abbr"))
        away = normalize_abbr(self.game.get("away_abbr"))
        h = self.features.get("home") or {}
        a = self.features.get("away") or {}
        self._render_predictions(away, home, a, h)
        self._render_market_compare()
        self.update_market_values(self.rows)

    def _version(self) -> Any:
        try:
            return self.game.get("_model_version", 0)
        except Exception:
            return 0

    # ==================================================================
    # BANNER
    # ==================================================================
    def _render_banner(
        self, away: str, home: str, a: Dict[str, Any], h: Dict[str, Any]
    ) -> None:
        for side, abbr, feats in (("away", away, a), ("home", home, h)):
            tb = self.team_banners[side]
            full_name = team_name(abbr) or abbr
            wins = int(feats.get("wins") or 0)
            losses = int(feats.get("losses") or 0)
            gp = int(feats.get("gp") or (wins + losses))
            tb["name"].configure(text=full_name)
            tb["meta"].configure(text=f"{abbr} · {wins}-{losses} · {gp} PJ")

            impact = float(feats.get("inj_total") or 0.0)
            l10 = float(feats.get("l10_margin") or 0.0)
            l5 = float(feats.get("l5_margin") or 0.0)
            rest = feats.get("rest")
            b2b = int(feats.get("b2b") or 0)
            rest_txt = (
                "B2B" if b2b else
                (f"{rest} días descanso" if rest is not None else "descanso n/d")
            )
            tb["form"].configure(
                text=f"L10 {fmt(l10, 1, plus=True)} · L5 {fmt(l5, 1, plus=True)} · "
                     f"{rest_txt} · {traffic_for_impact(impact)} {fmt(impact, 1)} pts"
            )
            tb["form"].configure(text_color=traffic_color(impact))

            logo = team_logo_image(abbr, 52)
            tb["logo_image"] = logo
            try:
                if logo is not None:
                    tb["logo"].configure(
                        image=logo, text="", fg_color="transparent",
                        corner_radius=0,
                    )
                else:
                    tb["logo"].configure(
                        image=None, text=abbr, fg_color=CARD_ALT,
                        corner_radius=26, font=(FONT, 12, "bold"),
                        text_color=TEXT,
                    )
            except Exception:
                tb["logo"].configure(text=abbr, fg_color=CARD_ALT)

        status_info = game_status_info(self.game.get("status"))
        kind = status_info["kind"]
        proj = self.proj or {}
        if kind == "scheduled":
            time_text = str(self.game.get("start_time") or "HORA N/D")
            self.center_main.configure(
                text=time_text, text_color=TEXT, font=(FONT_MONO, 28, "bold")
            )
            self.center_caption.configure(
                text="HORA DEL PARTIDO", text_color=BLUE_STATUS
            )
            self.center_sub.configure(
                text=f"Proy. {away} {fmt(proj.get('away_pts'), 1)} - "
                     f"{fmt(proj.get('home_pts'), 1)} {home}"
            )
        else:
            hs = self.game.get("home_score")
            as_ = self.game.get("away_score")
            if hs is not None and as_ is not None:
                try:
                    real_margin = int(hs) - int(as_)
                    sub = (
                        f"Margen real {real_margin:+d} · "
                        f"Proy. {fmt(proj.get('exp_margin'), 1, plus=True)}"
                    )
                except (TypeError, ValueError):
                    sub = ""
                main = f"{as_} - {hs}"
            else:
                main = status_info["label"]
                sub = f"Proy. {away} {fmt(proj.get('away_pts'), 1)} - " \
                      f"{fmt(proj.get('home_pts'), 1)} {home}"
            self.center_main.configure(
                text=main, text_color=status_info["color"],
                font=(FONT_MONO, 26, "bold"),
            )
            self.center_caption.configure(
                text=status_info["label"], text_color=status_info["color"]
            )
            self.center_sub.configure(text=sub)

    # ==================================================================
    # PREDICCIONES CLARAS
    # ==================================================================
    def _render_predictions(
        self, away: str, home: str, a: Dict[str, Any], h: Dict[str, Any]
    ) -> None:
        proj = self.proj or {}
        probs = self.probs or {}
        rows = self.rows or []
        margin = float(proj.get("exp_margin") or 0.0)
        total = float(proj.get("exp_total") or 0.0)
        home_pts = float(proj.get("home_pts") or 0.0)
        away_pts = float(proj.get("away_pts") or 0.0)

        # 1) Ganador proyectado.
        p_home = float(probs.get("ml_home") or 0.5)
        p_away = float(probs.get("ml_away") or (1.0 - p_home))
        winner = home if p_home >= p_away else away
        p_win = max(p_home, p_away)
        winner_row = next(
            (r for r in rows
             if r.get("key") == f"ml:{'home' if winner == home else 'away'}"),
            None,
        )
        sub = team_name(winner) or winner
        if winner_row and winner_row.get("edge") is not None:
            sub += f" · ventaja {fmt_pct(winner_row.get('edge'))}"
        else:
            sub += f" · margen {fmt(margin, 1, plus=True)}"
        conf, conf_color = confidence_info(p_win)
        self._set_tile(
            "winner", f"{winner} {fmt_pct(p_win)}", sub,
            f"ML {fmt_pct(p_win)}", conf, conf_color,
        )

        # 2) Spread proyectado.
        model_spread_home = -margin
        if model_spread_home <= 0:
            spread_team, spread_line = home, model_spread_home
            spread_prob = probs.get("spread_home")
            spread_key = "spread:home"
        else:
            spread_team, spread_line = away, -model_spread_home
            spread_prob = probs.get("spread_away")
            spread_key = "spread:away"
        spread_row = next(
            (r for r in rows if r.get("key") == spread_key), None
        )
        spread_sub = f"Margen modelo {fmt(margin, 1, plus=True)}"
        market = (self.lines_override or {})
        if market.get("spread_home") is not None:
            ms = float(market["spread_home"])
            gap = (ms - model_spread_home) if spread_team == home else (
                model_spread_home - ms
            )
            spread_sub = (
                f"Mercado {fmt_line(ms)} · diferencia {fmt(gap, 1, plus=True)} pts"
            )
        if spread_row and spread_row.get("ev_pct") is not None:
            spread_sub += f" · EV {fmt(spread_row.get('ev_pct'), 1, plus=True, suffix='%')}"
        conf, conf_color = confidence_info(spread_prob)
        self._set_tile(
            "spread", f"{spread_team} {fmt_line(spread_line)}", spread_sub,
            f"Cubrir {fmt_pct(spread_prob)}", conf, conf_color,
        )

        # 3) Total proyectado.
        total_sub = (
            f"Over si línea < {fmt(total, 1)} · Under si > {fmt(total, 1)}"
        )
        total_prob = 0.5
        total_prob_text = "Línea modelo"
        if market.get("total") is not None:
            market_total = float(market["total"])
            gap = market_total - total
            lean = "Under" if gap > 0 else "Over"
            total_prob = probs.get("under" if lean == "Under" else "over")
            total_sub = (
                f"Mercado {fmt(market_total, 1)} · {lean} "
                f"{fmt_pct(total_prob)} · dif {fmt(gap, 1, plus=True)}"
            )
            total_prob_text = f"{lean} {fmt_pct(total_prob)}"
        conf, conf_color = confidence_info(total_prob)
        self._set_tile(
            "total", fmt(total, 1), total_sub, total_prob_text, conf, conf_color,
        )

        # 4) Team totals.
        tt_main = f"{home} {fmt(home_pts, 1)} · {away} {fmt(away_pts, 1)}"
        tt_sub = f"TT local {fmt(home_pts, 1)} · TT visitante {fmt(away_pts, 1)}"
        tt_prob_text = "Sin línea"
        tt_prob = 0.5
        if market.get("home_tt") is not None or market.get("away_tt") is not None:
            parts = []
            probs_used = []
            if market.get("home_tt") is not None:
                line_h = float(market["home_tt"])
                gap_h = line_h - home_pts
                lean_h = "Under" if gap_h > 0 else "Over"
                p_h = probs.get(
                    "home_tt_under" if lean_h == "Under" else "home_tt_over"
                )
                parts.append(f"Local {lean_h} {fmt_pct(p_h)}")
                probs_used.append(float(p_h or 0.5))
            if market.get("away_tt") is not None:
                line_a = float(market["away_tt"])
                gap_a = line_a - away_pts
                lean_a = "Under" if gap_a > 0 else "Over"
                p_a = probs.get(
                    "away_tt_under" if lean_a == "Under" else "away_tt_over"
                )
                parts.append(f"Visit. {lean_a} {fmt_pct(p_a)}")
                probs_used.append(float(p_a or 0.5))
            tt_sub = " · ".join(parts)
            tt_prob = sum(probs_used) / max(1, len(probs_used))
            tt_prob_text = "TT con línea"
        conf, conf_color = confidence_info(tt_prob)
        self._set_tile("tt", tt_main, tt_sub, tt_prob_text, conf, conf_color)

        self._render_best()

    def _set_tile(
        self, key: str, main: str, sub: str, prob: str,
        conf: str, conf_color: str,
    ) -> None:
        tile = self.pred_tiles.get(key)
        if not tile:
            return
        tile["main"].configure(text=main)
        tile["sub"].configure(text=sub)
        tile["prob"].configure(text=prob)
        tile["conf"].configure(text=conf, text_color=conf_color)

    def _render_best(self) -> None:
        best = best_value_row(self.rows)
        if best:
            self.best_label.configure(text=str(best.get("label") or best.get("key")))
            self.best_sub.configure(
                text=f"Prob. {fmt_pct(best.get('prob'))} · "
                     f"Cuota {fmt_odds(best.get('odds'))} · "
                     f"Ventaja {fmt_pct(best.get('edge'))}"
            )
            ev_pct = best.get("ev_pct")
            self.best_ev.configure(
                text=fmt(ev_pct, 1, plus=True, suffix="%"),
                text_color=ev_color(ev_pct, self.ev_threshold),
            )
            label, color = value_info(ev_pct, self.ev_threshold)
            self.best_pill.configure(text=label, text_color=color)
            try:
                self.best_add.configure(
                    state="normal",
                    command=lambda row=best: self.on_add_parlay(row),
                )
            except Exception:
                pass
        else:
            self.best_label.configure(text="Sin cuotas ingresadas")
            self.best_sub.configure(
                text="Añade cuotas en la tabla de mercados para calcular EV y "
                     "detectar la mayor ventaja."
            )
            self.best_ev.configure(text="—", text_color=MUTED)
            self.best_pill.configure(text="SIN CUOTA", text_color=MUTED)
            self.best_add.configure(state="disabled")

    # ==================================================================
    # COMPARATIVA MODELO VS MERCADO
    # ==================================================================
    def _render_market_compare(self) -> None:
        clear_children(self.compare_container)
        comparison = market_comparison(
            self.proj, self.probs, self.rows, self.lines_override
        )
        items = comparison.get("items") or []
        if not items:
            ctk.CTkLabel(
                self.compare_container,
                text="Ingresa líneas o cuotas en la tabla de mercados para ver "
                     "la diferencia exacta entre modelo y mercado.",
                font=(FONT, 9), text_color=MUTED_DARK, anchor="w",
                wraplength=580, justify="left",
            ).pack(fill="x", padx=6, pady=6)
            return

        for item in items:
            frame = ctk.CTkFrame(
                self.compare_container, fg_color=CARD_ALT, corner_radius=9,
                border_width=0,
            )
            frame.pack(fill="x", pady=2)

            top = ctk.CTkFrame(frame, fg_color="transparent")
            top.pack(fill="x", padx=10, pady=(6, 0))
            title = ctk.CTkLabel(
                top,
                text=f"{item.get('title')} · {item.get('side_label')}",
                font=(FONT, 10, "bold"), text_color=TEXT, anchor="w",
            )
            title.pack(side="left")
            label, color = self._compare_value(item)
            badge = pill(top, label, color, BG_SOFT)
            badge.pack(side="right")

            gap = item.get("gap")
            if gap is not None:
                first = (
                    f"Modelo {fmt_line(item.get('model_line'))} · "
                    f"Mercado {fmt_line(item.get('market_line'))} · "
                    f"Diferencia {fmt(gap, 1, plus=True)} pts"
                )
            else:
                first = (
                    f"Modelo {fmt_pct(item.get('prob'))} · "
                    f"Implícita {fmt_pct(item.get('implied'))} · "
                    f"Ventaja {fmt_pct(item.get('edge'))}"
                )
            ctk.CTkLabel(
                frame, text=first, font=(FONT, 9), text_color=TEXT_SOFT,
                anchor="w",
            ).pack(fill="x", padx=10)

            second = (
                f"Prob. {fmt_pct(item.get('prob'))} · "
                f"Implícita {fmt_pct(item.get('implied'))} · "
                f"EV {fmt(item.get('ev_pct'), 1, plus=True, suffix='%')}"
            )
            if item.get("odds"):
                second += f" · Cuota {fmt_odds(item.get('odds'))}"
            row = ctk.CTkFrame(frame, fg_color="transparent")
            row.pack(fill="x", padx=10, pady=(0, 6))
            ctk.CTkLabel(
                row, text=second, font=(FONT, 9), text_color=MUTED, anchor="w"
            ).pack(side="left")
            if item.get("odds"):
                ctk.CTkButton(
                    row, text="+ parley", width=58, height=20, corner_radius=5,
                    fg_color="transparent", border_width=1, border_color=BORDER,
                    hover_color=ACCENT, text_color=TEXT_SOFT, font=(FONT, 8),
                    command=lambda key=item.get("key"): self._add_row_to_parlay(key),
                ).pack(side="right")

    def _compare_value(self, item: Dict[str, Any]) -> tuple:
        ev_pct = item.get("ev_pct")
        if ev_pct is not None:
            return value_info(ev_pct, self.ev_threshold)
        gap = item.get("gap")
        if gap is None:
            return "SIN CUOTA", MUTED
        if gap > 1e-9:
            return "VALOR", GREEN
        if gap < -1e-9:
            return "SIN VALOR", RED
        return "NEUTRO", YELLOW

    def _add_row_to_parlay(self, key: Optional[str]) -> None:
        row = next((r for r in self.rows if r.get("key") == key), None)
        if not row:
            self.on_toast("No se encontró esa selección.")
            return
        self.on_add_parlay(row)

    # ==================================================================
    # ESTADISTICAS
    # ==================================================================
    def _render_stats(
        self, h: Dict[str, Any], a: Dict[str, Any], away: str, home: str
    ) -> None:
        clear_children(self.stats_container)
        grid = ctk.CTkFrame(self.stats_container, fg_color="transparent")
        grid.pack(fill="x")
        grid.grid_columnconfigure(0, weight=1, minsize=70)
        grid.grid_columnconfigure(1, weight=2, minsize=150)
        grid.grid_columnconfigure(2, weight=1, minsize=70)

        header = ctk.CTkFrame(grid, fg_color="transparent")
        header.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(2, 5))
        header.grid_columnconfigure(0, weight=1)
        header.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            header, text=away, font=(FONT, 11, "bold"), text_color=MUTED
        ).grid(row=0, column=0, sticky="w", padx=10)
        ctk.CTkLabel(
            header, text=home, font=(FONT, 11, "bold"), text_color=MUTED
        ).grid(row=0, column=1, sticky="e", padx=10)

        specs = [
            ("ORtg", "ortg", 1, True),
            ("DRtg", "drtg", 1, False),
            ("Pace", "pace", 1, True),
            ("eFG%", "efg_pct", 1, True),
            ("TOV%", "tov_pct", 1, False),
            ("ORB%", "orb_pct", 1, True),
            ("FT rate", "ft_rate", 1, True),
            ("L10 margen", "l10_margin", 1, True),
            ("L5 margen", "l5_margin", 1, True),
        ]
        for idx, (label, key, decimals, higher_better) in enumerate(specs, start=1):
            av = float(a.get(key) or 0.0)
            hv = float(h.get(key) or 0.0)
            row = ctk.CTkFrame(
                grid, fg_color=CARD_ALT if idx % 2 == 0 else "transparent",
                corner_radius=6,
            )
            row.grid(row=idx, column=0, columnspan=3, sticky="ew", pady=2)
            row.grid_columnconfigure(0, weight=1, minsize=70)
            row.grid_columnconfigure(1, weight=2, minsize=150)
            row.grid_columnconfigure(2, weight=1, minsize=70)
            a_better = av >= hv if higher_better else av <= hv
            h_better = hv >= av if higher_better else hv <= av
            ctk.CTkLabel(
                row, text=fmt(av, decimals), font=(FONT_MONO, 10, "bold"),
                text_color=GREEN if a_better and av != hv else TEXT_SOFT,
                anchor="w", width=70,
            ).grid(row=0, column=0, sticky="w", padx=10, pady=4)
            ctk.CTkLabel(
                row, text=label, font=(FONT, 9), text_color=MUTED, anchor="center"
            ).grid(row=0, column=1, sticky="ew")
            ctk.CTkLabel(
                row, text=fmt(hv, decimals), font=(FONT_MONO, 10, "bold"),
                text_color=GREEN if h_better and hv != av else TEXT_SOFT,
                anchor="e", width=70,
            ).grid(row=0, column=2, sticky="e", padx=10, pady=4)

    # ==================================================================
    # LESIONES
    # ==================================================================
    def _render_injuries(
        self, injuries: List[Dict[str, Any]], away: str, home: str,
        h: Dict[str, Any], a: Dict[str, Any],
    ) -> None:
        self.inj_caption.configure(
            text="Activa/desactiva una baja o ajusta su impacto antes del parley"
        )
        for side, abbr, feats in (("away", away, a), ("home", home, h)):
            col = self.inj_columns[side]
            col["title"].configure(text=f"{abbr} · {team_name(abbr)}")
            impact = float(feats.get("inj_total") or 0.0)
            manual_set = {n.lower() for n in self.manual_out.get(abbr, set())}
            records = [
                i for i in (injuries or [])
                if normalize_abbr(i.get("team_abbr")) == abbr
            ]
            records.sort(
                key=lambda x: float(x.get("impact_pts") or 0.0), reverse=True
            )
            shown_names = set()
            manual_count = len(self.manual_players.get(abbr, []))
            total_count = max(len(records), manual_count)
            col["total"].configure(
                text=f"{traffic_for_impact(impact)} {total_count} bajas · "
                     f"impacto aplicado {fmt(impact, 1)} pts",
                text_color=traffic_color(impact),
            )
            logo = team_logo_image(abbr, 20)
            try:
                if logo is not None:
                    col["logo"].configure(image=logo, text="")
                else:
                    col["logo"].configure(image=None, text=abbr)
            except Exception:
                col["logo"].configure(text=abbr)

            clear_children(col["list"])
            shown = 0
            for rec in records[:10]:
                self._injury_row(col["list"], abbr, rec, manual_set)
                shown += 1
                shown_names.add((rec.get("player_name") or "").strip().lower())
            for p in self.manual_players.get(abbr, []):
                name = (p.get("player_name") or "").strip()
                if not name or name.lower() in shown_names:
                    continue
                self._injury_row(
                    col["list"], abbr,
                    {
                        "player_name": name, "status": "out",
                        "impact_pts": p.get("impact_pts") or 0.0,
                        "is_key_player": 1, "manual": 1,
                        "source": "manual", "is_change": 0,
                    },
                    manual_set,
                )
                shown += 1
                shown_names.add(name.lower())
            if shown == 0:
                ctk.CTkLabel(
                    col["list"], text="Sin bajas reportadas", font=(FONT, 9),
                    text_color=MUTED_DARK, anchor="w",
                ).pack(fill="x", pady=2)

    def _injury_row(
        self, parent: Any, abbr: str, rec: Dict[str, Any], manual_set: set
    ) -> None:
        name = (rec.get("player_name") or "").strip()
        status = str(rec.get("status") or "out").lower()
        impact = float(rec.get("impact_pts") or 0.0)
        is_manual = name.lower() in manual_set or bool(rec.get("manual"))
        row = ctk.CTkFrame(
            parent, fg_color=RED_DARK if is_manual else CARD_ALT,
            corner_radius=6, border_width=0,
        )
        row.pack(fill="x", pady=2)
        status_lbl = ctk.CTkLabel(
            row, text=status_short(status), font=(FONT, 8, "bold"),
            text_color=status_color(status), width=40,
        )
        status_lbl.pack(side="left", padx=(6, 3), pady=3)
        name_lbl = ctk.CTkLabel(
            row, text=name, font=(FONT, 9, "bold" if is_manual else "normal"),
            text_color=TEXT if is_manual else TEXT_SOFT, anchor="w",
        )
        name_lbl.pack(side="left", fill="x", expand=True)
        tag_text = "MANUAL" if is_manual else (
            "CAMBIO" if rec.get("is_change") else "AUTO"
        )
        tag_color = RED if is_manual else (
            YELLOW if rec.get("is_change") else MUTED_DARK
        )
        ctk.CTkLabel(
            row, text=tag_text, font=(FONT, 7, "bold"), text_color=tag_color
        ).pack(side="left", padx=2)
        ctk.CTkLabel(
            row, text=f"{fmt(impact, 1)} pts", font=(FONT_MONO, 8),
            text_color=traffic_color(impact), width=46,
        ).pack(side="left", padx=1)
        ctk.CTkButton(
            row, text="✎", width=20, height=20, corner_radius=5,
            fg_color="transparent", hover_color=ACCENT, text_color=MUTED,
            font=(FONT, 9, "bold"),
            command=lambda n=name, i=impact: self._edit_injury(abbr, n, i),
        ).pack(side="right", padx=(1, 4))
        var = ctk.BooleanVar(value=is_manual)
        sw = ctk.CTkSwitch(
            row, text="", width=32, variable=var, onvalue=True, offvalue=False,
            progress_color=RED, button_color=TEXT, button_hover_color=TEXT,
            command=lambda n=name, v=var: self.on_manual_toggle(abbr, n, bool(v.get())),
        )
        sw.pack(side="right", padx=(1, 2))

    # ==================================================================
    # TABLA DE MERCADOS
    # ==================================================================
    def _render_market_table(self, rows: List[Dict[str, Any]]) -> None:
        clear_children(self.market_container)
        self.market_widgets = []
        group_titles = {
            "ml": "MONEYLINE",
            "spread": "SPREAD",
            "total": "TOTAL DEL PARTIDO",
            "tt_home": "TEAM TOTAL LOCAL",
            "tt_away": "TEAM TOTAL VISITANTE",
        }
        last_market = None
        for idx, row in enumerate(rows):
            market = str(row.get("market") or "")
            if market != last_market:
                last_market = market
                ctk.CTkLabel(
                    self.market_container, text=group_titles.get(market, market.upper()),
                    font=(FONT, 8, "bold"), text_color=MUTED_DARK, anchor="w",
                ).pack(fill="x", padx=6, pady=(5, 1))
            frame = ctk.CTkFrame(
                self.market_container,
                fg_color=CARD_ALT if idx % 2 == 0 else "transparent",
                corner_radius=6, border_width=0,
            )
            frame.pack(fill="x", pady=1)
            widths = [0, 44, 50, 44, 46, 62, 46, 50, 54, 44, 28]
            for col, width in enumerate(widths):
                frame.grid_columnconfigure(
                    col, weight=1 if col == 0 else 0, minsize=width
                )

            label = ctk.CTkLabel(
                frame, text=row.get("label") or row.get("key"), font=(FONT, 10),
                text_color=TEXT, anchor="w",
            )
            label.grid(row=0, column=0, sticky="ew", padx=(8, 2), pady=4)
            line_lbl = ctk.CTkLabel(
                frame, text=fmt_line(row.get("line")), font=(FONT_MONO, 9),
                text_color=MUTED, anchor="center",
            )
            line_lbl.grid(row=0, column=1, sticky="ew")
            model_lbl = ctk.CTkLabel(
                frame, text=self._model_text(row), font=(FONT_MONO, 9),
                text_color=TEXT_SOFT, anchor="center",
            )
            model_lbl.grid(row=0, column=2, sticky="ew")
            gap = self._row_gap(row)
            diff_lbl = ctk.CTkLabel(
                frame,
                text="—" if gap is None else fmt(gap, 1, plus=True),
                font=(FONT_MONO, 9, "bold"),
                text_color=self._gap_color(row, gap), anchor="center",
            )
            diff_lbl.grid(row=0, column=3, sticky="ew")
            prob_lbl = ctk.CTkLabel(
                frame, text=fmt_pct(row.get("prob")), font=(FONT_MONO, 9, "bold"),
                text_color=prob_color(row.get("prob")), anchor="center",
            )
            prob_lbl.grid(row=0, column=4, sticky="ew")

            key = row.get("key") or ""
            current = (self.odds.get(key) or {})
            entry = ctk.CTkEntry(
                frame, width=58, height=25, fg_color=PANEL, border_color=BORDER,
                text_color=TEXT, font=(FONT_MONO, 9), justify="center",
                placeholder_text="1.91",
            )
            raw = current.get("odds_input") or ""
            if raw:
                entry.insert(0, raw)
            entry.grid(row=0, column=5, sticky="ew", padx=2)
            entry.bind(
                "<Return>",
                lambda e, k=key, en=entry, r=row: self._commit_odds(k, en, r),
            )
            entry.bind(
                "<FocusOut>",
                lambda e, k=key, en=entry, r=row: self._commit_odds(k, en, r),
            )

            implied_lbl = ctk.CTkLabel(
                frame, text=fmt_pct(row.get("implied")), font=(FONT_MONO, 9),
                text_color=MUTED, anchor="center",
            )
            implied_lbl.grid(row=0, column=6, sticky="ew")
            edge_lbl = ctk.CTkLabel(
                frame, text=fmt_pct(row.get("edge")), font=(FONT_MONO, 9),
                text_color=edge_color(row.get("edge")), anchor="center",
            )
            edge_lbl.grid(row=0, column=7, sticky="ew")
            ev_lbl = ctk.CTkLabel(
                frame, text=fmt(row.get("ev_pct"), 1, plus=True, suffix="%"),
                font=(FONT_MONO, 9, "bold"),
                text_color=ev_color(row.get("ev_pct"), self.ev_threshold),
                anchor="center",
            )
            ev_lbl.grid(row=0, column=8, sticky="ew")
            kelly = row.get("kelly")
            kelly_lbl = ctk.CTkLabel(
                frame,
                text=EMPTY if kelly is None else fmt(float(kelly) * 100, 1, suffix="%"),
                font=(FONT_MONO, 9),
                text_color=TEXT_SOFT if (kelly or 0) > 0 else MUTED,
                anchor="center",
            )
            kelly_lbl.grid(row=0, column=9, sticky="ew")
            add_btn = ctk.CTkButton(
                frame, text="+", width=24, height=23, corner_radius=6,
                fg_color="transparent", border_width=1, border_color=BORDER,
                hover_color=ACCENT, text_color=TEXT_SOFT,
                font=(FONT, 11, "bold"),
                command=lambda r=row: self.on_add_parlay(r),
            )
            add_btn.grid(row=0, column=10, padx=(2, 3))

            self.market_widgets.append(
                {
                    "key": key, "frame": frame, "label": label, "line": line_lbl,
                    "model": model_lbl, "diff": diff_lbl, "prob": prob_lbl,
                    "entry": entry, "implied": implied_lbl, "edge": edge_lbl,
                    "ev": ev_lbl, "kelly": kelly_lbl,
                }
            )

    def _model_text(self, row: Dict[str, Any]) -> str:
        key = str(row.get("key") or "")
        proj = self.proj or {}
        margin = float(proj.get("exp_margin") or 0.0)
        if key.startswith("ml:"):
            return fmt_pct(row.get("prob"))
        if key == "spread:home":
            return fmt_line(-margin)
        if key == "spread:away":
            return fmt_line(margin)
        if key.startswith("total:"):
            return fmt(proj.get("exp_total"), 1)
        if key.startswith("tt_home:"):
            return fmt(proj.get("home_pts"), 1)
        if key.startswith("tt_away:"):
            return fmt(proj.get("away_pts"), 1)
        return EMPTY

    def _row_gap(self, row: Dict[str, Any]) -> Optional[float]:
        line = row.get("line")
        if line is None:
            return None
        key = str(row.get("key") or "")
        if key.startswith("ml:"):
            return None
        try:
            market_line = float(line)
        except (TypeError, ValueError):
            return None
        proj = self.proj or {}
        margin = float(proj.get("exp_margin") or 0.0)
        total = float(proj.get("exp_total") or 0.0)
        home_pts = float(proj.get("home_pts") or 0.0)
        away_pts = float(proj.get("away_pts") or 0.0)
        if key == "spread:home":
            model_line = -margin
        elif key == "spread:away":
            model_line = margin
        elif key.startswith("total:"):
            model_line = total
        elif key.startswith("tt_home:"):
            model_line = home_pts
        elif key.startswith("tt_away:"):
            model_line = away_pts
        else:
            return None
        return round(market_line - model_line, 2)

    def _gap_color(self, row: Dict[str, Any], gap: Optional[float]) -> str:
        if gap is None:
            return MUTED
        if abs(gap) < 1e-9:
            return YELLOW
        key = str(row.get("key") or "")
        if key == "spread:home":
            good = gap > 0
        elif key == "spread:away":
            good = gap < 0
        elif key.startswith("total:"):
            good = gap < 0 if key.endswith("over") else gap > 0
        elif key.startswith("tt_"):
            good = gap < 0 if key.endswith("over") else gap > 0
        else:
            good = False
        return GREEN if good else RED

    def update_market_values(self, rows: List[Dict[str, Any]]) -> None:
        """Actualiza textos sin destruir las entradas de cuota."""
        self.rows = rows or []
        by_key = {r.get("key"): r for r in self.rows}
        for widgets in self.market_widgets:
            row = by_key.get(widgets["key"])
            if not row:
                continue
            widgets["label"].configure(text=row.get("label") or row.get("key"))
            widgets["line"].configure(text=fmt_line(row.get("line")))
            widgets["model"].configure(text=self._model_text(row))
            gap = self._row_gap(row)
            widgets["diff"].configure(
                text="—" if gap is None else fmt(gap, 1, plus=True),
                text_color=self._gap_color(row, gap),
            )
            widgets["prob"].configure(
                text=fmt_pct(row.get("prob")), text_color=prob_color(row.get("prob"))
            )
            widgets["implied"].configure(text=fmt_pct(row.get("implied")))
            widgets["edge"].configure(
                text=fmt_pct(row.get("edge")), text_color=edge_color(row.get("edge"))
            )
            widgets["ev"].configure(
                text=fmt(row.get("ev_pct"), 1, plus=True, suffix="%"),
                text_color=ev_color(row.get("ev_pct"), self.ev_threshold),
            )
            kelly = row.get("kelly")
            widgets["kelly"].configure(
                text=EMPTY if kelly is None else fmt(float(kelly) * 100, 1, suffix="%")
            )

    def _sync_lines(self, probs: Dict[str, Any]) -> None:
        lines = probs.get("lines") or {}
        values = {
            "spread_home": lines.get("spread_home"),
            "total": lines.get("total"),
            "home_tt": lines.get("home_tt"),
            "away_tt": lines.get("away_tt"),
        }
        focused = self.focus_get()
        for key, entry in self.line_entries.items():
            if focused is entry:
                continue
            value = values.get(key)
            if value is None:
                text = ""
            elif key in ("total", "home_tt", "away_tt"):
                text = f"{float(value):g}"
            else:
                text = fmt_line(value)
            if self.line_vars[key].get() != text:
                self.line_vars[key].set(text)

    # ==================================================================
    # ACCIONES
    # ==================================================================
    def _commit_odds(self, key: str, entry: Any, row: Dict[str, Any]) -> None:
        raw = (entry.get() or "").strip()
        dec, normalized = parse_odds(raw)
        if raw and dec is None:
            entry.configure(border_color=RED)
            self.on_toast(
                "Cuota inválida. Usa decimal (1.91) o americana (-110 / +105)."
            )
            return
        entry.configure(border_color=BORDER)
        if raw:
            dec = float(dec)
        self.odds[key] = {
            "odds": dec, "odds_input": raw or normalized,
            "line": row.get("line"),
        }
        self.on_odds_change(
            key, row.get("market") or "", row.get("selection") or "",
            row.get("line"), dec, raw or normalized,
        )

    def _apply_lines(self) -> None:
        parsed: Dict[str, float] = {}
        for key, var in self.line_vars.items():
            raw = (var.get() or "").strip().replace(",", ".")
            if not raw:
                continue
            try:
                parsed[key] = float(raw)
            except ValueError:
                self.on_toast(f"Línea inválida en {key}. Usa un número.")
                return
        if not parsed:
            self.on_toast("Escribe al menos una línea.")
            return
        self.on_lines_change(parsed)
        self.on_toast("Líneas aplicadas. Comparativa y probabilidades recalculadas.")

    def _reset_lines(self) -> None:
        self.on_lines_change(None)
        self.on_toast("Líneas automáticas restauradas.")

    def _save(self) -> None:
        self.on_save_prediction()

    def _build_analysis_dict(self) -> Dict[str, Any]:
        """Construye el diccionario de análisis a partir del estado del panel
        para pasarlo al explicador IA con datos reales (no vacíos)."""
        market_lines: Dict[str, Any] = {}
        for row in self.rows or []:
            key = row.get("key")
            if key and row.get("line") is not None:
                market_lines[key] = {
                    "line": row.get("line"),
                    "odds": row.get("odds"),
                    "odds_input": row.get("odds_input") or "",
                    "source": row.get("source") or "manual",
                    "bookmaker": row.get("bookmaker") or "Manual",
                }
        return {
            "features": self.features or {},
            "projection": self.proj or {},
            "probabilities": self.probs or {},
            "markets": self.rows or [],
            "market_lines": market_lines,
            "injuries": self.injuries or [],
            "picks": [],
        }

    def _explain_with_ai(self) -> None:
        if not self.game:
            self.on_toast("Selecciona un partido primero.")
            return
        pick_key = None
        best = best_value_row(self.rows)
        if best:
            pick_key = best.get("key")
        self.ai_btn.configure(state="disabled", text="Consultando IA…")
        self.ai_status.configure(text="generando…", text_color=YELLOW)
        analysis = self._build_analysis_dict()
        threading.Thread(
            target=self._explain_worker, args=(dict(self.game), analysis, pick_key), daemon=True
        ).start()

    def _explain_worker(self, game: Dict[str, Any], analysis: Dict[str, Any], pick_key: Optional[str]) -> None:
        try:
            from analytics_service import explain_pick_value

            result = explain_pick_value(game, analysis, pick_key)
        except Exception as exc:  # pragma: no cover - defensivo
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "model": ""}
        try:
            self.after(0, lambda: self._render_ai_result(result))
        except Exception:
            pass

    def _render_ai_result(self, result: Dict[str, Any]) -> None:
        self.ai_btn.configure(state="normal", text="Explicar valor con IA")
        if result.get("ok"):
            self.ai_text.configure(text=str(result.get("text") or ""))
            self.ai_status.configure(text="explicación generada", text_color=GREEN)
            self.ai_model_label.configure(
                text=str(result.get("model") or "IA local")
            )
        else:
            self.ai_text.configure(text="")
            self.ai_status.configure(
                text=str(result.get("error") or "No se pudo generar la explicación."),
                text_color=RED,
            )

    def _open_manual(self, side: str) -> None:
        home = normalize_abbr(self.game.get("home_abbr"))
        away = normalize_abbr(self.game.get("away_abbr"))
        if not home or not away:
            self.on_toast("Selecciona un partido primero.")
            return
        team = home if side == "home" else away
        ManualPlayerDialog(
            self.winfo_toplevel(), home, away, self.on_manual_add,
            initial_team=team,
        )

    def _edit_injury(self, abbr: str, name: str, impact: float) -> None:
        home = normalize_abbr(self.game.get("home_abbr"))
        away = normalize_abbr(self.game.get("away_abbr"))
        if not home or not away:
            self.on_toast("Selecciona un partido primero.")
            return
        ManualPlayerDialog(
            self.winfo_toplevel(), home, away, self.on_manual_add,
            initial_team=abbr, initial_name=name, initial_impact=impact,
            title="Ajustar impacto de baja", submit_label="Guardar ajuste",
        )

    def set_saved(self, saved: bool) -> None:
        self.saved_label.configure(text="Proyección guardada" if saved else "")
