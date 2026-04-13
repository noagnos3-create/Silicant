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
    model_size : str
        Whisper model size to load (default ``"medium"``).
    """

    def __init__(
        self,
        on_partial=None,
        on_final=None,
        on_status=None,
        on_error=None,
        language: str = "de",
        model_size: str = "medium",
    ):
        self.on_partial = on_partial
        self.on_final = on_final
        self.on_status = on_status
        self.on_error = on_error
        self.language = language
        self._model: WhisperModel | None = None
        self._model_size: str = model_size
        self._device: str = "auto"        # Will resolve at load time
        self._running = False
        self._prompt_text = ""            # Keeps previous text context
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

    def _resolve_model_path(self) -> str:
        """Find the model directory next to the executable.

        Search order (stops at first hit):
          1. EXE_DIR/model-{size}/  — size-specific folder (e.g. model-medium, model-small)
          2. EXE_DIR/model/         — legacy single-model layout (backward compat)
          3. EXE_DIR/*/model.bin    — any direct subdirectory (one level, no recursion)

        Uses EXE_DIR (next to the executable) because the Whisper model is
        too large to bundle inside the EXE — it must be placed externally.
        """
        # 1. Preferred: size-specific folder (new multi-model layout)
        size_specific = EXE_DIR / f"model-{self._model_size}"
        if (size_specific / "model.bin").is_file():
            logger.info("Model found at size-specific path: %s", size_specific)
            return str(size_specific)

        # 2. Legacy: fixed folder name "model" directly next to the exe
        fixed = EXE_DIR / "model"
        if (fixed / "model.bin").is_file():
            logger.info("Model found at fixed path: %s", fixed)
            return str(fixed)

        # 2. Fallback: scan immediate subdirectories only (one level, no recursion)
        candidates = [p.parent for p in EXE_DIR.glob("*/model.bin")]

        if candidates:
            preferred = [c for c in candidates if self._model_size in c.name]
            chosen = preferred[0] if preferred else candidates[0]
            if len(candidates) > 1:
                logger.warning(
                    "Multiple model directories found (shallow) — using '%s'", chosen.name
                )
            logger.info("Model directory resolved (shallow scan): %s", chosen)
            return str(chosen)

        # 3. Last resort: full recursive scan (original behaviour)
        logger.warning(
            "Shallow scan found nothing — falling back to recursive search under '%s'", EXE_DIR
        )
        candidates = [p.parent for p in EXE_DIR.rglob("model.bin")]

        if not candidates:
            raise FileNotFoundError(
                f"No faster-whisper model found in '{EXE_DIR}'.\n"
                "Expected: a folder named 'model' containing model.bin, "
                "placed next to Silicant.exe.\n"
                "Example structure:\n"
                "  Silicant/\n"
                "    Silicant.exe\n"
                "    model/\n"
                "      model.bin\n"
                "      config.json\n"
                "      tokenizer.json\n"
                "      vocabulary.txt"
            )

        preferred = [c for c in candidates if self._model_size in c.name]
        chosen = preferred[0] if preferred else candidates[0]

        if len(candidates) > 1:
            logger.warning(
                "Multiple model directories found — using '%s'", chosen.name
            )

        logger.info("Model directory resolved (recursive scan): %s", chosen)
        return str(chosen)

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
                model_path = self._resolve_model_path()
            except FileNotFoundError as e:
                logger.error("Model not found: %s", e)
                if self.on_error:
                    self.on_error("Modell fehlt – neben/unter .exe ablegen")
                return

            logger.info(
                "Loading model '%s' from '%s' on %s (%s) …",
                self._model_size, model_path, device, compute_type,
            )

            try:
                self._model = WhisperModel(
                    model_path,
                    device=device,
                    compute_type=compute_type,
                )
                logger.info("Model '%s' loaded on %s", self._model_size, device)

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
                    self._model_size, device, e, exc_info=True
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
                        logger.info("Model '%s' loaded on CPU (fallback)", self._model_size)
                    except Exception as e2:
                        logger.error("CPU fallback also failed: %s", e2, exc_info=True)
                        self._model = None
                        if self.on_error:
                            self.on_error("Modell konnte nicht geladen werden", True)
        finally:
            self._set_status(STATUS_IDLE)
            self._load_lock.release()

    # ── Streaming transcription loop ────────────────────────────────
    async def transcribe_stream(self, audio_queue: asyncio.Queue):
        """
        Main transcription coroutine.

        Continuously drains *audio_queue* (raw 16-bit PCM bytes),
        accumulates a buffer, and periodically runs inference.
        """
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

        self._running = True
        self._prompt_text = ""
        audio_buffer = bytearray()
        last_inference = 0.0

        logger.info("Transcription stream started")

        try:
            while self._running:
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
                    cut_bytes = await self._run_inference(bytes(audio_buffer), is_final=False)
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

            # Final inference on remaining audio
            if len(audio_buffer) > 0:
                n_samples = len(audio_buffer) // BYTES_PER_SAMPLE
                duration = n_samples / SAMPLE_RATE
                logger.info("Running final inference on %.1fs of total audio …", duration)
                try:
                    await self._run_inference(bytes(audio_buffer), is_final=True)
                except Exception as e:
                    logger.error("Final inference failed: %s", e, exc_info=True)
            self._set_status(STATUS_IDLE)
            logger.info("Transcription stream stopped")

    async def _run_inference(self, pcm_bytes: bytes, is_final: bool = False) -> int:
        """Run faster-whisper inference in a thread and emit new words.
           Returns the number of bytes that were finalized and can be removed from buffer."""
        n_samples = len(pcm_bytes) // BYTES_PER_SAMPLE
        duration = n_samples / SAMPLE_RATE
        logger.debug(
            "Running inference on %.1fs of audio (model: %s)", duration, self._model_size
        )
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

        Converts raw PCM to a WAV buffer, adds the previous finalized
        text as a prompt, and feeds it to faster-whisper.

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

            segments, info = self._model.transcribe(
                wav_io,
                language=self.language,
                beam_size=5,
                initial_prompt=self._prompt_text if self._prompt_text else None,
                word_timestamps=True,
                vad_filter=True,
                vad_parameters=dict(min_silence_duration_ms=500),
            )

            segments_list = list(segments)
            if not segments_list:
                return "", "", 0

            final_text = ""
            partial_text = ""
            cut_time = 0.0

            # Total audio duration in seconds
            audio_duration = len(pcm_bytes) / (SAMPLE_RATE * BYTES_PER_SAMPLE)

            # If the session is ending, take ALL segments as final.
            if is_final:
                final_text = "".join(s.text for s in segments_list)
                cut_time = segments_list[-1].end if segments_list else 0.0
            else:
                # A segment is "confirmed" if there is at least SILENCE_MARGIN seconds
                # of audio after its end. This gives Whisper time to be certain.
                # Alternatively, if EVERY word in the segment has >= 95% confidence,
                # we can inject it immediately.
                SILENCE_MARGIN = 0.7  # seconds of silence required after a segment

                for s in segments_list:
                    trailing_silence = audio_duration - s.end

                    # Check confidence across all words in this segment
                    is_high_confidence = False
                    if s.words:
                        is_high_confidence = all(w.probability >= 0.95 for w in s.words)

                    if trailing_silence >= SILENCE_MARGIN or is_high_confidence:
                        # This segment is firmly finalized
                        final_text += s.text
                        cut_time = s.end
                    else:
                        # This segment is too fresh (and not 95% certain) — keep it as partial
                        partial_text += s.text

            if final_text:
                logger.log(TRANSCRIBED, "Finalizing: %s", final_text)
                # Keep up to 200 chars of context for the next prompt
                self._prompt_text = (self._prompt_text + final_text)[-200:]

            # round() avoids accumulated float truncation errors; clamp to buffer length
            cut_bytes = min(round(cut_time * SAMPLE_RATE) * BYTES_PER_SAMPLE, len(pcm_bytes))
            # Ensure 16-bit sample alignment
            if cut_bytes % BYTES_PER_SAMPLE != 0:
                cut_bytes -= 1

            return final_text, partial_text, cut_bytes

        except Exception as e:
            logger.error("_transcribe_audio error: %s", e, exc_info=True)
            return "", "", 0

    # ── Benchmark ───────────────────────────────────────────────────
    def run_speed_benchmark(self) -> float:
        """Measure transcription speed on synthetic speech-like audio.

        Generates bandlimited noise in the speech frequency range (300–3400 Hz),
        runs inference three times on 3s clips, and returns the median RTF.

        Bandlimited noise is processed more like real speech by Whisper's VAD
        and encoder than white noise, giving a more representative measurement.
        Using the median over three runs eliminates cold-cache outliers.

        RTF < 1.0 → faster than real-time (good)
        RTF > 1.3 → too slow for medium model → switch to small

        Must only be called after load_model() has completed.
        """
        if self._model is None:
            logger.error("run_speed_benchmark called but model is not loaded")
            return 0.0

        DURATION = 3.0   # seconds per run
        RUNS = 5

        rng = np.random.RandomState(42)

        def _make_speech_noise(seed_offset: int) -> bytes:
            """Return DURATION seconds of bandlimited (300–3400 Hz) noise as PCM bytes."""
            n = int(DURATION * SAMPLE_RATE)
            noise = np.random.RandomState(42 + seed_offset).randn(n)
            fft = np.fft.rfft(noise)
            freqs = np.fft.rfftfreq(n, d=1.0 / SAMPLE_RATE)
            fft[(freqs < 300) | (freqs > 3400)] = 0.0
            bandlimited = np.fft.irfft(fft, n=n)
            peak = np.max(np.abs(bandlimited))
            if peak > 0:
                bandlimited = bandlimited / peak * 32000
            return bandlimited.astype(np.int16).tobytes()

        rtf_values = []
        for i in range(RUNS):
            pcm_bytes = _make_speech_noise(i)

            wav_io = io.BytesIO()
            with wave.open(wav_io, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(BYTES_PER_SAMPLE)
                wf.setframerate(SAMPLE_RATE)
                wf.writeframes(pcm_bytes)
            wav_io.seek(0)

            start = time.monotonic()
            segments, _ = self._model.transcribe(
                wav_io,
                language=self.language,
                beam_size=5,
                vad_filter=False,
            )
            list(segments)  # materialise the generator to complete inference
            elapsed = time.monotonic() - start

            rtf = elapsed / DURATION
            rtf_values.append(rtf)
            logger.debug("Benchmark run %d/%d: %.1fs audio in %.2fs → RTF=%.2f", i + 1, RUNS, DURATION, elapsed, rtf)

        rtf_values.sort()
        median_rtf = rtf_values[len(rtf_values) // 2]
        logger.info(
            "Speed benchmark complete: runs=%s median_RTF=%.2f (model=%s)",
            rtf_values, median_rtf, self._model_size,
        )
        return median_rtf

    def unload_model(self) -> None:
        """Release the loaded model from memory."""
        import gc
        self._model = None
        gc.collect()
        logger.info("Model unloaded")

    def set_model_size(self, size: str) -> None:
        """Change the target model size before load_model() is called."""
        self._model_size = size
        logger.info("Model size set to: %s", size)

    # ── Control ─────────────────────────────────────────────────────
    def stop(self):
        """Signal the transcription loop to exit."""
        self._running = False

    def _set_status(self, status: str):
        if self.on_status:
            try:
                self.on_status(status)
            except Exception as e:
                logger.warning("on_status callback failed: %s", e)

    @property
    def model_size(self) -> str:
        return self._model_size

    @property
    def device(self) -> str:
        return self._device
