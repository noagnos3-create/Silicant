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
transcriber.py — Streaming speech-to-text with faster-whisper.

Loads a CTranslate2 Whisper model on CUDA (with CPU fallback),
consumes audio chunks from an asyncio queue, and yields recognised
words progressively for near-real-time text injection.
"""

import asyncio
import io
import os
import sys
import threading
import time
import wave
from pathlib import Path
import numpy as np

import speech_filter
from logger import get_logger, TRANSCRIBED

# ── CUDA DLL preload ──────────────────────────────────────────────────────────
# nvidia-cublas-cu12 / nvidia-cuda-runtime-cu12 install their DLLs into
# site-packages/nvidia/<lib>/bin/ — a location Windows does not search by
# default.  ctranslate2 calls LoadLibrary("cublas64_12.dll") by bare name.
# The fix: pre-load every DLL from the nvidia packages using its full path via
# ctypes BEFORE ctranslate2 is imported.  Windows then finds the already-loaded
# module in the kernel DLL cache when ctranslate2 calls LoadLibrary by name.
try:
    import ctypes as _ctypes
    import importlib.util as _ilu
    _nvidia_spec = _ilu.find_spec("nvidia")
    if _nvidia_spec and _nvidia_spec.submodule_search_locations:
        for _nvidia_root in _nvidia_spec.submodule_search_locations:
            for _dll in Path(_nvidia_root).glob("*/bin/*.dll"):
                try:
                    _ctypes.CDLL(str(_dll))
                except Exception:
                    pass
except Exception:
    pass  # Non-critical — fällt auf CPU zurück wenn DLLs nicht gefunden werden

try:
    from faster_whisper import WhisperModel
    from faster_whisper.vad import VadOptions, get_speech_timestamps
except ImportError:
    raise ImportError(
        "faster-whisper is required. Install it with: pip install faster-whisper"
    )

# Explicit imports so PyInstaller's static analysis includes these modules.
# faster-whisper loads ctranslate2, huggingface_hub and tokenizers dynamically;
# without these hints they are missing from the bundled executable.
try:
    import ctranslate2      # noqa: F401
    import huggingface_hub  # noqa: F401
    import tokenizers       # noqa: F401
except ImportError:
    pass

logger = get_logger("transcriber")

# ── Resource paths ───────────────────────────────────────────────────────
# BASE  — bundled resources (icons, small configs embedded in the EXE).
#         In dev: directory of this .py file.
#         PyInstaller --onefile: sys._MEIPASS (temp extraction dir).
#         PyInstaller --onedir:  same as EXE_DIR (no _MEIPASS in onedir builds).
BASE = Path(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))))

# EXE_DIR — external resources that live NEXT TO the executable (e.g. the
#            Whisper model folder, which is too large to bundle into the EXE).
#            In dev: directory of this .py file.
EXE_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else BASE

# MODEL_ROOTS — folders that may contain the model folder.
#               Compiled build: only next to the executable.
#               In dev: the project folder (next to src/), then src/ itself.
MODEL_ROOTS = [EXE_DIR] if getattr(sys, "frozen", False) else [BASE.parent, BASE]

# ── Model ────────────────────────────────────────────────────────────────
MODEL_ID    = "large-v3-turbo"   # lies in a folder named "model-large-v3-turbo"
MODEL_LABEL = "Large Turbo"      # name in the UI

# ── Audio constants ─────────────────────────────────────────────────────
SAMPLE_RATE = 16_000        # Hz — must match audio_recorder.py
BYTES_PER_SAMPLE = 2        # 16-bit PCM → 2 bytes per sample

# ── Status constants ────────────────────────────────────────────────────
STATUS_IDLE = "idle"
STATUS_PROCESSING = "processing"
STATUS_LOADING = "loading"

# Minimum audio length (seconds) before triggering inference
MIN_AUDIO_SEC = 1.0
# How often to run inference while recording (seconds)
INFERENCE_INTERVAL_SEC = 1.5


class StreamSession:
    """Control handle for exactly one recording.

    Every recording gets its own object, so ending or discarding one
    recording can never affect the one before or after it.
    """

    def __init__(self):
        self.stopped = False
        self.discarded = False

    def stop(self):
        """End the recording. Audio captured so far is still transcribed."""
        self.stopped = True

    def discard(self):
        """End the recording and drop everything that was not emitted yet."""
        self.discarded = True
        self.stopped = True


class Transcriber:
    """
    Streaming transcription engine using faster-whisper.

    Parameters
    ----------
    on_partial : callable(str)
        Called with the current unconfirmed text segment during recording.
    on_final : callable(str)
        Called with each newly finalised text segment (confirmed by
        trailing silence or high word-confidence).
    on_status : callable(str)
        Called whenever the processing status changes
        (``idle`` / ``processing`` / ``loading``).
    language : str
        Language code for recognition (e.g. ``"de"``, ``"en"``).
    """

    def __init__(
        self,
        on_partial=None,
        on_final=None,
        on_status=None,
        on_error=None,
        language: str = "de",
    ):
        self.on_partial = on_partial
        self.on_final = on_final
        self.on_status = on_status
        self.on_error = on_error
        self.language = language
        self._model: WhisperModel | None = None
        self._device: str = "auto"        # Will resolve at load time
        self._session: StreamSession | None = None  # Recording being processed
        self._load_lock = threading.Lock()  # Prevents concurrent model loads

    # ── Model loading ───────────────────────────────────────────────
    def _verify_cuda_inference(self, model_path: str) -> None:
        """Run a tiny silent inference to confirm CUDA runtime libraries are present.

        ctranslate2 may report CUDA as supported even when runtime DLLs
        (e.g. cublas64_12.dll) are not installed.  The missing-DLL error
        only surfaces when the encoder is actually invoked, not on model
        construction.  Calling this right after loading lets load_model()
        catch the failure and fall back to CPU before the user ever tries
        to record.

        Raises the original exception if CUDA inference fails.
        """
        dummy = np.zeros(int(0.1 * SAMPLE_RATE), dtype=np.int16).tobytes()
        wav_io = io.BytesIO()
        with wave.open(wav_io, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(BYTES_PER_SAMPLE)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(dummy)
        wav_io.seek(0)
        segs, _ = self._model.transcribe(wav_io, language=self.language, beam_size=1, vad_filter=False)
        list(segs)  # force encoder execution
        logger.info("CUDA inference verified successfully")

    @staticmethod
    def find_model_dir() -> Path:
        """Return the folder of the Whisper model.

        The model is too large to bundle inside the EXE, so its folder lies next
        to the executable (in dev: in the project folder). Only folders that carry
        the model's name count: another model must never be used by accident.
        """
        for root in MODEL_ROOTS:
            exact = root / f"model-{MODEL_ID}"
            for folder in [exact, *sorted(root.glob(f"*{MODEL_ID}*"))]:
                if (folder / "model.bin").is_file():
                    logger.info("Model found: %s", folder)
                    return folder
        raise FileNotFoundError(
            f"No folder 'model-{MODEL_ID}' containing model.bin found in: "
            + ", ".join(str(root) for root in MODEL_ROOTS)
        )

    def _resolve_device(self) -> tuple[str, str]:
        """Return (device, compute_type) — prefer CUDA, fall back to CPU.

        Detection via CTranslate2. Falls back to CPU if CUDA is unavailable.
        """
        try:
            import ctranslate2
            supported = ctranslate2.get_supported_compute_types("cuda")
            if supported:
                logger.info("CUDA available via CTranslate2 (compute_type=int8, supported=%s)", supported)
                return "cuda", "int8"
            else:
                logger.info("CTranslate2 CUDA compute types empty: %s", supported)
        except Exception as e:
            logger.info("CTranslate2 CUDA check failed: %s", e)

        logger.warning(
            "CUDA not available — falling back to CPU. "
            "Install CUDA toolkit + cuDNN for GPU acceleration."
        )
        return "cpu", "int8"

    def load_model(self):
        """(Re)load the Whisper model.  Blocks until ready.

        Thread-safe: if a load is already in progress (e.g. the user pressed
        the hotkey before startup finished), the second caller waits for the
        first to complete and then returns immediately — the model is loaded once.
        """
        if not self._load_lock.acquire(blocking=True, timeout=60):
            logger.error("load_model: could not acquire lock within 60 s — aborting")
            return
        try:
            # If another thread already loaded the model while we waited, skip.
            if self._model is not None:
                logger.info("Model already loaded by another thread — skipping")
                return
            self._set_status(STATUS_LOADING)
        except Exception:
            self._load_lock.release()
            raise

        try:
            device, compute_type = self._resolve_device()
            self._device = device
            try:
                model_path = str(self.find_model_dir())
            except FileNotFoundError as e:
                logger.error("Model not found: %s", e)
                if self.on_error:
                    self.on_error("Modell fehlt – neben/unter .exe ablegen")
                return

            logger.info(
                "Loading model '%s' from '%s' on %s (%s) …",
                MODEL_ID, model_path, device, compute_type,
            )

            try:
                self._model = WhisperModel(
                    model_path,
                    device=device,
                    compute_type=compute_type,
                )
                logger.info("Model '%s' loaded on %s", MODEL_ID, device)

                # Verify GPU inference actually works — ctranslate2 may report CUDA
                # as available even when runtime libraries (e.g. cublas64_12.dll) are
                # missing.  The error only surfaces on first real inference, not on
                # model construction.  Run a tiny silent audio through the encoder now
                # so a broken GPU is caught here and falls back to CPU immediately.
                if device == "cuda":
                    self._verify_cuda_inference(model_path)

            except Exception as e:
                logger.error(
                    "Failed to load model '%s' on %s: %s",
                    MODEL_ID, device, e, exc_info=True
                )

                # If GPU failed (load or verification), try CPU as fallback
                if device == "cuda":
                    logger.info("Retrying on CPU …")
                    try:
                        self._model = WhisperModel(
                            model_path,
                            device="cpu",
                            compute_type="int8",
                        )
                        self._device = "cpu"
                        logger.info("Model '%s' loaded on CPU (fallback)", MODEL_ID)
                    except Exception as e2:
                        logger.error("CPU fallback also failed: %s", e2, exc_info=True)
                        self._model = None
                        if self.on_error:
                            self.on_error("Modell konnte nicht geladen werden", True)
        finally:
            self._set_status(STATUS_IDLE)
            self._load_lock.release()

    # ── Streaming transcription loop ────────────────────────────────
    async def transcribe_stream(
        self, audio_queue: asyncio.Queue, session: StreamSession | None = None
    ):
        """
        Main transcription coroutine.

        Continuously drains *audio_queue* (raw 16-bit PCM bytes),
        accumulates a buffer, and periodically runs inference until
        *session* is stopped or discarded.
        """
        if session is None:
            session = StreamSession()
        self._session = session

        if self._model is None:
            logger.warning("No model loaded — loading now …")
            try:
                await asyncio.to_thread(self.load_model)
            except Exception as e:
                logger.error("Model loading failed — cannot start transcription: %s", e)
                if self.on_status:
                    self.on_status(STATUS_IDLE)
                if self.on_error:
                    self.on_error("Modell nicht gefunden – model.bin fehlt", True)
                return

        if self._model is None:
            logger.error("Model still not loaded — cannot start transcription")
            if self.on_status:
                self.on_status(STATUS_IDLE)
            if self.on_error:
                self.on_error("Modell nicht geladen – Neustart erforderlich", True)
            return

        audio_buffer = bytearray()
        last_inference = 0.0

        logger.info("Transcription stream started")

        try:
            while not session.stopped:
                # Drain ALL available chunks from the queue
                # Use a small wait for the first chunk, then non-blocking for the rest
                try:
                    chunk = await asyncio.wait_for(audio_queue.get(), timeout=0.1)
                    audio_buffer.extend(chunk)

                    # Non-blocking drain of any additional pending chunks
                    while not audio_queue.empty():
                        audio_buffer.extend(audio_queue.get_nowait())
                except asyncio.TimeoutError:
                    # No new audio right now
                    pass

                # Calculate buffered audio duration
                n_samples = len(audio_buffer) // BYTES_PER_SAMPLE  # 16-bit = 2 bytes/sample
                duration = n_samples / SAMPLE_RATE

                now = time.monotonic()
                should_infer = (
                    duration >= MIN_AUDIO_SEC
                    and (now - last_inference) >= INFERENCE_INTERVAL_SEC
                )

                if should_infer:
                    last_inference = now
                    cut_bytes = await self._run_inference(
                        bytes(audio_buffer), is_final=False, session=session
                    )
                    if cut_bytes > 0:
                        del audio_buffer[:cut_bytes]

        except asyncio.CancelledError:
            logger.info("Transcription cancelled")
        except Exception as e:
            logger.error("Unexpected error in transcription loop: %s", e, exc_info=True)
        finally:
            # IMPORTANT: Drain any remaining chunks from the queue before final inference
            # This ensures that audio captured just before 'stop' is not lost
            drain_count = 0
            while not audio_queue.empty():
                try:
                    audio_buffer.extend(audio_queue.get_nowait())
                    drain_count += 1
                except asyncio.QueueEmpty:
                    break

            if drain_count > 0:
                logger.debug("Drained %d final chunks from queue", drain_count)

            if session.discarded:
                logger.info("Recording discarded — skipping final inference")
                audio_buffer.clear()

            # Final inference on remaining audio
            if len(audio_buffer) > 0:
                n_samples = len(audio_buffer) // BYTES_PER_SAMPLE
                duration = n_samples / SAMPLE_RATE
                logger.info("Running final inference on %.1fs of total audio …", duration)
                try:
                    await self._run_inference(
                        bytes(audio_buffer), is_final=True, session=session
                    )
                except Exception as e:
                    logger.error("Final inference failed: %s", e, exc_info=True)
            self._set_status(STATUS_IDLE)
            logger.info("Transcription stream stopped")

    async def _run_inference(
        self, pcm_bytes: bytes, is_final: bool = False, session: StreamSession | None = None
    ) -> int:
        """Run faster-whisper inference in a thread and emit new words.
           Returns the number of bytes that were finalized and can be removed from buffer."""
        n_samples = len(pcm_bytes) // BYTES_PER_SAMPLE
        duration = n_samples / SAMPLE_RATE
        logger.debug("Running inference on %.1fs of audio", duration)
        self._set_status(STATUS_PROCESSING)

        try:
            final_text, partial_text, cut_bytes = await asyncio.to_thread(
                self._transcribe_audio, pcm_bytes, is_final
            )
        except Exception as e:
            logger.error("Inference failed: %s", e, exc_info=True)
            if self.on_error:
                self.on_error("Transkription fehlgeschlagen", False)
            self._set_status(STATUS_IDLE)
            return 0

        if session is not None and session.discarded:
            # Discarded while this inference was running — emit nothing.
            self._set_status(STATUS_IDLE)
            return 0

        if final_text:
            logger.log(TRANSCRIBED, "Finalized text: %s", final_text)
            if self.on_final:
                try:
                    self.on_final(final_text)
                except Exception as e:
                    logger.error("on_final callback failed: %s", e, exc_info=True)

        if partial_text or final_text:
            # We also emit partial to keep the UI in sync, even if empty
            if self.on_partial:
                try:
                    self.on_partial(partial_text)
                except Exception as e:
                    logger.error("on_partial callback failed: %s", e, exc_info=True)

        self._set_status(STATUS_IDLE)
        return cut_bytes

    def _transcribe_audio(self, pcm_bytes: bytes, is_final: bool = False) -> tuple[str, str, int]:
        """
        Synchronous inference (called in a thread).

        Converts raw PCM to a WAV buffer, feeds it to faster-whisper and
        drops everything that was most likely never said (speech_filter.py).

        Returns:
            final_text: A string of the newly finalized segments
            partial_text: A string of the current pending/unconfirmed segment
            cut_bytes: How many bytes of audio correspond to final_text
        """
        if self._model is None:
            logger.error("_transcribe_audio called but model is None")
            return "", "", 0

        try:
            wav_io = io.BytesIO()
            with wave.open(wav_io, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(BYTES_PER_SAMPLE)
                wf.setframerate(SAMPLE_RATE)
                wf.writeframes(pcm_bytes)
            wav_io.seek(0)

            # The previous text is deliberately NOT given as a prompt: with little
            # or unclear audio Whisper simply writes the prompt a second time.
            segments, info = self._model.transcribe(
                wav_io,
                language=self.language,
                beam_size=5,
                temperature=[0.0, 0.2, 0.4],   # higher ones only produce random text
                condition_on_previous_text=False,
                word_timestamps=True,
                vad_filter=True,
                vad_parameters=dict(min_silence_duration_ms=500),
            )

            segments_list = list(segments)
            if not segments_list:
                return "", "", 0

            if speech_filter.too_fast(segments_list, info.duration_after_vad):
                invented = segments_list
            else:
                invented = [s for s in segments_list if speech_filter.is_invented(s)]
            if invented:
                logger.log(
                    TRANSCRIBED, "Dropped, most likely never said (%.1fs of speech): %s",
                    info.duration_after_vad, "".join(s.text for s in invented),
                )

            final_text = ""
            partial_text = ""
            cut_time = 0.0

            # Total audio duration in seconds
            audio_duration = len(pcm_bytes) / (SAMPLE_RATE * BYTES_PER_SAMPLE)

            # If the session is ending, take ALL segments as final.
            if is_final:
                final_text = "".join(s.text for s in segments_list if s not in invented)
                cut_time = segments_list[-1].end
            else:
                # A segment is "confirmed" if there is at least SILENCE_MARGIN seconds
                # of audio after its end. This gives Whisper time to be certain.
                # A complete sentence in which EVERY word has >= 95% confidence only
                # needs CERTAIN_MARGIN, so that its text appears sooner.
                SILENCE_MARGIN = 0.7  # seconds of silence required after a segment
                CERTAIN_MARGIN = 0.3  # shorter pause that is enough for certain segments
                PATIENCE       = 2.0  # do not wait longer than this for a missing word

                # Only an unbroken run of confirmed segments from the start may be
                # finalised: cut_time removes ALL audio up to that point.  Finalising
                # a segment behind an unconfirmed one would delete the unconfirmed
                # segment's audio before its text was ever emitted.
                # Invented segments are cut out the same way, but without their text.
                confirmed_so_far = True
                pause_limit = audio_duration   # start of what stays in the buffer

                for s in segments_list:
                    text = "" if s in invented else s.text
                    trailing_silence = audio_duration - s.end

                    # Check confidence across all words in this segment
                    is_high_confidence = (
                        trailing_silence >= CERTAIN_MARGIN and self._is_certain(s)
                    )

                    confirmed = confirmed_so_far and (
                        trailing_silence >= SILENCE_MARGIN or is_high_confidence
                    )
                    # Whisper likes to guess the end of a sentence that is still being
                    # spoken. Then speech follows that it has not written down.
                    if confirmed and s is segments_list[-1] and trailing_silence < PATIENCE:
                        pause = self._find_pause(pcm_bytes, s.end, audio_duration)
                        confirmed = not self._has_speech_after(pcm_bytes, pause)

                    if confirmed:
                        # This segment is firmly finalized
                        final_text += text
                        cut_time = s.end
                    else:
                        # This segment is too fresh (and not 95% certain), or it follows
                        # one that is — keep it as partial until the next inference
                        if confirmed_so_far:
                            pause_limit = s.start
                        confirmed_so_far = False
                        partial_text += text

                if cut_time > 0.0:
                    cut_time = self._find_pause(pcm_bytes, cut_time, pause_limit)

            if final_text:
                logger.log(TRANSCRIBED, "Finalizing: %s", final_text)

            # round() avoids accumulated float truncation errors; clamp to buffer length
            cut_bytes = min(round(cut_time * SAMPLE_RATE) * BYTES_PER_SAMPLE, len(pcm_bytes))
            # Ensure 16-bit sample alignment
            if cut_bytes % BYTES_PER_SAMPLE != 0:
                cut_bytes -= 1

            return final_text, partial_text, cut_bytes

        except Exception as e:
            logger.error("_transcribe_audio error: %s", e, exc_info=True)
            return "", "", 0

    @staticmethod
    def _find_pause(pcm_bytes: bytes, start: float, limit: float) -> float:
        """Return the first quiet moment (seconds) shortly after *start*.

        Whisper often reports the end of a word a little too early. Cutting
        exactly there would leave the last syllable in the buffer, and Whisper
        would invent a sentence for it.
        """
        FRAME = SAMPLE_RATE // 50   # 20 ms
        PAUSE = 8                   # frames; the gap inside a "t" or "ck" is shorter
        first = round(start * SAMPLE_RATE)
        last = round(min(limit, start + 0.8) * SAMPLE_RATE)
        samples = np.frombuffer(pcm_bytes, dtype=np.int16)[first:last].astype(np.float32)
        count = len(samples) // FRAME
        if count < 3:
            return start
        energy = (samples[:count * FRAME].reshape(count, FRAME) ** 2).mean(axis=1)
        smooth = np.convolve(energy, np.ones(3) / 3, mode="valid")
        quiet = smooth <= 4.0 * smooth.min() + 1.0

        # Beginning and length of every quiet passage: take the first real pause,
        # or the longest passage if there is none
        edges = np.flatnonzero(np.diff(np.r_[False, quiet, False].astype(np.int8)))
        begins, lengths = edges[::2], edges[1::2] - edges[::2] + 2
        pauses = np.flatnonzero(lengths >= PAUSE)
        chosen = pauses[0] if len(pauses) else int(np.argmax(lengths))
        return start + (begins[chosen] + 1.5) * FRAME / SAMPLE_RATE

    @staticmethod
    def _has_speech_after(pcm_bytes: bytes, start: float) -> bool:
        """True if somebody speaks (at least 0.1 s) after *start* (seconds)."""
        samples = np.frombuffer(pcm_bytes, dtype=np.int16)[round(start * SAMPLE_RATE):]
        return bool(get_speech_timestamps(
            samples.astype(np.float32) / 32768.0,
            VadOptions(min_speech_duration_ms=100, speech_pad_ms=0),
        ))

    @staticmethod
    def _is_certain(segment) -> bool:
        """True if a segment may be finalised without waiting for a pause after it.

        High confidence alone is not enough: the model can be perfectly sure of
        every word of a sentence that is still being spoken. Cutting there
        produces broken joins such as "ob... ...ob".
        """
        text = segment.text.rstrip()
        if not text.endswith((".", "!", "?")) or text.endswith(".."):
            return False
        return bool(segment.words) and all(w.probability >= 0.95 for w in segment.words)

    # ── Control ─────────────────────────────────────────────────────
    def stop(self):
        """Signal the transcription loop to exit."""
        if self._session is not None:
            self._session.stop()

    def _set_status(self, status: str):
        if self.on_status:
            try:
                self.on_status(status)
            except Exception as e:
                logger.warning("on_status callback failed: %s", e)

    @property
    def device(self) -> str:
        return self._device
