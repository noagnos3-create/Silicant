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
  • Live voice visualizer: bars follow the sounds of the voice + microphone icon
  • Status indicator (idle checkmark / recording dots / loading spinner)
  • Draggable window
  • Settings menu (right click): language and off button
  • Scrolling anywhere on the overlay changes the language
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
from collections import deque
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

from logger import get_logger
from voice_levels import BAND_COUNT, FRAME_SEC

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
VIS_BAR_COUNT   = 2 * BAND_COUNT - 1   # mirrored: low sounds in the middle, high outside
VIS_BAR_WIDTH   = 3
VIS_BAR_SPACING = 3
VIS_HEIGHT_MAX  = 30
VIS_HEIGHT_MIN  = 3
VIS_STEPS       = 2     # pre-rendered bar images per pixel of height (smooth motion)
VIS_ATTACK_SEC  = 0.025 # how fast bars rise with the voice …
VIS_RELEASE_SEC = 0.11  # … and how gently they fall back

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

# Buttons of the settings menu: a row of square pills above the main pill
MENU_PILL_SIZE      = WIN_NOTIF_HEIGHT
MENU_PILL_RADIUS    = 16
MENU_ICON_SIZE      = 17
MENU_HOVER_STEPS    = 6     # pre-rendered colours between normal and hover
MENU_SCROLL_STAY    = 2.0   # seconds a menu opened by scrolling stays visible

LANG_ROW_HEIGHT     = 24    # distance between two languages while scrolling
LANG_SCROLL_SEC     = 0.07  # how quickly the display follows the wheel
WHEEL_NOTCH         = 120   # Windows: one notch of a mouse wheel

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

