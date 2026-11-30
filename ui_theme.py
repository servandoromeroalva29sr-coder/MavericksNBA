# -*- coding: utf-8 -*-
"""
ui_theme.py
===========
Paleta, tipografias y pequenos helpers visuales compartidos por la interfaz.
Mantener aqui los colores evita inconsistencias entre paneles.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple

import customtkinter as ctk

try:
    from PIL import Image
except Exception:  # pragma: no cover - PIL es opcional
    Image = None  # type: ignore

# ----------------------------------------------------------------------------
# Paleta (tema oscuro)
# ----------------------------------------------------------------------------
BG = "#0a0e13"
BG_SOFT = "#0f151c"
PANEL = "#121a23"
CARD = "#16212c"
CARD_ALT = "#1b2836"
CARD_HOVER = "#223244"
BORDER = "#26384a"
BORDER_SOFT = "#1e2c3a"

TEXT = "#e9f0f7"
TEXT_SOFT = "#c3d2e0"
MUTED = "#8ba0b5"
MUTED_DARK = "#647a8f"

ACCENT = "#3b82f6"
ACCENT_HOVER = "#2563eb"
ACCENT_DARK = "#1d4ed8"
ACCENT_GLOW = "#60a5fa"
ACCENT_TINT = "#1a2d44"       # rgba(59, 130, 246, 0.12) sobre CARD
ACCENT_TINT_HOVER = "#203650"
GREEN = "#22c55e"
GREEN_DARK = "#14532d"
YELLOW = "#facc15"
YELLOW_DARK = "#4a3a08"
RED = "#ef4444"
RED_DARK = "#4c1414"
ORANGE = "#fb923c"
PURPLE = "#a78bfa"
CYAN = "#22d3ee"
BLUE_STATUS = "#93c5fd"
NEUTRAL_BLUE = "#1a2430"      # estado vacio del parley (azul grisaceo)
NEUTRAL_BLUE_SOFT = "#202c3a"
NEUTRAL_BLUE_BORDER = "#2a3a4c"

FONT = "Segoe UI"
FONT_MONO = "Consolas"
FONT_EMOJI = "Segoe UI Emoji"

EMPTY = "—"


# ----------------------------------------------------------------------------
# Helpers de formato
# ----------------------------------------------------------------------------
def fmt(value: Any, decimals: int = 1, plus: bool = False, suffix: str = "") -> str:
    """Formatea numeros sin lanzar excepciones."""
    if value is None or value == "":
        return EMPTY
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    if plus:
        text = f"{num:+.{decimals}f}"
    else:
        text = f"{num:.{decimals}f}"
    return text + suffix


def fmt_pct(value: Any, decimals: int = 1) -> str:
    if value is None:
        return EMPTY
    try:
        return f"{float(value) * 100.0:.{decimals}f}%"
    except (TypeError, ValueError):
        return EMPTY


def fmt_odds(value: Any) -> str:
    if value is None:
        return EMPTY
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return EMPTY


def fmt_line(value: Any) -> str:
    if value is None:
        return EMPTY
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    if abs(num - round(num)) < 1e-9:
        return f"{int(round(num))}"
    return f"{num:+.1f}" if num > 0 else f"{num:.1f}"


def clean_team(abbr: Optional[str]) -> str:
    return (abbr or "?").upper()


# ----------------------------------------------------------------------------
# Logos de equipo (assets locales, sin red en el hilo de la interfaz)
# ----------------------------------------------------------------------------
LOGO_DIR = Path(__file__).resolve().parent / "assets" / "logos"
_LOGO_CACHE: Dict[Tuple[str, int], Any] = {}


def team_logo_image(abbr: Optional[str], size: int = 48) -> Any:
    """Devuelve un CTkImage cuadrado con el logo local del equipo, o None."""
    key = (clean_team(abbr), int(size))
    if key in _LOGO_CACHE:
        return _LOGO_CACHE[key]
    if Image is None:
        return None
    path = LOGO_DIR / f"{key[0]}.png"
    if not path.exists():
        return None
    try:
        image = Image.open(path).convert("RGBA")
        image.thumbnail((size, size), Image.LANCZOS)
        canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        canvas.paste(
            image,
            ((size - image.width) // 2, (size - image.height) // 2),
            image,
        )
        ctk_image = ctk.CTkImage(
            light_image=canvas, dark_image=canvas, size=(size, size)
        )
        _LOGO_CACHE[key] = ctk_image
        return ctk_image
    except Exception:
        return None


# ----------------------------------------------------------------------------
# Colores por estado
# ----------------------------------------------------------------------------
def ev_color(ev_pct: Optional[float], threshold: float = 2.0) -> str:
    if ev_pct is None:
        return MUTED
    if ev_pct >= max(threshold, 5.0):
        return GREEN
    if ev_pct >= threshold:
        return "#86efac"
    if ev_pct >= 0:
        return YELLOW
    return RED


def prob_color(prob: Optional[float]) -> str:
    if prob is None:
        return MUTED
    if prob >= 0.62:
        return GREEN
    if prob >= 0.53:
        return "#86efac"
    if prob >= 0.47:
        return YELLOW
    if prob >= 0.38:
        return ORANGE
    return RED


def edge_color(edge: Optional[float]) -> str:
    if edge is None:
        return MUTED
    if edge >= 0.05:
        return GREEN
    if edge >= 0.015:
        return "#86efac"
    if edge >= -0.015:
        return YELLOW
    return RED


def traffic_for_impact(impact: Optional[float]) -> str:
    """Semaforo de bajas: verde < 3 pts, amarillo < 7, rojo >= 7."""
    try:
        value = float(impact or 0.0)
    except (TypeError, ValueError):
        value = 0.0
    if value >= 7.0:
        return "🔴"
    if value >= 3.0:
        return "🟡"
    return "🟢"


def traffic_color(impact: Optional[float]) -> str:
    try:
        value = float(impact or 0.0)
    except (TypeError, ValueError):
        value = 0.0
    if value >= 7.0:
        return RED
    if value >= 3.0:
        return YELLOW
    return GREEN


def status_color(status: Optional[str]) -> str:
    s = (status or "").lower()
    if s in ("out", "suspended", "injured reserve"):
        return RED
    if s == "doubtful":
        return ORANGE
    if s in ("questionable", "day-to-day"):
        return YELLOW
    return GREEN


def status_short(status: Optional[str]) -> str:
    s = (status or "").lower()
    return {
        "out": "OUT",
        "suspended": "SUSP",
        "injured reserve": "IR",
        "doubtful": "DOUT",
        "questionable": "QUES",
        "day-to-day": "DTD",
        "probable": "PROB",
        "available": "OK",
    }.get(s, (s or "?").upper()[:6])


def game_status_display(status: Optional[str]) -> Tuple[str, str, str]:
    """Devuelve texto, color y fondo para el estado visible de un partido."""
    value = (status or "").strip().lower()
    if "postpon" in value:
        return "APLAZADO", ORANGE, YELLOW_DARK
    if "cancel" in value:
        return "CANCELADO", RED, RED_DARK
    if "final" in value or "complete" in value:
        return "FINAL", GREEN, GREEN_DARK
    if any(token in value for token in ("progress", "live", "halftime", "period")):
        return "EN VIVO", YELLOW, YELLOW_DARK
    return "PROGRAMADO", BLUE_STATUS, CARD_ALT


def game_status_info(status: Optional[str]) -> Dict[str, str]:
    """Version estructurada de game_status_display para la lista de partidos."""
    label, color, bg = game_status_display(status)
    kind = {
        "FINAL": "final",
        "EN VIVO": "live",
        "APLAZADO": "postponed",
        "CANCELADO": "canceled",
    }.get(label, "scheduled")
    return {"label": label, "color": color, "bg": bg, "kind": kind}


def confidence_info(prob: Optional[float]) -> Tuple[str, str]:
    """Etiqueta cualitativa de confianza a partir de una probabilidad."""
    try:
        value = float(prob or 0.0)
    except (TypeError, ValueError):
        value = 0.0
    if value >= 0.68:
        return "CONFIANZA ALTA", GREEN
    if value >= 0.58:
        return "CONFIANZA MEDIA", "#86efac"
    if value >= 0.50:
        return "CONFIANZA BAJA", YELLOW
    return "MUY INCIERTO", ORANGE


def value_info(ev_pct: Optional[float], threshold: float = 2.0) -> Tuple[str, str]:
    """Etiqueta de valor/ventaja basada en el EV porcentual."""
    if ev_pct is None:
        return "SIN CUOTA", MUTED
    try:
        value = float(ev_pct)
    except (TypeError, ValueError):
        return "SIN CUOTA", MUTED
    if value >= max(threshold * 2.0, 8.0):
        return "VALOR ALTO", GREEN
    if value >= threshold:
        return "VALOR", "#86efac"
    if value >= 0:
        return "NEUTRO", YELLOW
    return "SIN VALOR", RED


def result_mark(value: Any) -> str:
    if value is None:
        return EMPTY
    try:
        return "✅" if int(value) == 1 else "❌"
    except (TypeError, ValueError):
        return EMPTY


# ----------------------------------------------------------------------------
# Constructores de widgets
# ----------------------------------------------------------------------------
def card(master: Any, **kwargs: Any) -> ctk.CTkFrame:
    kw = dict(fg_color=CARD, corner_radius=12, border_width=1, border_color=BORDER_SOFT)
    kw.update(kwargs)
    return ctk.CTkFrame(master, **kw)


def section_title(master: Any, text: str, subtitle: Optional[str] = None) -> ctk.CTkFrame:
    frame = ctk.CTkFrame(master, fg_color="transparent")
    ctk.CTkLabel(
        frame, text=text, font=(FONT, 15, "bold"), text_color=TEXT, anchor="w"
    ).pack(side="left")
    if subtitle:
        ctk.CTkLabel(
            frame, text=subtitle, font=(FONT, 11), text_color=MUTED, anchor="w"
        ).pack(side="left", padx=(8, 0), pady=(3, 0))
    return frame


def pill(master: Any, text: str, color: str = MUTED, bg: Optional[str] = None) -> ctk.CTkLabel:
    return ctk.CTkLabel(
        master,
        text=text,
        font=(FONT, 10, "bold"),
        text_color=color,
        fg_color=bg or CARD_ALT,
        corner_radius=8,
        padx=8,
        pady=2,
    )


def clear_children(widget: Any) -> None:
    for child in list(widget.winfo_children()):
        try:
            child.destroy()
        except Exception:
            pass


def separator(master: Any, pady: int = 8) -> ctk.CTkFrame:
    line = ctk.CTkFrame(master, height=1, fg_color=BORDER_SOFT)
    line.pack(fill="x", pady=pady)
    return line


def scrollable(master: Any, **kwargs: Any) -> ctk.CTkScrollableFrame:
    kw = dict(
        fg_color="transparent",
        scrollbar_button_color=BORDER,
        scrollbar_button_hover_color=MUTED_DARK,
    )
    kw.update(kwargs)
    return ctk.CTkScrollableFrame(master, **kw)


def stat_bar(master: Any, home_value: float, away_value: float,
             higher_is_better: bool = True, width: int = 150) -> ctk.CTkFrame:
    """Barra comparativa de dos valores (local vs visitante)."""
    frame = ctk.CTkFrame(master, fg_color="transparent")
    total = abs(float(home_value or 0)) + abs(float(away_value or 0))
    home_share = 0.5 if total <= 0 else abs(float(home_value or 0)) / total
    home_better = home_value >= away_value if higher_is_better else home_value <= away_value
    away_better = away_value >= home_value if higher_is_better else away_value <= home_value
    bar = ctk.CTkProgressBar(
        frame,
        width=width,
        height=7,
        corner_radius=4,
        progress_color=ACCENT if home_better else MUTED_DARK,
        fg_color=GREEN if away_better else BORDER,
    )
    bar.set(max(0.02, min(0.98, home_share)))
    bar.pack(fill="x")
    return frame


def team_display(abbr: str) -> str:
    from config import team_name

    name = team_name(abbr)
    return name if name and name != abbr else clean_team(abbr)


def join_nonempty(parts: Iterable[str], sep: str = " · ") -> str:
    return sep.join(p for p in parts if p)
