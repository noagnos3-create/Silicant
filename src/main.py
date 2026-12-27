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
main.py — Async orchestrator for Silicant.

Wires all modules together:
  AudioRecorder → Transcriber → TextInjector
  HotkeyManager → start / stop recording
  OverlayUI     ← volume + status updates, model selection

Runs tkinter and asyncio cooperatively on the same thread.
"""

import asyncio
import ctypes
import os
import sys
import threading
import time
import tkinter as tk
import winreg
from pathlib import Path

# ── DPI-Awareness (vor tkinter-Init setzen) ──────────────────────────────────
# Ohne diese Einstellung liefert winfo_screenwidth/height auf Systemen mit
# skaliertem DPI (125 %, 150 %, 200 %) logische statt physische Pixel,
# wodurch das Overlay nicht korrekt am Bildschirmrand positioniert wird.
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)   # Per-Monitor DPI Aware v2
except Exception:
    pass  # Windows 8 oder älter: shcore.SetProcessDpiAwareness nicht verfügbar

from logger import get_logger, TRANSCRIBED, _LOG_FILE
from audio_recorder import AudioRecorder
from transcriber import MODEL_ID, MODEL_LABEL, StreamSession, Transcriber
from text_injector import TextInjector
from hotkey_manager import HotkeyManager
from overlay_ui import OverlayUI
import device_config

logger = get_logger("main")

_APP_NAME      = "Silicant"
_AUTOSTART_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_AUTOSTART_ARG = "--autostart"
_MUTEX_NAME    = "Global\\SilicantSingleInstance"

# Mutex-Handle als Modul-Variable halten — darf NICHT freigegeben werden,
# solange die App läuft (Garbage-Collector würde den Mutex sonst schließen).
_mutex_handle = None


def _acquire_single_instance_lock() -> bool:
    """Erstellt einen systemweiten Mutex.

    Gibt True zurück wenn diese Instanz die einzige ist,
    False wenn bereits eine andere Instanz läuft.
    """
    global _mutex_handle
    _mutex_handle = ctypes.windll.kernel32.CreateMutexW(None, False, _MUTEX_NAME)
    ERROR_ALREADY_EXISTS = 183
    return ctypes.windll.kernel32.GetLastError() != ERROR_ALREADY_EXISTS


def _register_autostart() -> None:
    """Trägt Silicant in die Windows-Registry ein, damit es bei jedem Login startet.

    Der Eintrag lautet:  "C:\\...\\Silicant.exe" --autostart
    Das Flag --autostart ermöglicht beim nächsten Start die 5-s-Verzögerung.

    Gilt nur für die fertige EXE. Beim Start aus dem Quellcode wäre
    sys.executable die python.exe — der Eintrag wäre kaputt und würde den
    einer installierten Silicant.exe überschreiben.
    """
    if not getattr(sys, "frozen", False):
        logger.info("Running from source — autostart left untouched")
        return
    try:
        exe = sys.executable  # Im PyInstaller-Build: Pfad zur Silicant.exe
        value = f'"{exe}" {_AUTOSTART_ARG}'
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            _AUTOSTART_KEY,
            0,
            winreg.KEY_SET_VALUE,
        )
        winreg.SetValueEx(key, _APP_NAME, 0, winreg.REG_SZ, value)
        winreg.CloseKey(key)
        logger.info("Autostart registered: %s", value)
    except Exception as e:
        logger.warning("Could not register autostart: %s", e)


def _unregister_autostart() -> None:
    """Entfernt den Autostart-Eintrag aus der Registry.

    Wird aufgerufen wenn der Benutzer die App manuell beendet,
    damit sie beim nächsten Login nicht unerwünscht neu startet.

    Beim Start aus dem Quellcode passiert nichts, sonst würde der Eintrag
    einer installierten Silicant.exe gelöscht.
    """
    if not getattr(sys, "frozen", False):
        return
    try:
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            _AUTOSTART_KEY,
            0,
            winreg.KEY_SET_VALUE,
        )
        winreg.DeleteValue(key, _APP_NAME)
        winreg.CloseKey(key)
        logger.info("Autostart unregistered (user quit)")
    except FileNotFoundError:
        pass  # Eintrag existierte nicht — kein Problem
    except Exception as e:
        logger.warning("Could not unregister autostart: %s", e)


MODEL_INFO_SEC = 1.3   # how long "… geladen" is shown

# Path to bundled resources (icons, images) embedded in the EXE.
# In dev: directory of this .py file.
# PyInstaller --onefile: sys._MEIPASS (temp extraction dir).
# PyInstaller --onedir:  directory next to the executable.
BASE = Path(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))))


class SilicantApp:
    """
    Main application that ties every module together.
    """

    def __init__(self):
        logger.info("Initializing SilicantApp …")

        try:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
        except Exception as e:
            logger.error("Failed to create event loop: %s", e, exc_info=True)
            raise

        self._audio_queue: asyncio.Queue = asyncio.Queue()
        self._transcribe_task: asyncio.Task | None = None
        self._session: StreamSession | None = None   # Current or most recent recording
        self._awaiting_confirm = False               # Hotkey down, not confirmed yet
        self._deferred_mic_error: str | None = None  # Mic error during that time
        self._mic_error_visible = False
        self._shutting_down = False
        self._was_minimized = False

        # ── Modules ─────────────────────────────────────────────────
        _ui_initial_language = device_config.get_selected_language()

        # UI (must be created first — tkinter root is needed)
        try:
            self.ui = OverlayUI(
                on_quit=self._user_initiated_quit,
                on_language_change=self._on_language_change,
                initial_language=_ui_initial_language,
            )
        except Exception as e:
            logger.error("Failed to create overlay UI: %s", e, exc_info=True)
            raise

        # Text injection
        try:
            self.injector = TextInjector()
        except Exception as e:
            logger.error("Failed to create text injector: %s", e, exc_info=True)
            raise

        try:
            self.transcriber = Transcriber(
                on_partial=self._on_partial,
                on_final=self._on_final,
                on_status=self._on_status,
                on_error=self._on_transcriber_error,
                language=_ui_initial_language,
            )
        except Exception as e:
            logger.error("Failed to create transcriber: %s", e, exc_info=True)
            raise

        # Audio recorder
        try:
            self.recorder = AudioRecorder(
                loop=self._loop,
                audio_queue=self._audio_queue,
                on_levels=self._on_levels,
                on_error=self._on_mic_error,
                on_ready=self._on_mic_ready,
            )
        except Exception as e:
            logger.error("Failed to create audio recorder: %s", e, exc_info=True)
            raise

        # Hotkey manager
        try:
            self.hotkeys = HotkeyManager(
                loop=self._loop,
                on_start=self._start_recording,
                on_stop=self._stop_recording,
                on_prepare=self._prepare_recording,
                on_cancel=self._cancel_recording,
            )
        except Exception as e:
            logger.error("Failed to create hotkey manager: %s", e, exc_info=True)
            raise

        logger.info("All modules initialized")

    # ── Callbacks ───────────────────────────────────────────────────
    def _on_levels(self, frames: list):
        """Forward the voice levels to the overlay UI."""
        try:
            self.ui.update_levels(frames)
        except Exception as e:
            logger.warning("_on_levels error: %s", e)

    def _on_mic_error(self, msg: str):
        """Called by the recorder when the microphone is unavailable."""
        if self._awaiting_confirm:
            self._deferred_mic_error = msg   # shown once the hotkey is confirmed
        elif self._session_active:
            self._show_mic_error(msg)

    def _show_mic_error(self, msg: str):
        """Show a persistent notification when the microphone is unavailable."""
        try:
            self.ui.show_notification(msg, persistent=True)
            self._mic_error_visible = True
        except Exception as e:
            logger.warning("_show_mic_error: failed to show notification: %s", e)

    def _on_mic_ready(self):
        """Hide the mic-error notification once the microphone opens successfully."""
        if not self._mic_error_visible:
            return   # never hide unrelated notifications (e.g. "Modell wird geladen")
        try:
            self._mic_error_visible = False
            self.ui.hide_notification()
        except Exception as e:
            logger.warning("_on_mic_ready: failed to hide notification: %s", e)

    def _on_transcriber_error(self, msg: str, persistent: bool = True):
        """Forward a transcriber error to the notification pill.

        persistent=True  → stays until the problem is resolved (e.g. model not loaded).
        persistent=False → auto-dismisses after a few seconds (e.g. single inference failure).
        """
        try:
            self.ui.show_notification(msg, persistent=persistent)
        except Exception as e:
            logger.warning("_on_transcriber_error: failed to show notification: %s", e)

    def _on_partial(self, text: str):
        """Handle preview text. Currently ignored as requested, but can be logged or shown in UI."""
        pass

    def _on_final(self, text: str):
        """Update the transcription with the latest finalized chunk."""
        try:
            self.injector.inject_final_block(text)
        except Exception as e:
            logger.error("Failed to inject final text: %s", e, exc_info=True)

    def _on_status(self, status: str):
        """Forward transcriber status to the overlay UI."""
        try:
            self.ui.update_status(status)
        except Exception as e:
            logger.warning("_on_status error: %s", e)

    def _on_language_change(self, language: str):
        """Called when the user selects a different language in the overlay UI."""
        self.transcriber.language = language
        device_config.save_language_selection(language)
        logger.info("Language changed to: %s", language)

    def _notify_model_loaded(self):
        """Show which model runs on which device."""
        device_label = "GPU" if self.transcriber.device == "cuda" else "CPU"
        self.ui.hide_notification()
        self.ui.show_notification(
            f"{MODEL_LABEL}-Modell auf {device_label} geladen",
            persistent=False, duration=MODEL_INFO_SEC, kind="text",
        )

    # ── Recording control ───────────────────────────────────────────
    # Normal recording:      prepare → start → stop
    # Other shortcut (e.g. Win+Shift+S):  prepare → (start →) cancel

    @property
    def _session_active(self) -> bool:
        """True while a confirmed recording is running."""
        return self._session is not None and not self._session.stopped

    def _prepare_recording(self):
        """Hotkey went down but is not confirmed yet: open the mic silently.

        Capturing starts right away so that the first words are not lost.
        Nothing is shown or transcribed yet, because this may still
        turn out to be a Windows shortcut such as Win+Shift+S.
        """
        try:
            if self.recorder.is_recording:
                logger.warning("Already recording — ignoring prepare")
                return

            # Every recording gets its own queue. The previous recording may
            # still be processing its last chunks and must not be disturbed.
            self._audio_queue = asyncio.Queue()
            self.recorder.audio_queue = self._audio_queue

            self._awaiting_confirm = True
            self._deferred_mic_error = None
            self.recorder.start()

        except Exception as e:
            logger.error("Failed to prepare recording: %s", e, exc_info=True)

    def _start_recording(self):
        """Hotkey confirmed: show the overlay and start the transcription."""
        try:
            self._awaiting_confirm = False

            if self._session_active:
                logger.warning("Already recording — ignoring start")
                return

            # If the UI was already open (and not just auto-expanded by a hotkey),
            # keep it open (auto_close=False).
            # If it was minimized — or only open because of a previous hotkey —
            # expand it now and collapse it again after transcription.
            self._was_minimized = self.ui.is_minimized or self.ui.is_auto_expanded
            self.ui.expand(auto_close=self._was_minimized)
            self.ui.set_recording(True)
            self.ui.set_busy(True)  # Keep expanded until finalize()

            if self._deferred_mic_error:
                self._show_mic_error(self._deferred_mic_error)
                self._deferred_mic_error = None
            else:
                self.ui.hide_notification()   # clear outdated hints

            # Launch transcription coroutine
            self._session = StreamSession()
            self._transcribe_task = self._loop.create_task(
                self._run_session(self._session, self._audio_queue, self._transcribe_task)
            )
            logger.info("Recording session started")

        except Exception as e:
            logger.error("Failed to start recording: %s", e, exc_info=True)

    async def _run_session(self, session, audio_queue, previous_task):
        """Transcribe one recording, after the previous one is completely done.

        On a quick stop → start the previous recording may still be computing
        its final text. Audio of the new one waits in its own queue meanwhile.
        """
        if previous_task is not None and not previous_task.done():
            logger.info("Previous transcription still running — waiting for it")
            await asyncio.wait({previous_task})
        self.injector.reset()
        await self.transcriber.transcribe_stream(audio_queue, session)

    def _stop_recording(self):
        """Stop capturing audio and finalise transcription."""
        try:
            if not self._session_active:
                logger.warning("No active recording — ignoring stop")
                return

            self.recorder.stop()
            self.ui.set_recording(False)

            # Signal the transcriber to finish
            self._session.stop()

            # Wait for the transcription task to complete (final inference)
            self._loop.create_task(
                self._finalize_session(self._session, self._transcribe_task)
            )

            logger.info("Recording session ended — final transcription in progress …")

        except Exception as e:
            logger.error("Error stopping recording: %s", e, exc_info=True)

    def _cancel_recording(self):
        """The hotkey was part of another shortcut: drop the recording silently."""
        try:
            self._awaiting_confirm = False
            self._deferred_mic_error = None
            self.recorder.stop()

            # Already confirmed (keys were held a moment before the third key)?
            # Otherwise _session still belongs to the previous recording, which
            # has to finish undisturbed.
            if self._session_active:
                self.ui.set_recording(False)
                self._session.discard()
                self._loop.create_task(
                    self._finalize_session(self._session, self._transcribe_task)
                )

            logger.info("Recording cancelled — hotkey was part of another shortcut")

        except Exception as e:
            logger.error("Error cancelling recording: %s", e, exc_info=True)

    async def _finalize_session(self, session, transcribe_task):
        """Wait for the transcription to finish generating the final text."""
        try:
            # Wait for the transcribe coroutine to complete its final inference
            if transcribe_task is not None:
                try:
                    await transcribe_task
                except asyncio.CancelledError:
                    logger.info("Transcription task was cancelled")
                except Exception as e:
                    logger.warning("Transcription task error: %s", e, exc_info=True)

            # Flush the injector (blocks on worker thread, not event loop)
            await asyncio.to_thread(self.injector.finalize)

            logger.info("Session complete")

        except Exception as e:
            logger.error("_finalize_session error: %s", e, exc_info=True)

        finally:
            # A newer recording may have started meanwhile — the UI is its now.
            if self._session is session:
                # Always release the busy lock — even if something above fails.
                self.ui.set_busy(False)
                # If the UI was minimized before recording, collapse it again immediately.
                if self._was_minimized:
                    self.ui.minimize()

    # ── Main loop ───────────────────────────────────────────────────
    def run(self):
        """Run the application (blocking)."""
        logger.info("=" * 50)
        logger.info("  SILICANT")
        logger.info("=" * 50)

        # Start hotkey listener
        self.hotkeys.start()

        # Co-operative tkinter + asyncio loop
        try:
            self._loop.run_until_complete(self._main_loop())
        except KeyboardInterrupt:
            logger.info("Ctrl+C detected")
        except Exception as e:
            logger.error("Main loop crashed: %s", e, exc_info=True)
        finally:
            self._shutdown()

    async def _show_loading_patience(self):
        """Nach 15 s eine Gedulds-Meldung anzeigen, falls das Modell noch lädt."""
        await asyncio.sleep(15)
        self.ui.show_notification(
            "Modell lädt noch – das kann 2–3 Min. dauern",
            persistent=True,
            kind="loading",
        )
        logger.info("Patience notification shown (model still loading after 15 s)")

    async def _load_model_async(self):
        """Load the Whisper model in a background thread."""
        logger.info("Pre-loading model…")
        patience_task = self._loop.create_task(self._show_loading_patience())
        try:
            await asyncio.to_thread(self.transcriber.load_model)
        except Exception as e:
            logger.error("Failed to pre-load model: %s", e, exc_info=True)
            self.ui.hide_notification()
            self.ui.show_notification("Modell fehlt – neben/unter .exe ablegen", persistent=True)
            return
        finally:
            patience_task.cancel()

        # load_model() may have failed silently (on_error called, no exception raised)
        if self.transcriber._model is None:
            return

        self._notify_model_loaded()
        logger.info("Ready! Model=%s Device=%s", MODEL_ID, self.transcriber.device)

        # Bar erst nach Ablauf der Info-Notification einklappen
        await asyncio.sleep(MODEL_INFO_SEC)
        self.ui.expand(auto_close=True)

    async def _main_loop(self):
        """
        Cooperative loop: process tkinter events inside asyncio.

        This avoids needing a separate thread for tkinter and keeps
        everything on the main thread (required by tkinter on some OS).
        """
        # Expand the bar immediately so the loading notification is visible.
        self.ui.expand(auto_close=False)
        self.ui.show_notification("Modell wird geladen", persistent=True, kind="loading")
        self._loop.create_task(self._load_model_async())

        while not self._shutting_down:
            try:
                self.ui.update()
            except tk.TclError:
                # Window was closed by user
                logger.info("Overlay window closed by user")
                break
            except Exception as e:
                logger.error("UI update error: %s", e)
                break

            # Yield to asyncio tasks (transcription, model loading, etc.)
            await asyncio.sleep(0.016)  # ~60 fps tkinter refresh

    def _user_initiated_quit(self):
        """Wird aufgerufen wenn der Benutzer die App aktiv über die UI beendet.

        Entfernt den Autostart-Eintrag, damit die App beim nächsten Login
        nicht unerwünscht neu startet.
        """
        _unregister_autostart()
        self._shutdown()

    def _shutdown(self):
        """Gracefully shut down all modules."""
        if self._shutting_down:
            return
        self._shutting_down = True

        logger.info("Shutting down…")

        try:
            self.hotkeys.stop()
        except Exception as e:
            logger.warning("Error stopping hotkeys: %s", e)

        try:
            self.recorder.shutdown()
        except Exception as e:
            logger.warning("Error shutting down recorder: %s", e)

        try:
            self.transcriber.stop()
        except Exception as e:
            logger.warning("Error stopping transcriber: %s", e)

        if self._transcribe_task and not self._transcribe_task.done():
            self._transcribe_task.cancel()

        try:
            self.injector.shutdown()
        except Exception as e:
            logger.warning("Error shutting down injector: %s", e)

        try:
            self.ui.destroy()
        except Exception as e:
            logger.warning("Error destroying UI: %s", e)

        logger.info("Goodbye!")


if __name__ == "__main__":
    # ── Single-Instance-Check ────────────────────────────────────────────────
    # Mutex wird als Allererstes gesetzt — vor dem 5-s-Sleep und vor der App.
    # Läuft bereits eine Instanz, beendet sich diese hier sofort und lautlos.
    if not _acquire_single_instance_lock():
        sys.exit(0)

    # Beim automatischen Start nach Login 5 Sekunden warten,
    # damit Windows vollständig hochgefahren ist.
    if _AUTOSTART_ARG in sys.argv:
        logger.info("Autostart-Modus: warte 5 Sekunden …")
        time.sleep(5)

    # Registry-Eintrag sicherstellen (idempotent — schadet bei erneutem Ausführen nicht).
    _register_autostart()

    try:
        app = SilicantApp()
        app.run()
    except Exception as e:
        logger.error("FATAL: Application failed to start: %s", e, exc_info=True)
        # No console window (--noconsole) — show a tkinter error dialog as fallback
        try:
            import tkinter.messagebox as mb
            _root = tk.Tk()
            _root.withdraw()
            mb.showerror(
                "Silicant – Fehler",
                f"Die App konnte nicht starten:\n\n{e}\n\n"
                "Details stehen in der Log-Datei:\n"
                f"{_LOG_FILE}",
            )
            _root.destroy()
        except Exception:
            pass  # If even tkinter fails, log-file is the only trace
        sys.exit(1)
