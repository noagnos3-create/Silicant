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
from transcriber import Transcriber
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
    """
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
    """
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
        self._shutting_down = False
        self._was_minimized = False
        self._model_reloading = False
        # ctranslate2's CUDA destructor crashes on Windows when __del__ is called
        # during normal operation.  Old model objects are parked here after their
        # VRAM has been freed via unload_model(); the empty shells stay alive until
        # Python shuts down, at which point CUDA itself tears down and __del__ is safe.
        self._model_graveyard: list = []

        # ── Modules ─────────────────────────────────────────────────
        # Determine initial model for the toggle (before UI creation)
        _ui_initial_model = (
            "medium"
            if device_config.is_first_launch()
            else device_config.get_selected_model()
        )
        _ui_initial_language = device_config.get_selected_language()
        _ui_initial_sounds   = device_config.get_click_sounds_enabled()

        # UI (must be created first — tkinter root is needed)
        try:
            self.ui = OverlayUI(
                on_quit=self._user_initiated_quit,
                on_model_change=self._on_model_change,
                on_language_change=self._on_language_change,
                on_sound_toggle=self._on_sound_toggle,
                initial_model=_ui_initial_model,
                initial_language=_ui_initial_language,
                initial_sounds_enabled=_ui_initial_sounds,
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
                model_size=_ui_initial_model,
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
                on_volume=self._on_volume,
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
            )
        except Exception as e:
            logger.error("Failed to create hotkey manager: %s", e, exc_info=True)
            raise

        logger.info("All modules initialized")

    # ── Callbacks ───────────────────────────────────────────────────
    def _on_volume(self, rms: float):
        """Forward volume level to the overlay UI."""
        try:
            self.ui.update_volume(rms)
        except Exception as e:
            logger.warning("_on_volume error: %s", e)

    def _on_mic_error(self, msg: str):
        """Show a persistent notification when the microphone is unavailable."""
        try:
            self.ui.show_notification(msg, persistent=True)
        except Exception as e:
            logger.warning("_on_mic_error: failed to show notification: %s", e)

    def _on_mic_ready(self):
        """Hide the mic-error notification once the microphone opens successfully."""
        try:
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

    def _on_sound_toggle(self, enabled: bool):
        """Called when the user toggles click sounds via the mic icon in the settings menu."""
        device_config.save_click_sounds_enabled(enabled)
        logger.info("Click sounds %s", "enabled" if enabled else "disabled")

    def _on_model_change(self, model_size: str):
        """Called when the user flips the model toggle in the overlay UI."""
        if self.recorder.is_recording:
            # Revert toggle — cannot switch while recording
            self.ui.set_selected_model(device_config.get_selected_model())
            self.ui.show_notification(
                "Nicht während Aufnahme wechselbar",
                duration=2.5, kind="info",
            )
            return
        if self._model_reloading:
            # Reload already in progress — revert toggle
            self.ui.set_selected_model(device_config.get_selected_model())
            return
        logger.info("Model change requested: %s", model_size)
        self._loop.create_task(self._reload_model_async(model_size))

    async def _reload_model_async(self, model_size: str):
        """Swap to a different Whisper model without crashing ctranslate2's CUDA cleanup.

        The hard crash was caused by having two WhisperModels on the same CUDA
        device simultaneously: the old model was kept alive (Option A) while the
        new one loaded, then releasing the old one while the new was active killed
        the process inside ctranslate2's GPU destructor.

        Fix: release the old model FIRST (refcount → 0 → __del__ runs immediately
        in CPython), then load the new one.  No gc.collect() — that was a separate
        crash trigger in the original unload_model().
        """
        self._model_reloading = True
        try:
            self.ui.show_notification("Modell wird gewechselt", persistent=True, kind="loading")
            self.ui.expand(auto_close=False)

            # Wait for any running transcription task to finish — releasing the model
            # while ctranslate2 is still inferring also causes a hard crash.
            if self._transcribe_task and not self._transcribe_task.done():
                logger.info("Waiting for pending transcription before model reload …")
                try:
                    await asyncio.wait_for(asyncio.shield(self._transcribe_task), timeout=15.0)
                except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                    pass

            # Soft-unload via ctranslate2's own API before releasing the Python object.
            # Directly GC-ing a loaded CUDA WhisperModel crashes ctranslate2's __del__
            # regardless of which thread calls it.  Calling model.model.unload_model()
            # first frees the VRAM safely through ctranslate2's own code path; the
            # Python object stays alive but empty, so when __del__ eventually runs
            # there is nothing left to destroy and no crash occurs.
            old_model = self.transcriber._model
            self.transcriber._model = None        # remove transcriber's reference

            def _soft_unload(m):
                try:
                    if m is not None and hasattr(m, "model"):
                        m.model.unload_model()
                        logger.info("ctranslate2 soft-unload complete")
                except Exception as e:
                    logger.warning("ctranslate2 unload_model() failed (non-fatal): %s", e)

            await asyncio.to_thread(_soft_unload, old_model)
            logger.info("Old model VRAM freed; loading new model (%s) …", model_size)

            self.transcriber.set_model_size(model_size)

            patience_task = self._loop.create_task(self._show_loading_patience())
            try:
                await asyncio.to_thread(self.transcriber.load_model)
            except Exception as e:
                logger.error("Failed to reload model: %s", e, exc_info=True)
                self.ui.set_selected_model(device_config.get_selected_model())
                self.ui.hide_notification()
                self.ui.show_notification("Modell fehlt – neben/unter .exe ablegen", persistent=True)
                return
            finally:
                patience_task.cancel()

            if self.transcriber._model is None:
                # on_error callback already showed a notification
                self.ui.set_selected_model(device_config.get_selected_model())
                return

            device_config.save_model_selection(model_size)

            # Park the old (already VRAM-freed) object in the graveyard instead of
            # setting it to None.  ctranslate2's __del__ crashes on Windows even after
            # unload_model(); keeping the shell alive avoids __del__ entirely.
            self._model_graveyard.append(old_model)
            old_model = None

            model_label  = "Medium" if model_size == "medium" else "Small"
            device_label = "GPU" if self.transcriber.device == "cuda" else "CPU"
            INFO_DURATION = 1.3
            self.ui.hide_notification()
            self.ui.show_notification(
                f"{model_label}-Modell auf {device_label} geladen",
                persistent=False, duration=INFO_DURATION, kind="text",
            )
            logger.info("Model switched to %s on %s", model_size, self.transcriber.device)

        except Exception as e:
            logger.error("_reload_model_async failed: %s", e, exc_info=True)
            try:
                self.ui.set_selected_model(device_config.get_selected_model())
                self.ui.hide_notification()
                self.ui.show_notification("Modellwechsel fehlgeschlagen", duration=3.0, kind="error")
            except Exception:
                pass
        finally:
            if old_model is not None:
                self._model_graveyard.append(old_model)
            old_model = None
            self._model_reloading = False

    # ── Recording control ───────────────────────────────────────────
    def _start_recording(self):
        """Begin capturing audio and start the transcription stream."""
        try:
            # If the UI was already open (and not just auto-expanded by a hotkey),
            # keep it open (auto_close=False).
            # If it was minimized — or only open because of a previous hotkey —
            # expand it now and collapse it again after transcription.
            self._was_minimized = self.ui.is_minimized or self.ui.is_auto_expanded
            self.ui.expand(auto_close=self._was_minimized)

            if self.recorder.is_recording:
                logger.warning("Already recording — ignoring start")
                return

            # Clear any leftover audio from the queue
            cleared = 0
            while not self._audio_queue.empty():
                try:
                    self._audio_queue.get_nowait()
                    cleared += 1
                except asyncio.QueueEmpty:
                    break
            if cleared > 0:
                logger.info("Cleared %d leftover audio chunks", cleared)

            # Cancel any leftover transcribe task from a previous session that
            # hasn't finished yet (e.g. rapid stop → start). Without this the
            # old task's finally-block would call set_busy(False) mid-session.
            if self._transcribe_task and not self._transcribe_task.done():
                logger.warning("Previous transcribe task still running — cancelling it")
                self._transcribe_task.cancel()

            self.injector.reset()
            self.recorder.start()
            self.ui.set_recording(True)
            self.ui.set_busy(True)  # Keep expanded until finalize()

            # Launch transcription coroutine
            self._transcribe_task = self._loop.create_task(
                self.transcriber.transcribe_stream(self._audio_queue)
            )
            logger.info("Recording session started")
            self.ui.play_start_sound()

        except Exception as e:
            logger.error("Failed to start recording: %s", e, exc_info=True)

    def _stop_recording(self):
        """Stop capturing audio and finalise transcription."""
        try:
            self.ui.play_stop_sound()
            self.recorder.stop()
            self.ui.set_recording(False)

            # Signal the transcriber to finish
            self.transcriber.stop()

            # Wait for the transcription task to complete (final inference)
            self._loop.create_task(self._finalize_session())

            logger.info("Recording session ended — final transcription in progress …")

        except Exception as e:
            logger.error("Error stopping recording: %s", e, exc_info=True)

    async def _finalize_session(self):
        """Wait for the transcription to finish generating the final text."""
        try:
            # Wait for the transcribe coroutine to complete its final inference
            if self._transcribe_task is not None:
                try:
                    await self._transcribe_task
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
        """Load the Whisper model in a background thread.

        On the very first launch the medium model is loaded, a quick speed
        benchmark is run, and — if the device is too slow — the small model
        is loaded instead.  The result is saved to silicant_config.json so
        that every subsequent launch skips the benchmark entirely.
        """
        logger.info("Pre-loading model…")
        first_launch = device_config.is_first_launch()

        # ── Phase 1: load model ──────────────────────────────────────────────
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

        # ── Phase 2: first-launch benchmark ─────────────────────────────────
        if first_launch:
            logger.info("First launch — running speed benchmark …")
            self.ui.show_notification(
                "Erster Start – Gerät wird einmalig geprüft",
                persistent=True,
                kind="loading",
            )
            try:
                rtf = await asyncio.to_thread(self.transcriber.run_speed_benchmark)
            except Exception as e:
                logger.error("Benchmark failed: %s", e, exc_info=True)
                rtf = 0.0   # treat as fast enough → keep medium

            if rtf > 1.3:
                # Device too slow for medium — switch to small
                logger.info("RTF=%.2f > 1.3 → switching to Small model", rtf)
                await asyncio.to_thread(self.transcriber.unload_model)
                self.transcriber.set_model_size("small")

                patience_task2 = self._loop.create_task(self._show_loading_patience())
                try:
                    await asyncio.to_thread(self.transcriber.load_model)
                except Exception as e:
                    logger.error("Failed to load small model: %s", e, exc_info=True)
                    self.ui.hide_notification()
                    self.ui.show_notification("Modell fehlt – neben/unter .exe ablegen", persistent=True)
                    return
                finally:
                    patience_task2.cancel()

                device_config.save_benchmark_result("small")
            else:
                device_config.save_benchmark_result("medium")

        # ── Phase 3: show result notification ───────────────────────────────
        # Guard: load_model() may have failed silently (on_error called, no exception raised)
        if self.transcriber._model is None:
            return

        model_size = self.transcriber.model_size
        device     = self.transcriber.device
        model_label  = "Medium" if model_size == "medium" else "Small"
        device_label = "GPU" if device == "cuda" else "CPU"
        device_msg   = f"{model_label}-Modell auf {device_label} geladen"

        INFO_DURATION = 1.3

        self.ui.hide_notification()
        self.ui.show_notification(device_msg, persistent=False, duration=INFO_DURATION, kind="text")
        logger.info("Ready! Model=%s Device=%s", model_size, device)

        # Bar erst nach Ablauf der Info-Notification einklappen
        await asyncio.sleep(INFO_DURATION)
        self.ui.expand(auto_close=True)

    async def _main_loop(self):
        """
        Cooperative loop: process tkinter events inside asyncio.

        This avoids needing a separate thread for tkinter and keeps
        everything on the main thread (required by tkinter on some OS).
        """
        # Expand the bar immediately so the loading notification is visible.
        self.ui.expand(auto_close=False)
        if device_config.is_first_launch():
            self.ui.show_notification(
                "Silicant richtet sich auf Ihrem Gerät ein",
                persistent=True,
                kind="loading",
            )
        else:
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
