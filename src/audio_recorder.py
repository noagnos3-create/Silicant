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
audio_recorder.py — Real-time microphone capture with voice level metering.

Uses sounddevice (PortAudio bundled) in callback mode to capture 16kHz mono audio.
Pushes chunks into an asyncio.Queue for the transcriber and
exposes frequency band levels via a callback for the UI visualizer.

sounddevice is preferred over PyAudio because it ships with PortAudio statically
linked on Windows — no separate portaudio.dll installation required.
"""

import asyncio
import threading

from logger import get_logger
from voice_levels import VoiceAnalyzer

try:
    import sounddevice as sd
except ImportError:
    raise ImportError(
        "sounddevice is required. Install it with: pip install sounddevice"
    )

logger = get_logger(__name__)

# ── Audio format constants ──────────────────────────────────────────────
SAMPLE_RATE = 16_000        # 16 kHz — what Whisper expects
CHANNELS = 1                # Mono
DTYPE = "int16"             # 16-bit signed PCM — matches transcriber expectations
CHUNK_DURATION_MS = 100     # Length of each chunk in milliseconds
CHUNK_SIZE = int(SAMPLE_RATE * CHUNK_DURATION_MS / 1000)  # Samples per chunk

RECOVERY_INTERVAL = 5.0     # Seconds between microphone re-detection attempts


class AudioRecorder:
    """
    Captures audio from the default microphone in callback mode.

    Attributes
    ----------
    audio_queue : asyncio.Queue
        Queue that receives raw audio bytes for the transcriber.
    on_levels : callable | None
        Optional callback ``on_levels(frames)`` called on every chunk with the
        voice levels for the display (see ``voice_levels.VoiceAnalyzer``).
    on_error : callable | None
        Optional callback ``on_error(msg: str)`` called when a microphone
        error occurs (e.g. no device found).  Recovery is retried
        automatically every ``RECOVERY_INTERVAL`` seconds until a device
        becomes available.
    """

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        audio_queue: asyncio.Queue,
        on_levels=None,
        on_error=None,
        on_ready=None,
    ):
        if loop is None:
            raise ValueError("[AudioRecorder] Event loop must not be None")
        if audio_queue is None:
            raise ValueError("[AudioRecorder] Audio queue must not be None")

        self._loop = loop
        self.audio_queue = audio_queue
        self.on_levels = on_levels
        self._analyzer = VoiceAnalyzer()
        self.on_error = on_error
        self.on_ready = on_ready   # Called when mic opens successfully (incl. after recovery)

        self._stream: sd.InputStream | None = None
        self._recording = False
        self._wants_recording = False       # True while the caller expects us to be recording
        self._lock = threading.Lock()
        self._recovery_timer: threading.Timer | None = None

    # ── sounddevice callback (runs on a separate audio thread) ──────────
    def _audio_callback(self, indata, frames, time_info, status):
        """Called by sounddevice whenever a new chunk of audio is available.

        indata: numpy int16 array of shape (frames, channels).
        """
        try:
            if status:
                logger.warning("sounddevice status: %s", status)

            if not self._recording:
                return

            # Push raw 16-bit PCM bytes to the transcriber queue.
            # Guard against unbounded memory growth on slow CPUs: if the queue
            # already holds more than 300 chunks (~30 s of audio), drop the
            # oldest chunk before adding the new one so RAM stays bounded.
            if self.audio_queue.qsize() >= 300:
                try:
                    self.audio_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            self._loop.call_soon_threadsafe(self.audio_queue.put_nowait, indata.tobytes())

        except Exception as e:
            logger.error("Error in audio callback: %s", e, exc_info=True)
            return

        # Levels for the UI. Done last and separately: a problem with the
        # display must never cost any recorded audio.
        if self.on_levels is not None:
            try:
                frames = self._analyzer.process(indata[:, 0])
                self._loop.call_soon_threadsafe(self.on_levels, frames)
            except Exception as e:
                logger.warning("Voice level error: %s", e)

    # ── Recovery helpers (always called while self._lock is held) ───
    def _cancel_recovery(self):
        """Cancel a pending recovery timer (must be called under self._lock)."""
        if self._recovery_timer is not None:
            self._recovery_timer.cancel()
            self._recovery_timer = None

    def _schedule_recovery(self):
        """Schedule a mic re-detection attempt (must be called under self._lock)."""
        self._cancel_recovery()
        self._recovery_timer = threading.Timer(RECOVERY_INTERVAL, self._recovery_attempt)
        self._recovery_timer.daemon = True
        self._recovery_timer.start()
        logger.info(
            "No microphone available — retrying in %.0f s …", RECOVERY_INTERVAL
        )

    def _recovery_attempt(self):
        """Called by the recovery timer on a daemon thread."""
        with self._lock:
            self._recovery_timer = None
            if not self._wants_recording:
                return  # user stopped intentionally — abort recovery
        logger.info("Microphone recovery attempt …")
        self.start()

    # ── Public API ──────────────────────────────────────────────────
    def start(self):
        """Open the microphone stream and begin recording."""
        with self._lock:
            self._wants_recording = True

            if self._recording:
                logger.warning("Already recording — ignoring start()")
                return

            # Cancel any outstanding recovery timer from a previous attempt
            self._cancel_recovery()

            try:
                # Log the chosen input device for debugging
                try:
                    device_info = sd.query_devices(kind="input")
                    logger.info(
                        "Using input device: '%s'",
                        device_info.get("name", "unknown"),
                    )
                except Exception as e:
                    logger.info("Could not fetch default device info: %s", e)

                self._stream = sd.InputStream(
                    samplerate=SAMPLE_RATE,
                    channels=CHANNELS,
                    dtype=DTYPE,
                    blocksize=CHUNK_SIZE,
                    callback=self._audio_callback,
                )
                self._analyzer.reset()
                self._recording = True
                self._stream.start()
                logger.info("Recording started")
                if self.on_ready is not None:
                    self._loop.call_soon_threadsafe(self.on_ready)

            except Exception as e:
                logger.error("Could not open microphone: %s", e, exc_info=True)
                # Notify the UI once per attempt
                if self.on_error:
                    self._loop.call_soon_threadsafe(self.on_error, "Kein Mikrofon gefunden")
                # Tear down the stale stream so the next attempt starts fresh
                try:
                    if self._stream is not None:
                        self._stream.close()
                        self._stream = None
                except Exception:
                    pass
                self._recording = False
                # Schedule the next recovery attempt
                self._schedule_recovery()

    def stop(self):
        """Stop recording and close the stream."""
        with self._lock:
            self._wants_recording = False
            self._cancel_recovery()

            if not self._recording:
                return

            self._recording = False

            try:
                if self._stream is not None:
                    self._stream.stop()
                    self._stream.close()
                    self._stream = None
                logger.info("Recording stopped")
            except Exception as e:
                logger.error("Error stopping stream: %s", e, exc_info=True)
                self._stream = None

    def shutdown(self):
        """Release all resources (call on app exit)."""
        self.stop()

    @property
    def is_recording(self) -> bool:
        return self._recording
