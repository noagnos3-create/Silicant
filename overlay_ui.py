"""# Silicant - Local voice-to-text desktop app
# Copyright (C) 2026 Noa Gnos
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>."""
"""
overlay_ui.py — Modern floating overlay window (always-on-top).

Features:
  • Pill-shaped transparent window (auto dark/light theme) with a thin border
  • Live volume visualizer: animated vertical bars + microphone icon
  • Status indicator (idle checkmark / recording dots / loading spinner)
  • Draggable window
  • Minimizable to a small circle (just the microphone)
    - Clicks toggle the size.
    - Global hotkeys auto-expand and auto-minimize after a 0.7s delay.
  • Automatic Dark / Light mode detection via the Windows registry.

All UI updates happen on the tkinter thread via root.after().
"""

import base64
import ctypes
import ctypes.wintypes
import os
import sys
import tkinter as tk
import tkinter.font as tkfont
import math
import time
import winreg
from io import BytesIO
from pathlib import Path

import numpy as np
import sounddevice as sd

from PIL import Image, ImageDraw

from logger import get_logger

logger = get_logger("overlay_ui")

# Path to bundled resources (icons, images) embedded in the EXE.
# In dev: directory of this .py file.
# PyInstaller --onefile: sys._MEIPASS (temp extraction dir).
# PyInstaller --onedir:  directory next to the executable.
BASE = Path(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))))


# ── Theme constants ─────────────────────────────────────────────────────
# The transparent key color must differ from anything drawn on screen.
# We use near-black for dark mode and near-white for light mode.
TRANSPARENT_COLOR_DARK  = "#000001"
TRANSPARENT_COLOR_LIGHT = "#fffffe"

# Dark theme (original): black pill, white elements
THEME_DARK = {
    "transparent": TRANSPARENT_COLOR_DARK,
    "bg":          "#000000",
    "border":      "#ffffff",
    "text_active": "#ffffff",
    "vis":         "#ffffff",
    "recording":   "#ffffff",
    "processing":  "#ffffff",
    "loading":     "#ffffff",
    "text_dim":    "#888888",
    "idle":        "#00e676", # Original green
    "alpha":       0.7,
    "menu_hover":  "#252525",
}

# Light theme (inverted): white pill, black elements
THEME_LIGHT = {
    "transparent": TRANSPARENT_COLOR_LIGHT,
    "bg":          "#ffffff",
    "border":      "#000000",
    "text_active": "#000000",
    "vis":         "#000000",
    "recording":   "#000000",
    "processing":  "#000000",
    "loading":     "#000000",
    "text_dim":    "#000000", # Pure black
    "idle":        "#000000", # Pure black checkmark
    "alpha":       0.5,       # More transparent
    "menu_hover":  "#ebebeb",
}

# Visualizer geometry — unchanged by theme
VIS_BAR_COUNT   = 9
VIS_BAR_WIDTH   = 4
VIS_BAR_SPACING = 6
VIS_HEIGHT_MAX  = 20
VIS_HEIGHT_MIN  = 3

BORDER_WIDTH = 1

# Window size & layout
WIN_WIDTH_MAX = 172
WIN_WIDTH_MIN = 50
WIN_HEIGHT    = 50
WIN_RADIUS    = 20

# Notification pill geometry
WIN_NOTIF_HEIGHT    = 36
WIN_NOTIF_RADIUS    = 18
WIN_NOTIF_GAP       = 8    # vertical gap between main pill and notification pill
WIN_NOTIF_PADDING_H = 14   # horizontal padding inside the notification pill
WIN_NOTIF_ICON_W    = 22   # width reserved for the warning/info icon
WIN_NOTIF_MAX_W     = 400  # maximum notification pill width

# Toggle switch geometry
TOGGLE_TRACK_W = 36   # width of the sliding track
TOGGLE_TRACK_H = 20   # height of the sliding track
TOGGLE_KNOB_D  = 16   # knob diameter
TOGGLE_PAD     = 2    # margin between knob edge and track edge

# Context menu layout
MENU_PAD_H     = 10   # horizontal outer padding
MENU_LABEL_GAP = 6    # gap between text label and track edge
MENU_DIV_GAP   = 8    # gap on each side of the vertical divider
MENU_LANG_ROW_H = WIN_NOTIF_HEIGHT  # height of the language selection row
LANG_PILL_RADIUS = 16              # corner radius for the square language pill

# Available languages (ISO code, display name in German)
LANGUAGES = [
    ("de", "Deutsch"),
    ("en", "Englisch"),
    ("fr", "Französisch"),
    ("it", "Italienisch"),
    ("es", "Spanisch"),
    ("pt", "Portugiesisch"),
    ("nl", "Niederländisch"),
    ("pl", "Polnisch"),
]


def _get_work_area() -> tuple[int, int, int, int]:
    """Gibt (left, top, right, bottom) der primären Monitor-Work-Area zurück.

    Die Work-Area ist der Bildschirm ohne Taskbar. Liefert physische Pixel,
    sofern SetProcessDpiAwareness(2) bereits gesetzt wurde (in main.py).
    Fällt auf winfo_screenwidth/height zurück, falls der Win32-Aufruf scheitert.
    """
    try:
        SPI_GETWORKAREA = 0x0030
        rect = ctypes.wintypes.RECT()
        ctypes.windll.user32.SystemParametersInfoW(
            SPI_GETWORKAREA, 0, ctypes.byref(rect), 0
        )
        return rect.left, rect.top, rect.right, rect.bottom
    except Exception as e:
        logger.warning("_get_work_area fehlgeschlagen, Fallback auf Bildschirmgröße: %s", e)
        return 0, 0, 0, 0   # OverlayUI.__init__ erkennt 0,0,0,0 und nutzt winfo_


def _detect_dark_mode() -> bool:
    """Return True if Windows is currently in Dark Mode, False for Light Mode."""
    try:
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        )
        value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        winreg.CloseKey(key)
        # 0 = Dark Mode,  1 = Light Mode
        return value == 0
    except Exception as e:
        logger.warning("Could not read Windows theme, defaulting to Dark: %s", e)
        return True

