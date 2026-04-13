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
hotkey_manager.py — Global hotkey detection for recording control.

Supports:
  • Hold-to-talk:  Hold  Shift + Win        → record while held

Uses pynput's keyboard Listener running on its own thread.
Integrates with asyncio via loop.call_soon_threadsafe().
"""

import asyncio
import threading
import time

from logger import get_logger

try:
    from pynput import keyboard
except ImportError:
    raise ImportError(
        "pynput is required. Install it with: pip install pynput"
    )

# Explicit imports of the Windows-specific pynput backends so PyInstaller
# bundles them. pynput loads these platform modules dynamically at runtime.
try:
    import pynput.keyboard._win32  # noqa: F401
    import pynput.mouse._win32     # noqa: F401
except ImportError:
    pass

logger = get_logger(__name__)


class HotkeyManager:
    """
    Listens for global hotkey combinations and fires callbacks.

    Parameters
    ----------
    loop : asyncio.AbstractEventLoop
        The main asyncio event loop (used for thread-safe callback dispatch).
    on_start : callable
        Called (on the event loop) when recording should start.
    on_stop : callable
        Called (on the event loop) when recording should stop.
    """

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        on_start=None,
        on_stop=None,
    ):
        if loop is None:
            raise ValueError("[HotkeyManager] Event loop must not be None")

        self._loop = loop
        self._on_start = on_start
        self._on_stop = on_stop

        # Protects _pressed and all derived state variables against concurrent
        # press/release callbacks (pynput serialises events in practice, but
        # the documentation does not guarantee it).
        self._lock = threading.Lock()

        # Currently pressed modifier keys
        self._pressed: set = set()

        # State tracking
        self._recording = False          # Current recording state
        self._hold_mode_active = False   # True while physical keys are being held
        self._toggle_mode_active = False # True if we are in toggle-to-talk mode
        self._press_start_time = 0.0     # Time when hotkey was achieved
        self._tap_threshold = 0.4        # Max duration for a "tap" (seconds)

        self._listener: keyboard.Listener | None = None

    # ── Key normalisation ───────────────────────────────────────────
    @staticmethod
    def _normalise(key) -> str:
        """Return a stable string for a key, regardless of left/right."""
        try:
            if hasattr(key, "name"):
                name = key.name.lower()
                # Merge left/right variants
                if name.startswith("ctrl"):
                    return "ctrl"
                if name.startswith("alt"):
                    return "alt"
                if name.startswith("cmd"):   # Windows key on pynput
                    return "win"
                if name.startswith("shift"):
                    return "shift"
                return name
            return str(key).lower()
        except Exception as e:
            logger.warning("Key normalisation failed: %s", e)
            return "unknown"

    # ── Listener callbacks ──────────────────────────────────────────
    def _on_press(self, key):
        try:
            with self._lock:
                norm = self._normalise(key)
                self._pressed.add(norm)

                # ── Hotkey Logic: Shift + Win ───────────────────────────
                if {"shift", "win"}.issubset(self._pressed):
                    if self._toggle_mode_active:
                        # If already in toggle mode, this second press stops it
                        self._toggle_mode_active = False
                        self._recording = False
                        self._fire(self._on_stop)
                        logger.info("Toggle tap — recording stopped")
                    elif not self._recording:
                        # Start initial recording (could become Hold or Toggle)
                        self._hold_mode_active = True
                        self._recording = True
                        self._press_start_time = time.time()
                        self._fire(self._on_start)
                        logger.info("Recording started (Hold/Toggle pending)")

        except Exception as e:
            logger.error("Error in _on_press: %s", e, exc_info=True)

    def _on_release(self, key):
        try:
            with self._lock:
                norm = self._normalise(key)

                # ── Release Logic ───────────────────────────────────────
                if self._hold_mode_active and norm in ("shift", "win"):
                    duration = time.time() - self._press_start_time
                    self._hold_mode_active = False

                    if duration < self._tap_threshold:
                        # Quick release: keep recording in toggle mode
                        self._toggle_mode_active = True
                        logger.info("Tap detected (%.2fs) — entered Toggle mode", duration)
                    else:
                        # Long press: stop recording on release
                        self._recording = False
                        self._fire(self._on_stop)
                        logger.info("Hold released (%.2fs) — recording stopped", duration)

                self._pressed.discard(norm)

        except Exception as e:
            logger.error("Error in _on_release: %s", e, exc_info=True)

    # ── Helpers ─────────────────────────────────────────────────────
    def _fire(self, callback):
        """Dispatch a callback onto the asyncio event loop."""
        if callback is not None:
            try:
                self._loop.call_soon_threadsafe(callback)
            except RuntimeError as e:
                logger.warning("Could not dispatch callback (event loop closed?): %s", e)

    # ── Public API ──────────────────────────────────────────────────
    def start(self):
        """Start the global keyboard listener in a daemon thread."""
        if self._listener is not None:
            logger.warning("Listener already running")
            return

        try:
            self._listener = keyboard.Listener(
                on_press=self._on_press,
                on_release=self._on_release,
            )
            self._listener.daemon = True
            self._listener.start()
            logger.info(
                "Listening for hotkeys — "
                "Hold Shift+Win: Hold-to-talk | Tap Shift+Win: Toggle mode"
            )
        except Exception as e:
            logger.error("Failed to start keyboard listener: %s", e, exc_info=True)

    def stop(self):
        """Stop the listener."""
        try:
            if self._listener is not None:
                self._listener.stop()
                self._listener = None
        except Exception as e:
            logger.warning("Error stopping listener: %s", e)
            self._listener = None

    @property
    def is_recording(self) -> bool:
        return self._recording
