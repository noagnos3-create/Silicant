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

Supports (hotkey: Shift + Win):
  • Hold-to-talk:   Hold both keys        → record while held
  • Tap-to-toggle:  Tap both keys briefly → start, tap again → stop

Windows shortcuts that merely contain Shift + Win (e.g. Win+Shift+S) must not
trigger Silicant.  The hotkey is therefore confirmed only once the keys are
released again or have been held for CONFIRM_DELAY without a further key:

  on_prepare  Shift + Win went down — may still turn into a shortcut
  on_start    confirmed: this really is the Silicant hotkey
  on_cancel   a further key was pressed: it was a shortcut, drop everything
  on_stop     recording finished normally

Uses pynput's keyboard Listener running on its own thread.
Integrates with asyncio via loop.call_soon_threadsafe().
"""

import asyncio
import ctypes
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

# ── Timing (seconds) ────────────────────────────────────────────────────
CONFIRM_DELAY   = 0.25  # Held this long without a further key → hotkey confirmed
TAP_THRESHOLD   = 0.4   # Released earlier than this → toggle mode
SHORTCUT_WINDOW = 1.5   # A further key within this time still cancels a hold
STALE_AFTER     = 1.0   # Older key-down events are verified before being trusted

# ── Keys ────────────────────────────────────────────────────────────────
HOTKEY    = frozenset({"shift", "win"})
MODIFIERS = frozenset({"shift", "win", "ctrl", "alt"})

_VK_CODES = {"shift": (0x10,), "win": (0x5B, 0x5C), "ctrl": (0x11,), "alt": (0x12,)}
_VK_L = 0x4C

# ── States ──────────────────────────────────────────────────────────────
IDLE          = "idle"
PENDING_START = "pending_start"  # Hotkey down, not confirmed yet
HOLD          = "hold"           # Recording while the keys are held
TOGGLE        = "toggle"         # Recording hands-free
PENDING_STOP  = "pending_stop"   # Hotkey down again during TOGGLE, not confirmed yet

_user32 = ctypes.WinDLL("user32")
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short


def _is_physically_down(name: str) -> bool:
    """Ask Windows whether a modifier key is held down right now."""
    return any(_user32.GetAsyncKeyState(vk) & 0x8000 for vk in _VK_CODES[name])


class HotkeyManager:
    """
    Listens for the global hotkey and fires callbacks.

    Parameters
    ----------
    loop : asyncio.AbstractEventLoop
        The main asyncio event loop (used for thread-safe callback dispatch).
    on_start : callable
        Called (on the event loop) when the hotkey is confirmed.
    on_stop : callable
        Called (on the event loop) when recording should stop.
    on_prepare : callable
        Called (on the event loop) as soon as the hotkey goes down, before it
        is confirmed.  Always followed by either on_start or on_cancel.
    on_cancel : callable
        Called (on the event loop) when the hotkey turned out to be part of
        another shortcut.  May also follow on_start (see SHORTCUT_WINDOW).
    """

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        on_start=None,
        on_stop=None,
        on_prepare=None,
        on_cancel=None,
    ):
        if loop is None:
            raise ValueError("[HotkeyManager] Event loop must not be None")

        self._loop = loop
        self._on_start = on_start
        self._on_stop = on_stop
        self._on_prepare = on_prepare
        self._on_cancel = on_cancel

        # Protects all state below: key events arrive on the listener thread,
        # confirmations on a timer thread.
        self._lock = threading.Lock()

        # Modifier keys that are down → time of their latest key-down event
        self._pressed: dict[str, float] = {}

        self._state = IDLE
        self._combo_down = False        # True from hotkey down until one key is released
        self._press_start_time = 0.0    # When the hotkey went down
        self._confirm_timer: threading.Timer | None = None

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
    def _on_press(self, key, injected=False):
        try:
            with self._lock:
                norm = self._normalise(key)

                if norm in MODIFIERS:
                    self._pressed[norm] = time.monotonic()

                if norm in HOTKEY:
                    # _combo_down also filters the keyboard's auto-repeat
                    if not self._combo_down and HOTKEY <= self._pressed.keys():
                        self._hotkey_down(norm)
                    return

                # Any other key.  Text typed by Silicant itself arrives here as
                # well (flagged as injected) and must not count as a key press.
                if injected:
                    return

                if self._combo_down:
                    self._other_key_during_hotkey(norm)

                if "win" in self._pressed and getattr(key, "vk", None) == _VK_L:
                    # Win+L locks the PC: the lock screen swallows the releases,
                    # so the keys would be remembered as pressed forever.
                    self._pressed.clear()
                    if self._combo_down:
                        self._combo_down = False
                        self._hotkey_up()

        except Exception as e:
            logger.error("Error in _on_press: %s", e, exc_info=True)

    def _on_release(self, key, injected=False):
        try:
            with self._lock:
                norm = self._normalise(key)
                self._pressed.pop(norm, None)

                if norm in HOTKEY and self._combo_down:
                    self._combo_down = False
                    self._hotkey_up()

        except Exception as e:
            logger.error("Error in _on_release: %s", e, exc_info=True)

    # ── State machine (always called while self._lock is held) ──────
    def _hotkey_down(self, last_key: str):
        """Both hotkey keys are down for the first time since the last release."""
        now = time.monotonic()

        # The release of a key can be missed (lock screen, admin windows).  If the
        # other key went down long ago, ask Windows whether it really still is.
        # Recent events are trusted: a quick tap may already be over by now.
        for name in HOTKEY - {last_key}:
            if now - self._pressed[name] > STALE_AFTER and not _is_physically_down(name):
                logger.info("Ignoring stale '%s' key (release was missed)", name)
                del self._pressed[name]
                return

        self._combo_down = True

        # Ctrl/Alt held as well → a different shortcut (e.g. Ctrl+Win+Shift+B)
        for name in ("ctrl", "alt"):
            if name in self._pressed:
                if _is_physically_down(name):
                    logger.info("Hotkey ignored — '%s' is held as well", name)
                    return
                del self._pressed[name]

        self._press_start_time = now
        if self._state == IDLE:
            self._state = PENDING_START
            self._fire(self._on_prepare)
            self._start_confirm_timer()
        elif self._state in (TOGGLE, HOLD):
            # HOLD is only possible here if the release was missed
            self._state = PENDING_STOP
            self._start_confirm_timer()

    def _hotkey_up(self):
        """One of the hotkey keys was released."""
        # Released before the timer fired: a tap, no other key was involved
        self._confirm()

        if self._state == HOLD:
            duration = time.monotonic() - self._press_start_time
            if duration < TAP_THRESHOLD:
                self._state = TOGGLE
                logger.info("Tap detected (%.2fs) — entered Toggle mode", duration)
            else:
                self._state = IDLE
                self._fire(self._on_stop)
                logger.info("Hold released (%.2fs) — recording stopped", duration)

    def _confirm(self):
        """No further key was pressed: this is the Silicant hotkey."""
        self._cancel_confirm_timer()
        if self._state == PENDING_START:
            self._state = HOLD
            self._fire(self._on_start)
            logger.info("Recording started (Hold/Toggle pending)")
        elif self._state == PENDING_STOP:
            self._state = IDLE
            self._fire(self._on_stop)
            logger.info("Toggle tap — recording stopped")

    def _other_key_during_hotkey(self, name: str):
        """Shift + Win is held and a further key goes down: another shortcut."""
        if self._state == PENDING_STOP:
            # e.g. a screenshot while dictating hands-free — keep recording
            self._cancel_confirm_timer()
            self._state = TOGGLE
            logger.info("Other shortcut — recording continues")
        elif self._state == PENDING_START or (
            self._state == HOLD
            and time.monotonic() - self._press_start_time < SHORTCUT_WINDOW
        ):
            self._cancel_confirm_timer()
            self._state = IDLE
            self._fire(self._on_cancel)
            logger.info("Other shortcut — recording cancelled")
        # Later than SHORTCUT_WINDOW: the user is dictating, so a key pressed by
        # accident must not throw away what was said.

    # ── Confirmation timer ──────────────────────────────────────────
    def _start_confirm_timer(self):
        self._cancel_confirm_timer()
        timer = threading.Timer(CONFIRM_DELAY, lambda: self._on_confirm_timer(timer))
        timer.daemon = True
        self._confirm_timer = timer
        timer.start()

    def _cancel_confirm_timer(self):
        if self._confirm_timer is not None:
            self._confirm_timer.cancel()
            self._confirm_timer = None

    def _on_confirm_timer(self, timer):
        """Runs on the timer thread."""
        with self._lock:
            if timer is self._confirm_timer:   # not cancelled in the meantime
                self._confirm()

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
        with self._lock:
            self._cancel_confirm_timer()
        try:
            if self._listener is not None:
                self._listener.stop()
                self._listener = None
        except Exception as e:
            logger.warning("Error stopping listener: %s", e)
            self._listener = None

    @property
    def is_recording(self) -> bool:
        return self._state in (HOLD, TOGGLE, PENDING_STOP)