class OverlayUI:
    """
    Pill-shaped, semi-transparent always-on-top overlay for Silicant.
    """

    def __init__(self, on_quit=None, on_model_change=None, on_language_change=None,
                 on_sound_toggle=None,
                 initial_model="medium", initial_language="de",
                 initial_sounds_enabled=True):
        # ── Auto-detect Windows Dark / Light mode ────────────────────
        self._is_dark = _detect_dark_mode()
        self._theme = THEME_DARK if self._is_dark else THEME_LIGHT
        self._last_theme_check = 0.0   # Force check immediately on first frame
        mode_label = "Dark" if self._is_dark else "Light"
        logger.info("Detected Windows theme: %s Mode", mode_label)

        self._on_quit = on_quit
        self._on_model_change = on_model_change
        self._on_language_change = on_language_change
        self._on_sound_toggle = on_sound_toggle
        self._click_sounds_enabled = initial_sounds_enabled

        # Audio smoothing
        self._volume = 0.0
        self._bar_heights = [float(VIS_HEIGHT_MIN)] * VIS_BAR_COUNT

        # Splash / loading state
        self._splash_active = False

        # Minimization state
        self._is_minimized = True
        self._current_width = float(WIN_WIDTH_MIN)
        self._auto_close = False                 # Whether to auto-minimize after idle
        self._idle_ready_time = 0.0              # Timestamp when became "idle"
        self._close_delay = 0.7                  # Seconds to wait before auto-close
        self._is_busy = False                    # EXTERNAL busy flag (e.g. typing)

        self._status = "idle"   # idle, processing, loading
        self._recording = False
        self._exit_anim = False      # True während der Abschluss-Animation
        self._exit_scheduled = False # True sobald der 0.5s-Quit-Timer läuft

        self._mic_hover = False      # True solange Cursor über dem eingeklappten Fenster
        self._mic_hover_scale = 1.0  # Aktueller Skalierungswert (animiert, 1.0–1.4)

        self._start_time = time.time()
        self._last_geom = ""   # Cache — avoids redundant Win32 geometry calls

        try:
            # ── Root window setup ───────────────────────────────────
            self.root = tk.Tk()
            self.root.title("Silicant")
            self.root.geometry(f"{WIN_WIDTH_MAX}x{WIN_HEIGHT}")
            self.root.overrideredirect(True)
            self.root.attributes("-topmost", True)

            # Windows true transparency trick — key color depends on theme
            transparent = self._theme["transparent"]
            self.root.configure(bg=transparent)
            self.root.wm_attributes("-transparentcolor", transparent)
            self.root.attributes("-alpha", self._theme["alpha"])

            # Anker-Position: rechte untere Ecke der Work-Area (ohne Taskbar).
            # _get_work_area() liefert physische Pixel (DPI-Awareness bereits aktiv).
            MARGIN_RIGHT  = 25  # Abstand vom rechten Rand (px)
            MARGIN_BOTTOM = 30  # Abstand vom unteren Rand (px)

            wa_left, wa_top, wa_right, wa_bottom = _get_work_area()
            if wa_right > 0 and wa_bottom > 0:
                self._anchor_x = wa_right  - MARGIN_RIGHT
                self._anchor_y = wa_bottom - WIN_HEIGHT - MARGIN_BOTTOM
            else:
                # Fallback: tkinter-Werte (kann auf sehr alten Windows-Versionen nötig sein)
                screen_w = self.root.winfo_screenwidth()
                screen_h = self.root.winfo_screenheight()
                self._anchor_x = screen_w - MARGIN_RIGHT
                self._anchor_y = screen_h - WIN_HEIGHT - MARGIN_BOTTOM

            self._apply_geometry(WIN_WIDTH_MIN)

            # ── Main Canvas (for drawing everything) ────────────────
            self.canvas = tk.Canvas(
                self.root,
                width=WIN_WIDTH_MAX,
                height=WIN_HEIGHT,
                bg=transparent,
                highlightthickness=0
            )
            self.canvas.pack(fill="both", expand=True)

            self._setup_canvas_items()

            # ── Event Binding ───────────────────────────────────────
            self._drag_x = 0
            self._drag_y = 0
            self._dragged = False                # Must be initialized here — _on_release reads it
            self._click_start_time = 0.0         # To distinguish tap vs hold
            self.canvas.bind("<ButtonPress-1>", self._on_press)
            self.canvas.bind("<B1-Motion>", self._on_drag)
            self.canvas.bind("<ButtonRelease-1>", self._on_release)
            self.canvas.bind("<Button-3>", self._on_right_click)
            self.canvas.bind("<Enter>", self._on_mic_hover_enter)
            self.canvas.bind("<Leave>", self._on_mic_hover_leave)

            # ── Notification Pill ────────────────────────────────────
            self._notif_message = ""
            self._notif_kind = "error"   # "loading" | "info" | "error"
            self._notif_persistent = False
            self._notif_duration = 4.0
            self._notif_show_time = 0.0
            self._notif_alpha = 0.0
            self._notif_target_alpha = 0.0
            self._notif_width = 100
            self._notif_visible = False

            self._notif_win = tk.Toplevel(self.root)
            self._notif_win.overrideredirect(True)
            self._notif_win.attributes("-topmost", True)
            self._notif_win.configure(bg=transparent)
            self._notif_win.wm_attributes("-transparentcolor", transparent)
            self._notif_win.attributes("-alpha", 0.0)
            self._notif_win.withdraw()

            self._notif_canvas = tk.Canvas(
                self._notif_win,
                width=WIN_NOTIF_MAX_W,
                height=WIN_NOTIF_HEIGHT,
                bg=transparent,
                highlightthickness=0,
            )
            self._notif_canvas.pack(fill="both", expand=True)

            # Font für genaue Pill-Breitenberechnung (einmalig erstellen)
            self._notif_font = tkfont.Font(family="Segoe UI", size=9)

            # ── Context Menu Pill ────────────────────────────────────
            self._menu_visible     = False
            self._menu_hovered_btn = False
            self._menu_hovered_zone  = None
            self._menu_pos_x = 0.0
            self._menu_pos_y = 0.0
            self._menu_hover_small   = 0.0
            self._menu_hover_medium  = 0.0
            self._menu_hover_beenden = 0.0

            # Language selection state
            _lang_codes = [code for code, _ in LANGUAGES]
            self._lang_idx = _lang_codes.index(initial_language) if initial_language in _lang_codes else 0

            # Language slide animation
            self._lang_anim_start     = -999.0
            self._lang_anim_dir       = 1
            self._lang_anim_prev_code = ""
            self._lang_anim_dur       = 0.14   # two phases × 0.07 s each — snappy

            # Language pill state
            self._lang_visible      = False

            # Toggle state
            self._toggle_target         = 1 if initial_model == "medium" else 0
            self._toggle_pos            = float(self._toggle_target)
            self._toggle_anim_from      = float(self._toggle_target)
            self._toggle_anim_start     = 0.0
            self._toggle_anim_dur       = 0.28   # Sekunden für eine Umschaltbewegung
            self._toggle_dragging       = False
            self._toggle_drag_start_x   = 0.0
            self._toggle_drag_start_pos = 0.0
            self._toggle_drag_dir       = 0
            self._toggle_knob_stretch   = 0.0

            # Menu layout — computed from font metrics once
            _small_w   = self._notif_font.measure("Small")
            _medium_w  = self._notif_font.measure("Medium")
            _beenden_w = self._notif_font.measure("Beenden")

            self._menu_small_lx  = MENU_PAD_H
            self._menu_toggle_x  = MENU_PAD_H + _small_w + MENU_LABEL_GAP
            self._menu_medium_lx = self._menu_toggle_x + TOGGLE_TRACK_W + MENU_LABEL_GAP
            self._menu_divider_x = self._menu_medium_lx + _medium_w + MENU_DIV_GAP
            self._menu_btn_cx    = self._menu_divider_x + 1 + MENU_DIV_GAP + _beenden_w // 2

            self._menu_width  = self._menu_btn_cx + _beenden_w // 2 + MENU_PAD_H
            self._menu_height = WIN_NOTIF_HEIGHT

            self._menu_win = tk.Toplevel(self.root)
            self._menu_win.overrideredirect(True)
            self._menu_win.attributes("-topmost", True)
            self._menu_win.configure(bg=transparent)
            self._menu_win.wm_attributes("-transparentcolor", transparent)
            self._menu_win.attributes("-alpha", 0.0)
            self._menu_win.withdraw()

            self._menu_canvas = tk.Canvas(
                self._menu_win,
                width=self._menu_width,
                height=self._menu_height,
                bg=transparent,
                highlightthickness=0,
            )
            self._menu_canvas.pack(fill="both", expand=True)
            self._menu_canvas.bind("<Motion>",          self._on_menu_motion)
            self._menu_canvas.bind("<Leave>",           self._on_menu_leave)
            self._menu_canvas.bind("<ButtonPress-1>",   self._on_menu_press)
            self._menu_canvas.bind("<B1-Motion>",       self._on_menu_drag)
            self._menu_canvas.bind("<ButtonRelease-1>", self._on_menu_release)
            self._menu_canvas.bind("<MouseWheel>",      self._on_menu_scroll)

            # ── Language Pill (separate pill to the left of the main bar) ──
            self._lang_pill_h = WIN_NOTIF_HEIGHT
            self._lang_pill_w = self._lang_pill_h  # square

            self._lang_win = tk.Toplevel(self.root)
            self._lang_win.overrideredirect(True)
            self._lang_win.attributes("-topmost", True)
            self._lang_win.configure(bg=transparent)
            self._lang_win.wm_attributes("-transparentcolor", transparent)
            self._lang_win.attributes("-alpha", 0.0)
            self._lang_win.withdraw()

            self._lang_canvas = tk.Canvas(
                self._lang_win,
                width=self._lang_pill_w,
                height=self._lang_pill_h,
                bg=transparent,
                highlightthickness=0,
            )
            self._lang_canvas.pack(fill="both", expand=True)
            self._lang_canvas.bind("<Motion>",          self._on_lang_motion)
            self._lang_canvas.bind("<Leave>",           self._on_lang_leave)
            self._lang_canvas.bind("<ButtonRelease-1>", self._on_lang_click)
            self._lang_canvas.bind("<MouseWheel>",      self._on_lang_scroll)

            # ── Toggle images (PIL antialiased) ─────────────────────
            self._toggle_img_on    = None
            self._toggle_img_off   = None
            self._toggle_knob_imgs = []     # index = extra-Breite in px
            self._toggle_knob_pad  = 2
            self._toggle_knob_max_extra = 0
            self._render_toggle_images()

            # ── Animation loop ──────────────────────────────────────
            self._animate()
            logger.info("Overlay window created")

        except Exception as e:
            logger.error("Failed to create UI: %s", e, exc_info=True)
            raise

    def _apply_geometry(self, width):
        """Update window size and position so right edge stays pinned if undragged."""
        w = int(width)
        x = self._anchor_x - w
        y = self._anchor_y
        geom = f"{w}x{WIN_HEIGHT}+{x}+{y}"
        if geom != self._last_geom:
            self._last_geom = geom
            self.root.geometry(geom)

    def _setup_canvas_items(self):
        # We don't setup static background. We will draw the pill every frame
        # because its width changes.

        self._cy = WIN_HEIGHT // 2

        # X positions relative to 0 (which is the left edge of the expanded container)
        self._vis_start_x = 20

        # Visualizer Bars (drawn in update, but we prepare IDs)
        self._vis_bars = []
        bar_x = 43 # Shifted 1px left for better visual weight (Mic gap: 21px)

        # Center the status indicator symmetrically between visualizer and right edge
        actual_vis_end = bar_x + (VIS_BAR_COUNT - 1) * (VIS_BAR_WIDTH + VIS_BAR_SPACING) + VIS_BAR_WIDTH
        self._status_cx = (actual_vis_end + WIN_WIDTH_MAX) // 2
        for i in range(VIS_BAR_COUNT):
            x = bar_x + (i * (VIS_BAR_WIDTH + VIS_BAR_SPACING))
            b = self.canvas.create_rectangle(
                x, self._cy,
                x + VIS_BAR_WIDTH, self._cy,
                fill=self._theme["vis"], outline="", tags="fadeable"
            )
            self._vis_bars.append((b, x))

        # Loading text — centered in the pill, only visible during splash
        self._loading_label = self.canvas.create_text(
            WIN_WIDTH_MAX // 2, self._cy,
            text="Modell wird geladen …",
            fill=self._theme["text_active"],
            font=("Segoe UI", 9),
            state="hidden",
            tags="splash",
        )

    def _create_round_rect(self, x1, y1, x2, y2, radius=20, **kwargs):
        points = [
            x1+radius, y1, x2-radius, y1, x2, y1,
            x2, y1+radius, x2, y2-radius, x2, y2,
            x2-radius, y2, x1+radius, y2, x1, y2,
            x1, y2-radius, x1, y1+radius, x1, y1
        ]
        return self.canvas.create_polygon(points, smooth=True, **kwargs)

    def _create_notif_round_rect(self, x1, y1, x2, y2, radius=18, **kwargs):
        points = [
            x1+radius, y1, x2-radius, y1, x2, y1,
            x2, y1+radius, x2, y2-radius, x2, y2,
            x2-radius, y2, x1+radius, y2, x1, y2,
            x1, y2-radius, x1, y1+radius, x1, y1
        ]
        return self._notif_canvas.create_polygon(points, smooth=True, **kwargs)

    def _apply_theme(self):
        """Instantly apply self._theme to the window and all static canvas items."""
        transparent = self._theme["transparent"]
        self.root.configure(bg=transparent)
        self.root.wm_attributes("-transparentcolor", transparent)
        self.canvas.configure(bg=transparent)
        self.root.attributes("-alpha", self._theme["alpha"])
        # Recolor the persistent bar canvas items
        for bar_id, _ in self._vis_bars:
            self.canvas.itemconfig(bar_id, fill=self._theme["vis"])
        self.canvas.itemconfig("splash", fill=self._theme["text_active"])
        # Update notification pill transparent color
        try:
            self._notif_win.configure(bg=transparent)
            self._notif_win.wm_attributes("-transparentcolor", transparent)
            self._notif_canvas.configure(bg=transparent)
        except tk.TclError:
            pass
        # Update context menu pill transparent color
        try:
            self._menu_win.configure(bg=transparent)
            self._menu_win.wm_attributes("-transparentcolor", transparent)
            self._menu_canvas.configure(bg=transparent)
            if self._menu_visible:
                self._draw_menu_content()
        except tk.TclError:
            pass
        self._render_toggle_images()

    def _render_toggle_images(self):
        """Pre-render antialiased toggle images via 4× supersampling + LANCZOS."""
        SCALE = 4
        W, H = TOGGLE_TRACK_W, TOGGLE_TRACK_H
        r     = H // 2
        theme = self._theme

        def hex_to_rgb(h):
            h = h.lstrip('#')
            return tuple(int(h[i:i+2], 16) for i in (0, 2, 4))

        def pill_photo(fill_hex, bg_hex):
            img  = Image.new('RGB', (W * SCALE, H * SCALE), hex_to_rgb(bg_hex))
            draw = ImageDraw.Draw(img)
            draw.rounded_rectangle(
                [0, 0, W * SCALE - 1, H * SCALE - 1],
                radius=r * SCALE, fill=hex_to_rgb(fill_hex),
            )
            img = img.resize((W, H), Image.LANCZOS)
            buf = BytesIO()
            img.save(buf, format='PNG')
            return tk.PhotoImage(data=base64.b64encode(buf.getvalue()))

        def knob_photo(extra_w=0):
            """Knob als weiße Pill — extra_w px breiter für Stretch-Animation."""
            D  = TOGGLE_KNOB_D
            Wk = D + extra_w
            P  = 2
            img  = Image.new('RGBA', ((Wk + P * 2) * SCALE, (D + P * 2) * SCALE), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            draw.rounded_rectangle(
                [P * SCALE, P * SCALE, (P + Wk) * SCALE - 1, (P + D) * SCALE - 1],
                radius=D // 2 * SCALE, fill=(255, 255, 255, 255),
            )
            img = img.resize((Wk + P * 2, D + P * 2), Image.LANCZOS)
            buf = BytesIO()
            img.save(buf, format='PNG')
            return tk.PhotoImage(data=base64.b64encode(buf.getvalue()))

        MAX_EXTRA = 8
        bg = theme['bg']
        self._toggle_img_on        = pill_photo(theme['idle'],     bg)
        self._toggle_img_off       = pill_photo(theme['text_dim'], bg)
        self._toggle_knob_imgs     = [knob_photo(e) for e in range(MAX_EXTRA + 1)]
        self._toggle_knob_pad      = 2
        self._toggle_knob_max_extra = MAX_EXTRA

    def _check_theme(self):
        """Poll the Windows registry every 5 s and switch theme if mode changed."""
        now = time.time()
        if now - self._last_theme_check < 5.0:
            return
        self._last_theme_check = now
        is_dark = _detect_dark_mode()
        if is_dark != self._is_dark:
            self._is_dark = is_dark
            self._theme = THEME_DARK if is_dark else THEME_LIGHT
            label = "Dark" if is_dark else "Light"
            logger.info("Theme changed to %s Mode", label)
            self._apply_theme()

    # ── Input Events ────────────────────────────────────────────────
    def _on_press(self, event):
        self._drag_x = event.x_root
        self._drag_y = event.y_root
        self._dragged = False
        self._click_start_time = time.time()

    def _on_drag(self, event):
        # Move window
        dx = event.x_root - self._drag_x
        dy = event.y_root - self._drag_y

        if abs(dx) > 2 or abs(dy) > 2:
            self._dragged = True

        new_anchor_x = self._anchor_x + dx
        new_anchor_y = self._anchor_y + dy

        # Update our physical anchor
        self._anchor_x = new_anchor_x
        self._anchor_y = new_anchor_y

        # Update mouse reference
        self._drag_x = event.x_root
        self._drag_y = event.y_root

        # Force placement
        self._apply_geometry(int(self._current_width))

    def _on_release(self, event):
        # When menu is open: mic click toggles sounds, anything else closes the menu
        if self._menu_visible:
            if not getattr(self, '_dragged', False) and self._is_mic_hit(event.x, event.y):
                self._click_sounds_enabled = not self._click_sounds_enabled
                if self._on_sound_toggle:
                    self._on_sound_toggle(self._click_sounds_enabled)
            else:
                self._hide_context_menu()
            return

        # If we didn't drag it, check if it was a short click (tap)
        if getattr(self, '_dragged', False) == False:
            duration = time.time() - self._click_start_time
            if duration < 0.25: # Only toggle on a quick tap (< 250ms)
                if self._is_minimized:
                    self.expand(auto_close=False)
                else:
                    self.minimize()
            else:
                logger.debug("Long press detected (%.2fs) — ignoring toggle", duration)

    # ── Public API State Management ─────────────────────────────────
    def expand(self, auto_close: bool = False):
        """Expand the UI. If auto_close=True, it will minimize 0.7s after finishing processing."""
        self._is_minimized = False
        self._auto_close = auto_close
        if auto_close:
            # Prevent instant closing if it's already idle
            self._idle_ready_time = time.time() + 999.0

    def minimize(self):
        """Minimize the UI — blocked while recording or processing/loading."""
        if self._recording or self._status in ("processing", "loading"):
            return
        self._is_minimized = True
        self._auto_close = False
        self._hide_context_menu()

    def show_splash(self):
        """Expand the overlay and show the loading text while the model is loading."""
        self._splash_active = True
        self.expand(auto_close=False)
        self.canvas.itemconfig("splash", state="normal")

    def hide_splash(self):
        """Hide the loading text and return to idle state after model loading."""
        self._splash_active = False
        self.canvas.itemconfig("splash", state="hidden")
        self.update_status("idle")
        self.minimize()

    # ── Draw Helpers ────────────────────────────────────────────────

    def _draw_background(self):
        self.canvas.delete("bg")
        w = int(self._current_width)
        self._create_round_rect(
            1, 1, w-1, WIN_HEIGHT-1,
            radius=WIN_RADIUS,
            fill=self._theme["bg"],
            outline=self._theme["border"],
            width=BORDER_WIDTH,
            tags="bg"
        )
        self.canvas.tag_lower("bg")

    def _on_mic_hover_enter(self, _event=None):
        if self._is_minimized:
            self._mic_hover = True

    def _on_mic_hover_leave(self, _event=None):
        self._mic_hover = False

    def _is_mic_hit(self, x: int, y: int) -> bool:
        """Returns True if (x, y) is within the microphone icon hit area."""
        progress = (self._current_width - WIN_WIDTH_MIN) / (WIN_WIDTH_MAX - WIN_WIDTH_MIN)
        cx = 25 + (22 - 25) * progress
        cy = self._cy
        return (cx - 14 <= x <= cx + 14) and (cy - 14 <= y <= cy + 14)

    def _draw_microphone(self, t):
        self.canvas.delete("vis_mic")
        # Base X on minimised width so it stays in the circle center when minimized,
        # but shifts to its tight position when expanded.

        progress = (self._current_width - WIN_WIDTH_MIN) / (WIN_WIDTH_MAX - WIN_WIDTH_MIN)
        # Minimized cx = WIN_WIDTH_MIN // 2 = 25
        # Expanded cx = 22 (for tighter 22px gaps)
        cx = 25 + (22 - 25) * progress
        cy = self._cy
        color = self._theme["vis"]

        if self._recording:
            pulse = math.sin(t * 6.0) * 0.5 + 0.5
            scale_f = 1.0 + (pulse * 0.3)
            self._mic_hover_scale = 1.0  # Hover-Scale beim Aufnehmen zurücksetzen
        else:
            target = 1.4 if (self._mic_hover and self._is_minimized) else 1.0
            speed  = 0.18 if target > self._mic_hover_scale else 0.35
            self._mic_hover_scale += (target - self._mic_hover_scale) * speed
            scale_f = self._mic_hover_scale

        w, h = 3 * scale_f, 6 * scale_f
        self.canvas.create_oval(cx - w, cy - h - 1, cx + w, cy + 3, fill=color, outline="", tags="vis_mic")
        self.canvas.create_arc(cx - w - 2, cy - h + 3, cx + w + 2, cy + 5, start=180, extent=180, style=tk.ARC, outline=color, width=2, tags="vis_mic")
        self.canvas.create_line(cx, cy + 5, cx, cy + 8, fill=color, width=2, tags="vis_mic")
        self.canvas.create_line(cx - 3, cy + 8, cx + 3, cy + 8, fill=color, width=2, tags="vis_mic")

        # Strikethrough: only when settings menu is open and sounds are disabled
        if self._menu_visible and not self._click_sounds_enabled:
            self.canvas.create_line(
                cx - 8, cy - 9, cx + 8, cy + 9,
                fill=color, width=2, tags="vis_mic",
            )

    def _draw_visualizer(self, t, is_visible):
        if self._splash_active:
            self.canvas.delete("vis_mic")
            for bar_id, _ in self._vis_bars:
                self.canvas.coords(bar_id, -100, -100, -100, -100)
            return

        self._draw_microphone(t)

        target_peak = max(VIS_HEIGHT_MIN, self._volume * VIS_HEIGHT_MAX)

        for i, (bar_id, x) in enumerate(self._vis_bars):
            if not is_visible:
                # hide completely
                self.canvas.coords(bar_id, -100, -100, -100, -100)
                continue

            if self._recording:
                wave = (math.sin(t * 15.0 + i * 1.5) + math.cos(t * 23.0 - i * 0.7)) / 2.0
                wave = (wave + 1) / 2.0
                target_h = max(VIS_HEIGHT_MIN, target_peak * wave)
                self._bar_heights[i] += (target_h - self._bar_heights[i]) * 0.4
            else:
                self._bar_heights[i] = VIS_HEIGHT_MIN

            h = self._bar_heights[i]

            self.canvas.coords(bar_id, x, self._cy - h/2, x + VIS_BAR_WIDTH, self._cy + h/2)

    def _draw_status(self, t, is_visible):
        self.canvas.delete("status_gfx")

        if not is_visible or self._splash_active:
            return

        cx, cy = self._status_cx, self._cy

        if self._recording:
            dot_r = 2
            spacing = 7
            sx = cx - spacing

            for i in range(3):
                y_offset = -abs(math.sin(t * 4.0 + i * 1.0)) * 6
                x = sx + (i * spacing)
                y = cy + y_offset + 3
                self.canvas.create_oval(
                    x - dot_r, y - dot_r, x + dot_r, y + dot_r,
                    fill=self._theme["recording"], outline="", tags="status_gfx"
                )

        elif self._status in ["processing", "loading"]:
            color = self._theme["processing"] if self._status == "processing" else self._theme["loading"]
            r = 7
            start_deg = (t * 360) % 360
            extent = 280
            self.canvas.create_arc(
                cx - r, cy - r, cx + r, cy + r,
                start=start_deg, extent=extent,
                style=tk.ARC, outline=color, width=2, tags="status_gfx"
            )

        else: # Idle
            color = self._theme["idle"]
            pts = [cx - 5, cy - 1, cx - 1, cy + 4, cx + 6, cy - 5]
            self.canvas.create_line(pts, fill=color, width=2, tags="status_gfx")

    # ── Main Animation Loop ─────────────────────────────────────────
    def _animate(self):
        try:
            t = time.time() - self._start_time

            # ── Live theme polling (every 2 s) ───────────────────────
            self._check_theme()
            if not self._is_minimized and self._auto_close:
                # Auto-close only if: status is idle, not recording, AND not externally busy
                if self._status == "idle" and not self._recording and not self._is_busy:
                    if self._idle_ready_time > t + self._start_time: # Initially unset via 999.0
                        self._idle_ready_time = time.time()
                    elif time.time() - self._idle_ready_time > self._close_delay:
                        self.minimize()
                else:
                    self._idle_ready_time = time.time() + 999.0

            # Spring physics for window width
            target_width = WIN_WIDTH_MIN if self._is_minimized else WIN_WIDTH_MAX
            width_diff = target_width - self._current_width

            # Snap or ease
            if abs(width_diff) < 1.0:
                self._current_width = target_width
            else:
                self._current_width += width_diff * 0.35 # Quick snap

            self._apply_geometry(self._current_width)

            # Exit animation: once bar is fully retracted, wait 0.5s then quit
            if self._exit_anim and self._current_width <= WIN_WIDTH_MIN + 0.5 and not self._exit_scheduled:
                self._exit_scheduled = True
                self.root.after(500, self._do_quit)

            # Draw BG
            self._draw_background()

            # Are internal elements visible? (only if almost fully expanded)
            is_visible = self._current_width > (WIN_WIDTH_MAX - 30)

            self._draw_visualizer(t, is_visible)
            self._draw_status(t, is_visible)
            self._update_notification()

            # Animate context menu
            if self._menu_visible:
                # Knob position — zeitbasiertes Smoothstep (gleich flüssig in beide Richtungen)
                if not self._toggle_dragging:
                    elapsed = time.time() - self._toggle_anim_start
                    if elapsed >= self._toggle_anim_dur:
                        self._toggle_pos = float(self._toggle_target)
                    else:
                        p = elapsed / self._toggle_anim_dur
                        ease = p * p * (3.0 - 2.0 * p)   # smoothstep
                        self._toggle_pos = self._toggle_anim_from + \
                            (float(self._toggle_target) - self._toggle_anim_from) * ease

                # Label-Farb-Hover (schnell rein, sofort raus via _on_menu_leave)
                for attr, zone in (
                    ('_menu_hover_small',   'small'),
                    ('_menu_hover_medium',  'medium'),
                    ('_menu_hover_beenden', 'beenden'),
                ):
                    tgt = 1.0 if self._menu_hovered_zone == zone else 0.0
                    cur = getattr(self, attr)
                    setattr(self, attr, cur + (tgt - cur) * 0.35)

                # Knob stretch
                s_tgt = 1.0 if self._toggle_dragging else 0.0
                self._toggle_knob_stretch += (s_tgt - self._toggle_knob_stretch) * 0.28

                # Menu-Position direkt nachführen — wie Notification Pill
                try:
                    self._menu_win.geometry(
                        f"{self._menu_width}x{self._menu_height}"
                        f"+{self._anchor_x - self._menu_width}"
                        f"+{self._anchor_y - self._menu_height - WIN_NOTIF_GAP}"
                    )
                except tk.TclError:
                    pass

                try:
                    self._draw_menu_content()
                except tk.TclError:
                    pass

            # Language pill (separate window to the left of the main bar)
            if self._lang_visible:
                lx = self._anchor_x - WIN_WIDTH_MAX - 8 - self._lang_pill_w
                ly = self._anchor_y + (WIN_HEIGHT - self._lang_pill_h) // 2
                try:
                    self._lang_win.geometry(
                        f"{self._lang_pill_w}x{self._lang_pill_h}+{lx}+{ly}"
                    )
                    self._draw_lang_pill()
                except tk.TclError:
                    pass

        except tk.TclError:
            return
        except Exception as e:
            logger.warning("Animation error: %s", e)

        # 60fps schedule
        try:
            self.root.after(16, self._animate)
        except tk.TclError:
            pass

    # ── Notification Pill ────────────────────────────────────────────
    def show_notification(self, message: str, persistent: bool = False,
                          duration: float = 4.0, kind: str = "error"):
        """Show a notification pill above the main overlay.

        Parameters
        ----------
        message   : Text to display.
        persistent: If True, stays until hide_notification() is called.
        duration  : Auto-dismiss delay in seconds (ignored when persistent=True).
        kind      : Icon style — "loading" (Spinner), "info" (ℹ), "error" (⚠, Standard).
        """
        self._notif_message = message
        self._notif_kind = kind
        self._notif_persistent = persistent
        self._notif_duration = duration
        self._notif_show_time = time.time()
        # Pill-Breite exakt nach Text – kein Min/Max-Clipping
        text_w = self._notif_font.measure(message)
        if kind == "text":
            self._notif_width = WIN_NOTIF_PADDING_H * 2 + text_w
        else:
            self._notif_width = WIN_NOTIF_PADDING_H * 2 + WIN_NOTIF_ICON_W + 6 + text_w
        self._notif_target_alpha = self._theme["alpha"]
        logger.info("Notification [%s]: '%s' (persistent=%s)", kind, message, persistent)

    def hide_notification(self):
        """Fade out and remove the notification pill."""
        self._notif_target_alpha = 0.0

    def _update_notification(self):
        """Animate and redraw the notification pill. Called every frame from _animate()."""
        # Auto-dismiss transient notifications after their duration
        if (not self._notif_persistent
                and self._notif_target_alpha > 0
                and time.time() - self._notif_show_time > self._notif_duration):
            self._notif_target_alpha = 0.0

        # Smooth alpha fade
        diff = self._notif_target_alpha - self._notif_alpha
        if abs(diff) < 0.015:
            self._notif_alpha = self._notif_target_alpha
        else:
            self._notif_alpha += diff * 0.12

        if self._notif_alpha < 0.01:
            if self._notif_visible:
                try:
                    self._notif_win.withdraw()
                except tk.TclError:
                    pass
                self._notif_visible = False
            return

        # Position: above the main pill (or above the menu pill if it's open)
        w = self._notif_width
        x = self._anchor_x - w
        if self._menu_visible:
            y = self._anchor_y - self._menu_height - WIN_NOTIF_HEIGHT - 2 * WIN_NOTIF_GAP
        else:
            y = self._anchor_y - WIN_NOTIF_HEIGHT - WIN_NOTIF_GAP
        try:
            if not self._notif_visible:
                self._notif_win.deiconify()
                self._notif_visible = True
            self._notif_win.geometry(f"{w}x{WIN_NOTIF_HEIGHT}+{x}+{y}")
            self._notif_win.attributes("-alpha", self._notif_alpha)
        except tk.TclError:
            return

        self._draw_notification_content()

    def _draw_notification_content(self):
        """Redraw the notification pill canvas every frame."""
        c = self._notif_canvas
        c.delete("all")
        w = self._notif_width
        cy = WIN_NOTIF_HEIGHT // 2
        theme = self._theme

        # Pill background — same style as the main pill
        self._create_notif_round_rect(
            1, 1, w - 1, WIN_NOTIF_HEIGHT - 1,
            radius=WIN_NOTIF_RADIUS,
            fill=theme["bg"],
            outline=theme["border"],
            width=BORDER_WIDTH,
        )

        # Icon je nach Typ
        color = theme["text_active"]
        if self._notif_kind == "text":
            text_x = WIN_NOTIF_PADDING_H
        else:
            ico_cx = WIN_NOTIF_PADDING_H + WIN_NOTIF_ICON_W // 2
            if self._notif_kind == "loading":
                self._draw_spinner_icon(c, ico_cx, cy, color)
            elif self._notif_kind == "info":
                self._draw_info_icon(c, ico_cx, cy, color)
            elif self._notif_kind == "success":
                self._draw_success_icon(c, ico_cx, cy)
            else:  # "error"
                self._draw_warning_icon(c, ico_cx, cy, color)
            text_x = WIN_NOTIF_PADDING_H + WIN_NOTIF_ICON_W + 6
        c.create_text(
            text_x, cy,
            text=self._notif_message,
            fill=color,
            font=("Segoe UI", 9),
            anchor="w",
        )

    def _draw_spinner_icon(self, canvas, cx, cy, color):
        """Animierter Lade-Spinner — passt zum Status-Spinner in der Hauptbar."""
        t = time.time() - self._start_time
        r = 6
        start_deg = (t * 360) % 360
        canvas.create_arc(
            cx - r, cy - r, cx + r, cy + r,
            start=start_deg, extent=280,
            style=tk.ARC, outline=color, width=2,
        )

    def _draw_info_icon(self, canvas, cx, cy, color):
        """Info-Icon: 'i' in einem Kreis."""
        r = 6
        canvas.create_oval(
            cx - r, cy - r, cx + r, cy + r,
            outline=color, width=1.5, fill=self._theme["bg"],
        )
        canvas.create_text(cx, cy + 1, text="i", fill=color, font=("Segoe UI", 7, "bold"))

    def _draw_success_icon(self, canvas, cx, cy):
        """Grüner Haken für Erfolgsmeldungen."""
        green = "#4CAF50"
        pts = [
            cx - 5, cy,
            cx - 1, cy + 4,
            cx + 5, cy - 4,
        ]
        canvas.create_line(pts, fill=green, width=2.5, capstyle=tk.ROUND, joinstyle=tk.ROUND)

    def _draw_warning_icon(self, canvas, cx, cy, color):
        """Warndreieck mit '!' — für Fehler-Benachrichtigungen."""
        s, h = 7, 6
        pts = [
            cx,       cy - h,
            cx - s,   cy + h,
            cx + s,   cy + h,
        ]
        canvas.create_polygon(pts, fill=self._theme["bg"], outline=color, width=1.5, smooth=False)
        canvas.create_text(cx, cy + 1, text="!", fill=color, font=("Segoe UI", 7, "bold"))

    # ── Context Menu ────────────────────────────────────────────────
    def _on_right_click(self, event):
        """Expand the bar and toggle the context menu."""
        self._hide_notification_immediately()
        self.expand(auto_close=False)
        if self._menu_visible:
            self._hide_context_menu()
        else:
            self._show_context_menu()

    def _show_context_menu(self):
        """Position and show the context menu pill above the main pill."""
        w = self._menu_width
        h = self._menu_height
        self._menu_pos_x = float(self._anchor_x - w)
        self._menu_pos_y = float(self._anchor_y - h - WIN_NOTIF_GAP)
        try:
            self._menu_win.geometry(f"{w}x{h}+{int(self._menu_pos_x)}+{int(self._menu_pos_y)}")
            self._menu_win.deiconify()
            self._menu_win.lift()
            self._menu_win.attributes("-alpha", self._theme["alpha"])
            self._menu_visible = True
            self._menu_hovered_btn = False
            self._draw_menu_content()
        except tk.TclError:
            pass
        self._show_lang_pill()

    def _hide_context_menu(self):
        """Hide the context menu pill."""
        try:
            self._menu_win.withdraw()
        except tk.TclError:
            pass
        self._menu_visible = False
        self._menu_hovered_btn = False
        self._hide_lang_pill()

    def _on_menu_motion(self, event):
        if event.x > self._menu_divider_x:
            zone = 'beenden'
        elif event.x < self._menu_toggle_x:
            zone = 'small'
        elif event.x > self._menu_toggle_x + TOGGLE_TRACK_W:
            zone = 'medium'
        else:
            zone = None
        self._menu_hovered_zone = zone
        self._menu_hovered_btn  = (zone == 'beenden')

    def _on_menu_leave(self, event):
        self._menu_hovered_zone  = None
        self._menu_hovered_btn   = False
        self._menu_hover_small   = 0.0
        self._menu_hover_medium  = 0.0
        self._menu_hover_beenden = 0.0

    def _on_menu_press(self, event):
        tx  = self._menu_toggle_x
        tx2 = tx + TOGGLE_TRACK_W
        if tx <= event.x <= tx2:
            self._toggle_dragging     = True
            self._toggle_drag_moved   = False
            self._toggle_drag_start_x   = float(event.x)
            self._toggle_drag_start_pos = self._toggle_pos

    def _on_menu_drag(self, event):
        if not self._toggle_dragging:
            return
        dx     = event.x - self._toggle_drag_start_x
        if abs(dx) > 2:
            self._toggle_drag_moved = True
        travel = TOGGLE_TRACK_W - TOGGLE_KNOB_D - TOGGLE_PAD * 2
        self._toggle_pos = max(0.0, min(1.0, self._toggle_drag_start_pos + dx / travel))
        if dx > 0:
            self._toggle_drag_dir = 1
        elif dx < 0:
            self._toggle_drag_dir = -1

    def _on_menu_scroll(self, event):
        """Scroll über dem Toggle-Bereich wechselt das Modell."""
        if event.x <= self._menu_divider_x:
            if event.delta > 0:
                self._set_model("medium")
            else:
                self._set_model("small")

    def _on_menu_release(self, event):
        if self._toggle_dragging:
            self._toggle_dragging = False
            self._toggle_drag_dir = 0
            if self._toggle_drag_moved:
                # Echtes Ziehen — zur nächsten Seite snappen
                self._set_model("medium" if self._toggle_pos >= 0.5 else "small")
            else:
                # Einfacher Klick auf den Track — zur anderen Seite umschalten
                self._set_model("small" if self._toggle_target == 1 else "medium")
        elif event.x <= self._menu_divider_x:
            # Click anywhere in toggle section — pick side based on track midpoint
            track_mid = self._menu_toggle_x + TOGGLE_TRACK_W // 2
            self._set_model("medium" if event.x >= track_mid else "small")
        else:
            # Click on Beenden button
            self._hide_context_menu()
            self._quit_action()

    # ── Language Pill ────────────────────────────────────────────────
    def _show_lang_pill(self):
        lx = self._anchor_x - WIN_WIDTH_MAX - 8 - self._lang_pill_w
        ly = self._anchor_y + (WIN_HEIGHT - self._lang_pill_h) // 2
        try:
            self._lang_win.geometry(f"{self._lang_pill_w}x{self._lang_pill_h}+{lx}+{ly}")
            self._lang_win.deiconify()
            self._lang_win.lift()
            self._lang_win.attributes("-alpha", self._theme["alpha"])
            self._lang_visible = True
            self._draw_lang_pill()
        except tk.TclError:
            pass

    def _hide_lang_pill(self):
        try:
            self._lang_win.withdraw()
        except tk.TclError:
            pass
        self._lang_visible = False

    def _draw_lang_pill(self):
        c = self._lang_canvas
        c.delete("all")
        w  = self._lang_pill_w
        h  = self._lang_pill_h
        cy = h // 2
        theme = self._theme
        transparent = theme["transparent"]

        r = LANG_PILL_RADIUS
        x1, y1, x2, y2 = 1, 1, w - 1, h - 1
        pts = [
            x1+r, y1, x2-r, y1, x2, y1,
            x2, y1+r, x2, y2-r, x2, y2,
            x2-r, y2, x1+r, y2, x1, y2,
            x1, y2-r, x1, y1+r, x1, y1,
        ]

        # 1. Pill background (no border yet)
        c.create_polygon(pts, fill=theme["bg"], outline="", smooth=True)

        # 2. Abbreviation text — sequential animation: phase 1 old exits, phase 2 new enters
        lang_code = LANGUAGES[self._lang_idx][0]
        lang_abbr = lang_code.capitalize()
        lang_t = min(1.0, (time.time() - self._lang_anim_start) / self._lang_anim_dur)
        SLIDE  = cy - 3
        font   = ("Segoe UI", 11)

        if lang_t < 0.5:
            t2    = lang_t * 2.0
            ease  = 1.0 - (1.0 - t2) ** 3
            old_y = cy - int(self._lang_anim_dir * SLIDE * ease)
            c.create_text(w // 2, old_y,
                          text=self._lang_anim_prev_code.capitalize(),
                          fill=theme["text_active"], font=font, anchor="center")
        elif lang_t < 1.0:
            t2    = (lang_t - 0.5) * 2.0
            ease  = 1.0 - (1.0 - t2) ** 3
            new_y = cy + int(self._lang_anim_dir * SLIDE * (1.0 - ease))
            c.create_text(w // 2, new_y,
                          text=lang_abbr,
                          fill=theme["text_active"], font=font, anchor="center")
        else:
            c.create_text(w // 2, cy,
                          text=lang_abbr,
                          fill=theme["text_active"], font=font, anchor="center")

        # 3. Transparent masks at top and bottom to clip text overflow
        c.create_rectangle(0, 0, w, 3, fill=transparent, outline="")
        c.create_rectangle(0, h - 3, w, h, fill=transparent, outline="")

        # 4. Border drawn last so the masks don't overwrite it
        c.create_polygon(pts, fill="", outline=theme["border"],
                         width=BORDER_WIDTH, smooth=True)

    def _on_lang_motion(self, event):
        pass  # no hover UI without arrows

    def _on_lang_leave(self, event):
        pass  # no hover UI without arrows

    def _on_lang_click(self, event):
        if event.x < self._lang_pill_w // 2:
            self._set_language(self._lang_idx - 1)   # left half = previous
        else:
            self._set_language(self._lang_idx + 1)   # right half = next

    def _on_lang_scroll(self, event):
        if event.delta > 0:
            self._set_language(self._lang_idx - 1)
        else:
            self._set_language(self._lang_idx + 1)

    def _set_language(self, idx: int):
        new_idx = idx % len(LANGUAGES)
        if new_idx == self._lang_idx:
            return
        n = len(LANGUAGES)
        diff = (new_idx - self._lang_idx) % n
        self._lang_anim_dir   = +1 if diff <= n // 2 else -1
        self._lang_anim_prev_code = LANGUAGES[self._lang_idx][0]
        self._lang_anim_start = time.time()
        self._lang_idx = new_idx
        if self._on_language_change:
            self._on_language_change(LANGUAGES[new_idx][0])

    def _set_model(self, model_size: str):
        new_target = 1 if model_size == "medium" else 0
        if new_target == self._toggle_target:
            return
        self._toggle_anim_from  = self._toggle_pos
        self._toggle_anim_start = time.time()
        self._toggle_target     = new_target
        if self._on_model_change:
            self._on_model_change(model_size)

    def _quit_action(self):
        """Start the collapse animation; shutdown fires 0.5s after bar is fully retracted."""
        self._hide_notification_immediately()
        self._hide_context_menu()
        self._exit_anim = True
        self.minimize()

    def _hide_notification_immediately(self):
        """Hide the notification pill instantly (no fade)."""
        self._notif_alpha = 0.0
        self._notif_target_alpha = 0.0
        self._notif_visible = False
        try:
            self._notif_win.withdraw()
        except tk.TclError:
            pass

    def _do_quit(self):
        """Hide all windows and fire the quit callback."""
        try:
            self.root.withdraw()
            self._notif_win.withdraw()
            self._menu_win.withdraw()
            self._lang_win.withdraw()
        except tk.TclError:
            pass
        if self._on_quit:
            self._on_quit()

    def _draw_menu_content(self):
        """Redraw the context menu pill canvas."""
        c = self._menu_canvas
        c.delete("all")
        w  = self._menu_width
        h  = self._menu_height
        cy = h // 2
        theme = self._theme

        # Pill background
        self._create_menu_round_rect(
            1, 1, w - 1, h - 1,
            radius=WIN_NOTIF_RADIUS,
            fill=theme["bg"],
            outline=theme["border"],
            width=BORDER_WIDTH,
        )

        def hover_color(base, t, target=None):
            """Interpoliert hex-Farbe base → target (Standard: text_active) mit Faktor t."""
            if t < 0.01:
                return base
            a = (target or theme["text_active"]).lstrip('#')
            b = base.lstrip('#')
            r = int(int(b[0:2],16) + (int(a[0:2],16) - int(b[0:2],16)) * t)
            g = int(int(b[2:4],16) + (int(a[2:4],16) - int(b[2:4],16)) * t)
            v = int(int(b[4:6],16) + (int(a[4:6],16) - int(b[4:6],16)) * t)
            return f"#{r:02x}{g:02x}{v:02x}"

        # ── "Small" label ────────────────────────────────────────────
        if self._toggle_target == 0:   # Small aktiv → grüner Tint auf Hover
            _small_fill = hover_color(theme["text_active"], self._menu_hover_small * 0.25, target=theme["idle"])
        else:                           # Small inaktiv → statisch
            _small_fill = theme["text_dim"]
        c.create_text(
            self._menu_small_lx, cy,
            text="Small",
            fill=_small_fill,
            font=("Segoe UI", 9),
            anchor="w",
        )

        # ── Toggle (PIL-gerenderter Track + Knob mit Antialiasing) ──
        tx = self._menu_toggle_x
        ty = cy - TOGGLE_TRACK_H // 2

        track_img = self._toggle_img_on if self._toggle_target == 1 else self._toggle_img_off
        c.create_image(tx, ty, anchor="nw", image=track_img)

        travel  = TOGGLE_TRACK_W - TOGGLE_KNOB_D - TOGGLE_PAD * 2
        knob_cx = int(tx + TOGGLE_PAD + TOGGLE_KNOB_D // 2 + travel * self._toggle_pos)
        P       = self._toggle_knob_pad
        extra_w = int(self._toggle_knob_stretch * self._toggle_knob_max_extra)
        extra_w = max(0, min(extra_w, self._toggle_knob_max_extra))

        # Stretch niemals über den Track-Rand hinaus
        track_right = tx + TOGGLE_TRACK_W - TOGGLE_PAD
        track_left  = tx + TOGGLE_PAD
        if self._toggle_drag_dir >= 0:
            # Stretch nach rechts: rechter Rand des Knobs = knob_cx + D//2 + extra_w
            max_right = track_right - (knob_cx + TOGGLE_KNOB_D // 2)
            extra_w   = max(0, min(extra_w, max_right))
            img_x     = knob_cx - TOGGLE_KNOB_D // 2 - P
        else:
            # Stretch nach links: linker Rand = knob_cx - D//2 - extra_w
            max_left = (knob_cx - TOGGLE_KNOB_D // 2) - track_left
            extra_w  = max(0, min(extra_w, max_left))
            Wk       = TOGGLE_KNOB_D + extra_w
            img_x    = knob_cx + TOGGLE_KNOB_D // 2 - Wk - P

        knob_img = self._toggle_knob_imgs[extra_w]
        c.create_image(img_x, cy - TOGGLE_KNOB_D // 2 - P, anchor="nw", image=knob_img)

        # ── "Medium" label ───────────────────────────────────────────
        if self._toggle_target == 1:   # Medium aktiv → grüner Tint auf Hover
            _medium_fill = hover_color(theme["text_active"], self._menu_hover_medium * 0.35, target=theme["idle"])
        else:                           # Medium inaktiv → statisch
            _medium_fill = theme["text_dim"]
        c.create_text(
            self._menu_medium_lx, cy,
            text="Medium",
            fill=_medium_fill,
            font=("Segoe UI", 9),
            anchor="w",
        )

        # ── Vertical divider ─────────────────────────────────────────
        dvx = self._menu_divider_x
        c.create_line(dvx, 7, dvx, h - 7, fill=theme["border"], width=1)

        # ── Beenden button ───────────────────────────────────────────
        c.create_text(
            self._menu_btn_cx, cy,
            text="Beenden",
            fill=hover_color(theme["text_active"], self._menu_hover_beenden * 0.35,
                             target=theme["idle"]),
            font=("Segoe UI", 9),
            anchor="center",
        )

    def _create_menu_round_rect(self, x1, y1, x2, y2, radius=18, **kwargs):
        points = [
            x1+radius, y1, x2-radius, y1, x2, y1,
            x2, y1+radius, x2, y2-radius, x2, y2,
            x2-radius, y2, x1+radius, y2, x1, y2,
            x1, y2-radius, x1, y1+radius, x1, y1
        ]
        return self._menu_canvas.create_polygon(points, smooth=True, **kwargs)

    # ── Public API ──────────────────────────────────────────────────
    def update_volume(self, rms: float):
        self._volume = max(0.0, min(1.0, rms * 8.0))

    def update_status(self, status: str):
        self._status = status

    def set_recording(self, recording: bool):
        self._recording = recording

    def set_busy(self, busy: bool):
        """Set external busy flag (e.g. to keep the UI open while typing)."""
        self._is_busy = busy

    def set_selected_model(self, model_size: str):
        """Update the toggle to reflect model_size without firing the callback."""
        self._toggle_target = 1 if model_size == "medium" else 0
        self._toggle_pos    = float(self._toggle_target)
        if self._menu_visible:
            self._draw_menu_content()

    def set_selected_language(self, language: str):
        """Update the language display without firing the callback."""
        lang_codes = [code for code, _ in LANGUAGES]
        if language in lang_codes:
            self._lang_idx = lang_codes.index(language)

    def update(self):
        self.root.update_idletasks()
        self.root.update()

    # ── Audio feedback ──────────────────────────────────────────────
    @staticmethod
    def _make_click(sr: int, duration: float,
                    noise_decay: float, tone_hz: float, tone_decay: float,
                    noise_mix: float, seed: int) -> np.ndarray:
        """Mechanical click = noise snap + tonal body, both with exponential decay."""
        n   = int(duration * sr)
        t   = np.linspace(0, duration, n, endpoint=False, dtype=np.float32)
        rng = np.random.RandomState(seed)
        snap = rng.randn(n).astype(np.float32) * np.exp(-t * noise_decay)
        body = np.sin(2 * np.pi * tone_hz * t)  * np.exp(-t * tone_decay)
        raw  = snap * noise_mix + body * (1.0 - noise_mix)
        return (raw / np.max(np.abs(raw)) * 0.5).astype(np.float32)

    def play_start_sound(self):
        """Mechanical click on recording start — 9 ms."""
        if not self._click_sounds_enabled:
            return
        try:
            signal = self._make_click(
                sr=44100, duration=0.009,
                noise_decay=850, tone_hz=1000, tone_decay=420,
                noise_mix=0.78, seed=1,
            )
            sd.play(signal, samplerate=44100)
        except Exception as e:
            logger.warning("play_start_sound failed: %s", e)

    def play_stop_sound(self):
        """Mechanical click on recording stop — 11 ms."""
        if not self._click_sounds_enabled:
            return
        try:
            signal = self._make_click(
                sr=44100, duration=0.011,
                noise_decay=650, tone_hz=700, tone_decay=300,
                noise_mix=0.72, seed=2,
            )
            sd.play(signal, samplerate=44100)
        except Exception as e:
            logger.warning("play_stop_sound failed: %s", e)

    def destroy(self):
        try:
            self._menu_win.destroy()
        except tk.TclError:
            pass
        try:
            self._notif_win.destroy()
        except tk.TclError:
            pass
        try:
            self.root.destroy()
            logger.info("Window destroyed")
        except tk.TclError:
            pass

    @property
    def is_minimized(self) -> bool:
        """Returns True if the UI is currently in its small (minimized) state."""
        return self._is_minimized

    @property
    def is_auto_expanded(self) -> bool:
        """Returns True if the UI is open only because of a hotkey auto-expand.
        In this case it should be treated as 'was minimized' for restore purposes."""
        return not self._is_minimized and self._auto_close
