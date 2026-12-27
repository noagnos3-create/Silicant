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
text_injector.py — Injects recognised text at the cursor position.

Strategy: Use Win32 SendInput with KEYEVENTF_UNICODE to accurately
inject text regardless of keyboard layout.

Characters are sent one-by-one with a small inter-key delay so
every target application (Notepad, browsers, Word…) can keep up.

All keyboard operations are serialised through a single background
worker thread via a queue so concurrent Whisper updates never
interleave.
"""

import random
import time
import threading
import queue
import ctypes
from ctypes import wintypes

from logger import get_logger, TRANSCRIBED

logger = get_logger("text_injector")


# ── Win32 types ─────────────────────────────────────────────────────
try:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
except OSError as e:
    raise RuntimeError(f"[TextInjector] Cannot load user32.dll: {e}") from e

# ULONG_PTR alias — pointer-sized unsigned int (8 bytes on 64-bit Windows)
PUL = ctypes.POINTER(ctypes.c_ulong)

class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk",         ctypes.c_ushort),
        ("wScan",       ctypes.c_ushort),
        ("dwFlags",     ctypes.c_ulong),
        ("time",        ctypes.c_ulong),
        ("dwExtraInfo", PUL),           # ULONG_PTR — pointer-sized!
    ]

class _InputUnion(ctypes.Union):
    _fields_ = [
        ("ki", KEYBDINPUT),
        ("_pad", ctypes.c_byte * 28),   # largest member (MOUSEINPUT) is 28 bytes
    ]

class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_ulong),
        ("_u",   _InputUnion),
    ]

# Declare correct argtypes for SendInput
user32.SendInput.argtypes = [ctypes.c_uint, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype  = ctypes.c_uint

logger.debug(
    "INPUT size: %d bytes (expected 28 on 32-bit or 40 on 64-bit)",
    ctypes.sizeof(INPUT)
)

INPUT_KEYBOARD    = 1
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_KEYUP   = 0x0002
VK_BACK           = 0x08

# Delay between consecutive Backspace strokes.
# Increase if deletions are dropped in specific apps.
BACKSPACE_DELAY = 0.012   # 12 ms


def _send_one_key(vk: int = 0, scan: int = 0, flags: int = 0):
    """Send a single key-down + key-up pair via SendInput."""
    pair = (INPUT * 2)()

    pair[0].type          = INPUT_KEYBOARD
    pair[0]._u.ki.wVk     = vk
    pair[0]._u.ki.wScan   = scan
    pair[0]._u.ki.dwFlags = flags
    pair[0]._u.ki.time    = 0

    pair[1].type          = INPUT_KEYBOARD
    pair[1]._u.ki.wVk     = vk
    pair[1]._u.ki.wScan   = scan
    pair[1]._u.ki.dwFlags = flags | KEYEVENTF_KEYUP
    pair[1]._u.ki.time    = 0

    sent = user32.SendInput(2, pair, ctypes.sizeof(INPUT))
    if sent != 2:
        err = ctypes.get_last_error()
        logger.warning("SendInput sent %d/2 events (error %d)", sent, err)


def _send_backspaces(count: int):
    """Delete `count` characters by sending individual Backspace strokes."""
    for _ in range(count):
        _send_one_key(vk=VK_BACK)
        time.sleep(BACKSPACE_DELAY)


def _send_unicode_string_dynamic(text: str, q: queue.Queue):
    """
    Type `text` verbatim, one UTF-16 code unit at a time.
    Uses human-like random delays, but speeds up instantly to 0 delay
    if there are pending items in the queue (burst mode).
    """
    if not text:
        return
    utf16_bytes = text.encode("utf-16-le")
    for i in range(0, len(utf16_bytes), 2):
        unit = int.from_bytes(utf16_bytes[i:i+2], "little")
        _send_one_key(scan=unit, flags=KEYEVENTF_UNICODE)

        # Dynamic delay check
        if q.empty():
            # Human-like typing delay for live updates
            delay = random.uniform(0.01, 0.03)
            time.sleep(delay)
        else:
            # Fast-typing mode: still sequential but rapid (110 cps)
            # so it looks like typing, not a paste (like Ctrl+V).
            time.sleep(0.009)


# ── Sentinel ────────────────────────────────────────────────────────
_STOP = object()
_NEW_SESSION = object()


class TextInjector:
    """
    Receives finalized transcription segments and types them out live
    at the cursor position with human-like delays.

    Live corrections via backspaces are completely removed. The injector
    only types out high-confidence finalized text blocks.

    All SendInput calls run on a single serialised background thread
    so concurrent Whisper updates never interleave.
    """

    def __init__(self):
        self._q: queue.Queue = queue.Queue()
        self._last_char: str = ""   # To check for smart spacing
        self._worker = threading.Thread(
            target=self._injection_worker,
            name="TextInjector-Worker",
            daemon=True,
        )
        self._worker.start()
        self._is_busy = False # True while worker is typing
        logger.info("Worker thread started")

    # ── Public API ──────────────────────────────────────────────────

    def inject_final_block(self, text: str):
        """
        Enqueue a finalized transcription block to be typed.
        Safe to call from any thread.
        """
        if not text:
            return
        self._q.put(text)

    def finalize(self):
        """
        Block (on the calling thread) until all queued injections are
        flushed.

        Call via asyncio.to_thread so the event loop stays responsive.
        """
        done = threading.Event()
        self._q.put(done)       # worker signals this after it finishes pending items
        done.wait(timeout=15.0)

    def reset(self):
        """Clear the spacing state at the start of a new recording session.

        Runs through the queue so that text of the previous session which is
        still waiting to be typed is completed first instead of being lost.
        """
        self._q.put(_NEW_SESSION)

    def shutdown(self):
        """Stop the worker thread cleanly on app exit."""
        self._q.put(_STOP)
        self._worker.join(timeout=3.0)

    @property
    def is_busy(self) -> bool:
        """Returns True if there is pending text OR the worker is currently typing."""
        return not self._q.empty() or self._is_busy

    # ── Worker (runs on its own thread) ─────────────────────────────

    def _injection_worker(self):
        """
        Processes items from self._q one at a time:
          - str            → type the new final block at cursor
          - threading.Event → signal the event (finalize flush)
          - _NEW_SESSION   → forget the last typed character
          - _STOP          → exit the loop
        """
        while True:
            item = self._q.get()

            if item is _STOP:
                break

            if item is _NEW_SESSION:
                self._last_char = ""
                continue

            if isinstance(item, threading.Event):
                item.set()          # unblock finalize()
                continue

            self._is_busy = True
            new_text: str = item

            # ── Smart Spacing ────────────────────────────────────────
            # If the new text doesn't start with a space, and we already typed something,
            # and the last thing we typed wasn't a space, add a space.
            if self._last_char and not self._last_char.isspace() and not new_text.startswith(" "):
                # Do not add space if the first char is punctuation like .,!?
                # German/English typical punctuation that attaches to the previous word:
                if new_text[0] not in ".,!?:;":
                    new_text = " " + new_text

            # ── Type finalized text ──────────────────────────────────
            _send_unicode_string_dynamic(new_text, self._q)
            self._is_busy = False

            if new_text:
                self._last_char = new_text[-1]

            logger.log(TRANSCRIBED, "Injected: %s (%d chars)", new_text, len(new_text))
