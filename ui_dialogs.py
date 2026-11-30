# -*- coding: utf-8 -*-
"""
ui_dialogs.py
=============
Ventanas modales: ajustes de la aplicacion y alta manual de bajas.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

import customtkinter as ctk

from config import DEFAULT_SETTINGS, Settings, team_name
from ui_theme import (
    ACCENT,
    ACCENT_HOVER,
    BG_SOFT,
    BORDER,
    CARD,
    CARD_ALT,
    FONT,
    GREEN,
    MUTED,
    PANEL,
    RED,
    TEXT,
    TEXT_SOFT,
    card,
)


def _center(window: ctk.CTkToplevel, parent: Any, width: int, height: int) -> None:
    try:
        parent.update_idletasks()
        x = parent.winfo_rootx() + max(0, (parent.winfo_width() - width) // 2)
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - height) // 2)
        window.geometry(f"{width}x{height}+{x}+{y}")
    except Exception:
        window.geometry(f"{width}x{height}")


class BaseDialog(ctk.CTkToplevel):
    def __init__(self, parent: Any, title: str, width: int = 560, height: int = 620):
        super().__init__(parent)
        self.parent = parent
        self.title(title)
        self.configure(fg_color=BG_SOFT)
        self.resizable(False, False)
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        _center(self, parent, width, height)
        self.after(80, self._grab)

    def _grab(self) -> None:
        try:
            self.grab_set()
            self.focus_force()
        except Exception:
            pass


def _field_label(parent: Any, text: str, hint: str = "") -> ctk.CTkLabel:
    frame = ctk.CTkFrame(parent, fg_color="transparent")
    ctk.CTkLabel(frame, text=text, font=(FONT, 12, "bold"), text_color=TEXT_SOFT, anchor="w").pack(anchor="w")
    if hint:
        ctk.CTkLabel(frame, text=hint, font=(FONT, 10), text_color=MUTED, anchor="w").pack(anchor="w")
    return frame  # type: ignore[return-value]


class SettingsDialog(BaseDialog):
    """Edicion de ajustes persistentes (settings.json / .env)."""

    def __init__(self, parent: Any, settings: Settings, on_save: Optional[Callable[[], None]] = None):
        super().__init__(parent, "Ajustes", width=600, height=700)
        self.settings = settings
        self.on_save = on_save
        self.vars: Dict[str, Any] = {}
        self._build()

    def _entry_row(self, parent: Any, key: str, label: str, hint: str = "",
                   show: Optional[str] = None) -> None:
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        frame.pack(fill="x", pady=(6, 0))
        ctk.CTkLabel(frame, text=label, font=(FONT, 12, "bold"), text_color=TEXT_SOFT,
                     anchor="w", width=190).pack(side="left")
        value = self.settings.get(key, DEFAULT_SETTINGS.get(key, ""))
        var = ctk.StringVar(value="" if value is None else str(value))
        entry = ctk.CTkEntry(
            frame, textvariable=var, height=30, fg_color=PANEL, border_color=BORDER,
            text_color=TEXT, show=show or "",
        )
        entry.pack(side="left", fill="x", expand=True, padx=(8, 0))
        self.vars[key] = var
        if hint:
            ctk.CTkLabel(parent, text=hint, font=(FONT, 10), text_color=MUTED,
                         anchor="w").pack(fill="x", padx=(198, 0))

    def _option_row(self, parent: Any, key: str, label: str, values: list,
                    hint: str = "") -> None:
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        frame.pack(fill="x", pady=(6, 0))
        ctk.CTkLabel(frame, text=label, font=(FONT, 12, "bold"), text_color=TEXT_SOFT,
                     anchor="w", width=190).pack(side="left")
        var = ctk.StringVar(value=str(self.settings.get(key, values[0])))
        menu = ctk.CTkOptionMenu(
            frame, values=values, variable=var, width=200, height=30,
            fg_color=CARD_ALT, button_color=ACCENT, button_hover_color=ACCENT_HOVER,
            text_color=TEXT, dropdown_fg_color=CARD, dropdown_text_color=TEXT,
            font=(FONT, 12),
        )
        menu.pack(side="left", padx=(8, 0))
        self.vars[key] = var
        if hint:
            ctk.CTkLabel(parent, text=hint, font=(FONT, 10), text_color=MUTED,
                         anchor="w").pack(fill="x", padx=(198, 0))

    def _switch_row(self, parent: Any, key: str, label: str, hint: str = "") -> None:
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        frame.pack(fill="x", pady=(8, 0))
        var = ctk.BooleanVar(value=bool(self.settings.get(key, False)))
        switch = ctk.CTkSwitch(
            frame, text=label, variable=var, onvalue=True, offvalue=False,
            font=(FONT, 12, "bold"), text_color=TEXT_SOFT,
            progress_color=GREEN, button_color=TEXT, button_hover_color=TEXT,
        )
        switch.pack(side="left")
        self.vars[key] = var
        if hint:
            ctk.CTkLabel(parent, text=hint, font=(FONT, 10), text_color=MUTED,
                         anchor="w").pack(fill="x", padx=(4, 0))

    def _build(self) -> None:
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=22, pady=(18, 6))
        ctk.CTkLabel(header, text="Ajustes", font=(FONT, 22, "bold"), text_color=TEXT).pack(anchor="w")
        ctk.CTkLabel(
            header,
            text="Todo es opcional: la app funciona sin claves API.",
            font=(FONT, 11), text_color=MUTED,
        ).pack(anchor="w")

        body = ctk.CTkScrollableFrame(self, fg_color="transparent", width=550)
        body.pack(fill="both", expand=True, padx=16, pady=(4, 0))

        sources = card(body)
        sources.pack(fill="x", pady=(0, 10))
        ctk.CTkLabel(sources, text="Fuentes de datos", font=(FONT, 14, "bold"),
                     text_color=TEXT).pack(anchor="w", padx=14, pady=(12, 2))
        inner = ctk.CTkFrame(sources, fg_color="transparent")
        inner.pack(fill="x", padx=14, pady=(0, 12))
        self._option_row(
            inner, "data_source", "Fuente de partidos", ["auto", "nba_api", "espn"],
            "auto intenta stats.nba.com y cae a ESPN si no responde.",
        )
        self._option_row(
            inner, "injury_source", "Fuente de lesiones", ["auto", "espn", "official_pdf"],
            "auto usa nbainjuries/ESPN y por ultimo el PDF oficial de la NBA.",
        )
        self._entry_row(inner, "balldontlie_api_key", "BALLDONTLIE key", "Opcional (balldontlie.io).")
        self._entry_row(inner, "odds_api_key", "The Odds API key", "Opcional: cuotas automaticas.", show="•")

        net = card(body)
        net.pack(fill="x", pady=(0, 10))
        ctk.CTkLabel(net, text="Red y cache", font=(FONT, 14, "bold"),
                     text_color=TEXT).pack(anchor="w", padx=14, pady=(12, 2))
        inner2 = ctk.CTkFrame(net, fg_color="transparent")
        inner2.pack(fill="x", padx=14, pady=(0, 12))
        self._entry_row(inner2, "request_timeout", "Timeout (segundos)")
        self._entry_row(inner2, "max_retries", "Reintentos")
        self._entry_row(inner2, "min_seconds_between_calls", "Pausa entre llamadas (s)")
        self._entry_row(
            inner2, "odds_refresh_seconds", "Actualizar cuotas (s)",
            "Frecuencia base; cerca del inicio se aplica la frecuencia rápida.",
        )
        self._entry_row(
            inner2, "odds_live_refresh_seconds", "Cuotas cerca del juego (s)",
            "La API puede tener retraso y consume créditos según sus mercados.",
        )
        self._entry_row(
            inner2, "odds_live_window_minutes", "Ventana rápida (min)",
            "Minutos antes y después del inicio para actualizar más seguido.",
        )
        self._entry_row(inner2, "cache_ttl_stats", "Cache estadisticas (s)")
        self._entry_row(inner2, "cache_ttl_games", "Cache partidos (s)")
        self._entry_row(inner2, "cache_ttl_injuries", "Cache lesiones (s)")

        model = card(body)
        model.pack(fill="x", pady=(0, 10))
        ctk.CTkLabel(model, text="Modelo y apuestas", font=(FONT, 14, "bold"),
                     text_color=TEXT).pack(anchor="w", padx=14, pady=(12, 2))
        inner3 = ctk.CTkFrame(model, fg_color="transparent")
        inner3.pack(fill="x", padx=14, pady=(0, 12))
        self._entry_row(inner3, "show_ev_threshold", "Umbral EV (%)",
                        "Verde cuando el EV supera este valor.")
        self._entry_row(inner3, "default_stake", "Stake por defecto")
        self._switch_row(inner3, "auto_close_on_start", "Actualizar y cerrar jornada al iniciar")
        self._switch_row(inner3, "auto_calibrate_after_close", "Calibrar automaticamente tras cerrar")

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=22, pady=14)
        ctk.CTkButton(
            footer, text="Cancelar", width=120, height=36, fg_color=CARD_ALT,
            hover_color=BORDER, text_color=TEXT_SOFT, command=self.destroy,
        ).pack(side="right", padx=(8, 0))
        ctk.CTkButton(
            footer, text="Guardar ajustes", width=150, height=36, fg_color=ACCENT,
            hover_color=ACCENT_HOVER, text_color="#ffffff", font=(FONT, 12, "bold"),
            command=self._save,
        ).pack(side="right")

    def _save(self) -> None:
        int_keys = {
            "max_retries", "cache_ttl_stats", "cache_ttl_games",
            "cache_ttl_injuries", "odds_refresh_seconds",
            "odds_live_refresh_seconds", "odds_live_window_minutes",
        }
        float_keys = {"request_timeout", "min_seconds_between_calls", "show_ev_threshold", "default_stake"}
        updates: Dict[str, Any] = {}
        for key, var in self.vars.items():
            try:
                value = var.get()
            except Exception:
                continue
            if key in int_keys:
                try:
                    value = int(float(value))
                except (TypeError, ValueError):
                    continue
            elif key in float_keys:
                try:
                    value = float(value)
                except (TypeError, ValueError):
                    continue
            updates[key] = value
        self.settings.update(updates, persist=True)
        self.destroy()
        if self.on_save:
            try:
                self.on_save()
            except Exception:
                pass


class ManualPlayerDialog(BaseDialog):
    """Alta de una baja no reportada por la fuente automatica."""

    def __init__(
        self,
        parent: Any,
        home_abbr: str,
        away_abbr: str,
        on_add: Callable[[str, str, float], None],
        initial_team: Optional[str] = None,
        initial_name: str = "",
        initial_impact: Optional[float] = None,
        title: str = "Anadir baja manual",
        submit_label: str = "Anadir baja",
    ):
        super().__init__(parent, title, width=460, height=400)
        self.home_abbr = home_abbr
        self.away_abbr = away_abbr
        self.on_add = on_add
        self.initial_team = initial_team or home_abbr
        self.initial_name = initial_name
        self.initial_impact = initial_impact
        self.dialog_title = title
        self.submit_label = submit_label
        self._build()

    def _build(self) -> None:
        ctk.CTkLabel(self, text=self.dialog_title, font=(FONT, 20, "bold"),
                     text_color=TEXT).pack(anchor="w", padx=24, pady=(20, 2))
        ctk.CTkLabel(
            self,
            text="Se aplica al instante sobre la proyeccion (sin volver a descargar).",
            font=(FONT, 11), text_color=MUTED, wraplength=400, justify="left",
        ).pack(anchor="w", padx=24)

        form = card(self)
        form.pack(fill="x", padx=22, pady=16)

        ctk.CTkLabel(form, text="Equipo", font=(FONT, 12, "bold"),
                     text_color=TEXT_SOFT).pack(anchor="w", padx=14, pady=(12, 2))
        team_values = [self.home_abbr, self.away_abbr]
        if self.initial_team and self.initial_team not in team_values:
            team_values.insert(0, self.initial_team)
        self.team_var = ctk.StringVar(value=self.initial_team)
        ctk.CTkOptionMenu(
            form, values=team_values, variable=self.team_var,
            fg_color=CARD_ALT, button_color=ACCENT, width=200, height=30,
            text_color=TEXT, font=(FONT, 12),
        ).pack(anchor="w", padx=14)

        ctk.CTkLabel(form, text="Jugador", font=(FONT, 12, "bold"),
                     text_color=TEXT_SOFT).pack(anchor="w", padx=14, pady=(10, 2))
        self.name_entry = ctk.CTkEntry(
            form, placeholder_text="Nombre del jugador", height=32,
            fg_color=PANEL, border_color=BORDER, text_color=TEXT,
        )
        if self.initial_name:
            self.name_entry.insert(0, self.initial_name)
        self.name_entry.pack(fill="x", padx=14)

        ctk.CTkLabel(form, text="Impacto estimado (puntos)", font=(FONT, 12, "bold"),
                     text_color=TEXT_SOFT).pack(anchor="w", padx=14, pady=(10, 2))
        self.impact_entry = ctk.CTkEntry(
            form, height=32, fg_color=PANEL, border_color=BORDER, text_color=TEXT,
        )
        impact = self.initial_impact if self.initial_impact is not None else 3.0
        self.impact_entry.insert(0, f"{float(impact):g}")
        self.impact_entry.pack(fill="x", padx=14, pady=(0, 12))

        self.error_label = ctk.CTkLabel(self, text="", font=(FONT, 11), text_color=RED)
        self.error_label.pack(anchor="w", padx=24)

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=22, pady=14)
        ctk.CTkButton(
            footer, text="Cancelar", width=110, height=34, fg_color=CARD_ALT,
            hover_color=BORDER, text_color=TEXT_SOFT, command=self.destroy,
        ).pack(side="right", padx=(8, 0))
        ctk.CTkButton(
            footer, text=self.submit_label, width=140, height=34, fg_color=ACCENT,
            hover_color=ACCENT_HOVER, text_color="#ffffff", font=(FONT, 12, "bold"),
            command=self._add,
        ).pack(side="right")

    def _add(self) -> None:
        name = (self.name_entry.get() or "").strip()
        if not name:
            self.error_label.configure(text="Escribe el nombre del jugador.")
            return
        try:
            impact = float((self.impact_entry.get() or "3").replace(",", "."))
        except ValueError:
            self.error_label.configure(text="Impacto invalido. Usa un numero, por ejemplo 3.5.")
            return
        impact = max(0.0, min(15.0, impact))
        self.destroy()
        try:
            self.on_add(self.team_var.get(), name, impact)
        except Exception:
            pass


class MessageDialog(BaseDialog):
    """Dialogo simple para resultados de calibracion o errores largos."""

    def __init__(self, parent: Any, title: str, message: str, height: int = 380):
        super().__init__(parent, title, width=620, height=height)
        ctk.CTkLabel(self, text=title, font=(FONT, 19, "bold"),
                     text_color=TEXT).pack(anchor="w", padx=22, pady=(18, 6))
        box = ctk.CTkTextbox(
            self, fg_color=PANEL, border_color=BORDER, border_width=1,
            text_color=TEXT_SOFT, font=(FONT, 12), wrap="word",
        )
        box.pack(fill="both", expand=True, padx=18, pady=8)
        box.insert("1.0", message)
        box.configure(state="disabled")
        ctk.CTkButton(
            self, text="Cerrar", width=120, height=34, fg_color=ACCENT,
            hover_color=ACCENT_HOVER, text_color="#ffffff", command=self.destroy,
        ).pack(pady=(4, 16))