class MenuPill:
    """One square button of the settings menu, in a small window of its own.

    *draw(pill)* draws the content on the canvas, *on_click(event)* is called
    for a click. Scrolling is passed on to the overlay.
    """

    def __init__(self, ui, draw, on_click):
        self._ui = ui
        self._draw = draw
        self._on_click = on_click
        self._hover = 0.0          # 0 = normal, 1 = hover colour
        self._geometry = ""
        self.hovered = False

        self.win = tk.Toplevel(ui.root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.canvas = tk.Canvas(self.win, width=MENU_PILL_SIZE, height=MENU_PILL_SIZE,
                                highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Enter>", lambda _event: self._set_hovered(True))
        self.canvas.bind("<Leave>", lambda _event: self._set_hovered(False))
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<MouseWheel>", ui._on_scroll)
        self.apply_theme()

    def apply_theme(self):
        theme = self._ui._theme
        self.win.configure(bg=theme["transparent"])
        self.win.wm_attributes("-transparentcolor", theme["transparent"])
        self.win.attributes("-alpha", theme["alpha"])
        self.canvas.configure(bg=theme["transparent"])

    def place(self, x: int, y: int):
        geometry = f"{MENU_PILL_SIZE}x{MENU_PILL_SIZE}+{x}+{y}"
        if geometry != self._geometry:
            self._geometry = geometry
            self.win.geometry(geometry)

    def show(self):
        self._set_hovered(False)
        self.update()
        self.win.deiconify()
        self.win.lift()

    def hide(self):
        self._set_hovered(False)
        self.win.withdraw()

    def update(self):
        """Redraw; called every frame while the menu is visible."""
        self._hover += ((1.0 if self.hovered else 0.0) - self._hover) * 0.35
        c, theme, r, end = self.canvas, self._ui._theme, MENU_PILL_RADIUS, MENU_PILL_SIZE - 1
        c.delete("all")
        outline = [
            1 + r, 1, end - r, 1, end, 1, end, 1 + r, end, end - r, end, end,
            end - r, end, 1 + r, end, 1, end, 1, end - r, 1, 1 + r, 1, 1,
        ]
        c.create_polygon(outline, smooth=True, fill=theme["bg"], outline="")
        self._draw(self)
        # The border comes last, so that scrolling text never covers it
        c.create_polygon(outline, smooth=True, fill="", outline=theme["border"],
                         width=BORDER_WIDTH)
        c.create_line(0, 0, MENU_PILL_SIZE, 0, fill=theme["transparent"])   # above the border

    def draw_icon(self, images):
        step = round(self._hover * MENU_HOVER_STEPS)
        self.canvas.create_image(MENU_PILL_SIZE // 2, MENU_PILL_SIZE // 2,
                                 anchor="center", image=images[step])

    def _set_hovered(self, hovered: bool):
        self.hovered = hovered
        if not hovered:
            self._hover = 0.0

    def _on_release(self, event):
        # Releasing the button outside the pill does not count as a click
        if 0 <= event.x < MENU_PILL_SIZE and 0 <= event.y < MENU_PILL_SIZE:
            self._on_click(event)


class OverlayUI:
    """
    Pill-shaped, semi-transparent always-on-top overlay for Silicant.
    """

    def __init__(self, on_quit=None, on_language_change=None,
                 initial_language="de"):
        # ── Auto-detect Windows Dark / Light mode ────────────────────
        self._is_dark = _detect_dark_mode()
        self._theme = THEME_DARK if self._is_dark else THEME_LIGHT
        self._last_theme_check = 0.0   # Force check immediately on first frame
        mode_label = "Dark" if self._is_dark else "Light"
        logger.info("Detected Windows theme: %s Mode", mode_label)

        self._on_quit = on_quit
        self._on_language_change = on_language_change

        # Voice display: levels arrive in chunks and are played back evenly
        self._level_frames = deque()          # (time to show, levels per band)
        self._levels = [0.0] * BAND_COUNT     # levels to show right now
        self._bar_heights = [float(VIS_HEIGHT_MIN)] * VIS_BAR_COUNT
        self._last_vis_time = 0.0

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
            self.canvas.bind("<MouseWheel>", self._on_scroll)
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
            self._notif_canvas.bind("<MouseWheel>", self._on_scroll)

            # Font für genaue Pill-Breitenberechnung (einmalig erstellen)
            self._notif_font = tkfont.Font(family="Segoe UI", size=9)

            # ── Settings menu ───────────────────────────────────────
            self._menu_visible = False
            self._menu_close_at = None        # set if the menu closes by itself

            # Language: a wheel that turns smoothly to the selected entry.
            # The numbers keep counting, so that it turns on from the last to the first.
            codes = [code for code, _ in LANGUAGES]
            self._lang_target = codes.index(initial_language) if initial_language in codes else 0
            self._lang_pos = float(self._lang_target)
            self._last_lang_time = 0.0
            self._scroll_rest = 0

            self._render_menu_icons()
            self._power_pill = MenuPill(self, self._draw_power, self._on_power_click)
            self._lang_pill = MenuPill(self, self._draw_language, self._on_language_click)
            # From right to left
            self._menu_pills = (self._power_pill, self._lang_pill)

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
        self._render_bar_images()
        bar_x = 43 # Shifted 1px left for better visual weight (Mic gap: 21px)

        # Center the status indicator symmetrically between visualizer and right edge
        actual_vis_end = bar_x + (VIS_BAR_COUNT - 1) * (VIS_BAR_WIDTH + VIS_BAR_SPACING) + VIS_BAR_WIDTH
        self._status_cx = (actual_vis_end + WIN_WIDTH_MAX) // 2
        for i in range(VIS_BAR_COUNT):
            x = bar_x + (i * (VIS_BAR_WIDTH + VIS_BAR_SPACING))
            b = self.canvas.create_image(-100, -100, anchor="center", tags="fadeable")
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
        self._render_bar_images()
        self.canvas.itemconfig("splash", fill=self._theme["text_active"])
        # Update notification pill transparent color
        try:
            self._notif_win.configure(bg=transparent)
            self._notif_win.wm_attributes("-transparentcolor", transparent)
            self._notif_canvas.configure(bg=transparent)
        except tk.TclError:
            pass
        # Settings menu
        self._render_menu_icons()
        for pill in self._menu_pills:
            pill.apply_theme()

    @staticmethod
    def _to_photo(img):
        buf = BytesIO()
        img.save(buf, format='PNG')
        return tk.PhotoImage(data=base64.b64encode(buf.getvalue()))

    def _render_bar_images(self):
        """Pre-render the bars of the voice display: antialiased, rounded ends."""
        SCALE = 8
        color = self._theme["vis"]
        self._bar_images = []
        count = (VIS_HEIGHT_MAX - VIS_HEIGHT_MIN) * VIS_STEPS + 1
        # Odd height, so that the image is centred exactly on the middle line
        w, h = VIS_BAR_WIDTH, VIS_HEIGHT_MAX + 1
        for i in range(count):
            height = (VIS_HEIGHT_MIN + i / VIS_STEPS) * SCALE
            top = (h * SCALE - height) / 2
            mask = Image.new("L", (w * SCALE, h * SCALE), 0)
            ImageDraw.Draw(mask).rounded_rectangle(
                [0, top, w * SCALE - 1, top + height - 1],
                radius=w * SCALE / 2, fill=255,
            )
            img = Image.new("RGBA", (w, h), color)
            img.putalpha(mask.resize((w, h), Image.LANCZOS))
            self._bar_images.append(self._to_photo(img))

    def _render_menu_icons(self):
        """Pre-render the icon of the off button for each hover step."""
        self._power_images = self._render_icon(self._power_mask)

    def _render_icon(self, draw_mask):
        SCALE = 16
        size = MENU_ICON_SIZE * SCALE
        mask = Image.new("L", (size, size), 0)
        draw_mask(ImageDraw.Draw(mask), size)
        mask = mask.resize((MENU_ICON_SIZE, MENU_ICON_SIZE), Image.LANCZOS)
        images = []
        for step in range(MENU_HOVER_STEPS + 1):
            color = self._blend(self._theme["text_active"], self._theme["idle"],
                                step / MENU_HOVER_STEPS)
            img = Image.new("RGBA", mask.size, color)
            img.putalpha(mask)
            images.append(self._to_photo(img))
        return images

    @staticmethod
    def _power_mask(draw, size):
        """A ring with a gap at the top and a bar in it."""
        c = size / 2
        stroke = size * 0.118
        r = size / 2 - stroke / 2            # centre line of the ring
        cy = c + size * 0.01
        gap = 39                             # degrees left and right of the top
        outer = r + stroke / 2
        draw.arc([c - outer, cy - outer, c + outer, cy + outer],
                 start=-90 + gap, end=270 - gap, fill=255, width=round(stroke))
        for side in (-1, 1):                 # rounded ends of the ring
            a = math.radians(gap)
            x, y, e = c + side * r * math.sin(a), cy - r * math.cos(a), stroke / 2
            draw.ellipse([x - e, y - e, x + e, y + e], fill=255)
        bar = size * 0.078                   # half the width of the bar
        draw.rounded_rectangle([c - bar, 0, c + bar, size * 0.55], radius=bar, fill=255)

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
        # When the menu is open, a click on the bar closes it
        if self._menu_visible:
            self._hide_menu()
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
        self._hide_menu()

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

    def _draw_visualizer(self, t, is_visible):
        if self._splash_active:
            self.canvas.delete("vis_mic")
            for bar_id, _ in self._vis_bars:
                self.canvas.coords(bar_id, -100, -100)
            return

        self._draw_microphone(t)

        now = time.time()
        elapsed = min(now - self._last_vis_time, 0.1)
        self._last_vis_time = now
        while self._level_frames and self._level_frames[0][0] <= now:
            self._levels = self._level_frames.popleft()[1]

        rise = 1.0 - math.exp(-elapsed / VIS_ATTACK_SEC)
        fall = 1.0 - math.exp(-elapsed / VIS_RELEASE_SEC)
        middle = VIS_BAR_COUNT // 2

        for i, (bar_id, x) in enumerate(self._vis_bars):
            if self._recording:
                level = self._levels[abs(i - middle)]
                # A faint ripple shows that Silicant is listening during pauses
                ripple = 1.2 * (math.sin(t * 5.0 - abs(i - middle) * 0.9) + 1.0) * (1.0 - level)
                target = VIS_HEIGHT_MIN + ripple + level * (VIS_HEIGHT_MAX - VIS_HEIGHT_MIN)
            else:
                target = VIS_HEIGHT_MIN
            height = self._bar_heights[i]
            height += (target - height) * (rise if target > height else fall)
            self._bar_heights[i] = height = max(VIS_HEIGHT_MIN, min(VIS_HEIGHT_MAX, height))

            if is_visible:
                step = round((height - VIS_HEIGHT_MIN) * VIS_STEPS)
                self.canvas.itemconfig(bar_id, image=self._bar_images[step])
                self.canvas.coords(bar_id, x + VIS_BAR_WIDTH // 2, self._cy)
            else:
                self.canvas.coords(bar_id, -100, -100)   # hide completely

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

            if self._menu_visible:
                self._update_menu()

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

        # Position: above the main pill (or above the menu if it's open)
        w = self._notif_width
        x = self._anchor_x - w
        y = self._anchor_y - WIN_NOTIF_HEIGHT - WIN_NOTIF_GAP
        if self._menu_visible:
            y -= MENU_PILL_SIZE + WIN_NOTIF_GAP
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

    # ── Settings menu ───────────────────────────────────────────────
    def _on_right_click(self, event):
        """Expand the bar and open or close the settings menu."""
        self._hide_notification_immediately()
        self.expand(auto_close=False)
        if self._menu_visible and self._menu_close_at is None:
            self._hide_menu()
        else:
            self._show_menu()

    def _show_menu(self, stay: float | None = None):
        """Open the menu, for *stay* seconds or until the user closes it."""
        self._menu_close_at = None if stay is None else time.time() + stay
        if self._menu_visible:
            return
        self._menu_visible = True
        self._lang_pos = float(self._lang_target)
        self._place_menu()
        for pill in self._menu_pills:
            pill.show()

    def _hide_menu(self):
        self._menu_visible = False
        self._menu_close_at = None
        for pill in self._menu_pills:
            pill.hide()

    def _place_menu(self):
        """Keep the menu in place, also while the bar is being dragged."""
        y = self._anchor_y - MENU_PILL_SIZE - WIN_NOTIF_GAP
        for slot, pill in enumerate(self._menu_pills):
            pill.place(self._anchor_x - MENU_PILL_SIZE - slot * (MENU_PILL_SIZE + WIN_NOTIF_GAP), y)

    def _update_menu(self):
        """Called every frame while the menu is visible."""
        now = time.time()
        if self._menu_close_at is not None and now > self._menu_close_at:
            if any(pill.hovered for pill in self._menu_pills):
                self._menu_close_at = now + 1.0      # still in use
            else:
                self._hide_menu()
                return

        elapsed = min(now - self._last_lang_time, 0.1)
        self._last_lang_time = now
        distance = self._lang_target - self._lang_pos
        if abs(distance) < 0.01:
            self._lang_pos = float(self._lang_target)
        else:
            self._lang_pos += distance * (1.0 - math.exp(-elapsed / LANG_SCROLL_SEC))

        self._place_menu()
        for pill in self._menu_pills:
            pill.update()

    # ── Off button ──────────────────────────────────────────────────
    def _draw_power(self, pill):
        pill.draw_icon(self._power_images)

    def _on_power_click(self, _event):
        self._quit_action()

    # ── Language ────────────────────────────────────────────────────
    def _draw_language(self, pill):
        """The selected language; while scrolling the next one follows."""
        middle = MENU_PILL_SIZE // 2
        first = math.floor(self._lang_pos)
        for i in (first, first + 1):
            offset = i - self._lang_pos
            if abs(offset) < 1.0:
                pill.canvas.create_text(
                    middle, middle + round(offset * LANG_ROW_HEIGHT),
                    text=LANGUAGES[i % len(LANGUAGES)][0].capitalize(),
                    fill=self._blend(self._theme["text_active"], self._theme["bg"], abs(offset)),
                    font=("Segoe UI", 11), anchor="center",
                )

    def _on_language_click(self, event):
        # Left half = previous, right half = next
        self._turn_language(-1 if event.x < MENU_PILL_SIZE // 2 else 1)

    def _on_scroll(self, event):
        """Mouse wheel anywhere on the overlay: change the language."""
        if self._exit_anim:
            return
        # Touchpads send many small steps: add them up to whole notches
        if self._scroll_rest * event.delta < 0:
            self._scroll_rest = 0            # direction changed
        self._scroll_rest += event.delta
        notches = int(self._scroll_rest / WHEEL_NOTCH)
        if notches == 0:
            return
        self._scroll_rest -= notches * WHEEL_NOTCH
        if not self._menu_visible or self._menu_close_at is not None:
            self._show_menu(stay=MENU_SCROLL_STAY)   # never change it unseen
        self._turn_language(-notches)

    def _turn_language(self, steps: int):
        self._lang_target += steps
        if self._on_language_change:
            self._on_language_change(LANGUAGES[self._lang_target % len(LANGUAGES)][0])

    def _quit_action(self):
        """Start the collapse animation; shutdown fires 0.5s after bar is fully retracted."""
        self._hide_notification_immediately()
        self._hide_menu()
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
            for pill in self._menu_pills:
                pill.hide()
        except tk.TclError:
            pass
        if self._on_quit:
            self._on_quit()

    @staticmethod
    def _blend(base: str, target: str, t: float) -> str:
        """Mix two hex colours: t=0 → base, t=1 → target."""
        b, a = ([int(c[i:i + 2], 16) for i in (1, 3, 5)] for c in (base, target))
        return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(b, a))

    # ── Public API ──────────────────────────────────────────────────
    def update_levels(self, frames: list):
        """Queue voice levels (see voice_levels.py), one entry per FRAME_SEC."""
        now = time.time()
        due = max(now, self._level_frames[-1][0] + FRAME_SEC) if self._level_frames else now
        if due - now > 0.3:              # display fell behind: catch up
            self._level_frames.clear()
            due = now
        for levels in frames:
            self._level_frames.append((due, levels))
            due += FRAME_SEC

    def update_status(self, status: str):
        self._status = status

    def set_recording(self, recording: bool):
        self._recording = recording
        self._level_frames.clear()
        self._levels = [0.0] * BAND_COUNT

    def set_busy(self, busy: bool):
        """Set external busy flag (e.g. to keep the UI open while typing)."""
        self._is_busy = busy

    def update(self):
        self.root.update_idletasks()
        self.root.update()

    def destroy(self):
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
