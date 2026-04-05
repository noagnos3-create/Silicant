# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Is

Silicant is a Windows-only offline speech-to-text app. It listens for a global hotkey (Shift+Win), records audio, runs it through a locally stored Whisper INT8 model, and injects the transcribed text at the cursor using Win32 SendInput. The UI is a floating pill-shaped overlay built with tkinter.

Language defaults to German (`"de"`) and is persisted in `silicant_config.json`. It can be changed at runtime via the overlay settings menu; the new value is saved immediately via `device_config.save_language_selection()`.

## Commands

**Run from source:**
```bash
pip install -r requirements.txt
python main.py
```

**Build the EXE:**
```bat
build.bat
```
`build.bat` runs PyInstaller with `main.spec`, then calls `copy_cuda_dlls.py` (copies nvidia CUDA DLLs) and `copy_models.py` (copies model files from the dev model folders into `dist\Silicant\model-medium\` and `dist\Silicant\model-small\`).

**No test suite exists** — testing is done manually by holding Shift+Win and checking `logs/` for the latest session log (`silicant_YYYY-MM-DD_HH-MM-SS.log`).

## Architecture

All modules are coordinated by `SilicantApp` in `main.py`, which runs tkinter on the main thread with asyncio cooperatively yielded every 16ms.

```
main.py (SilicantApp)
├── hotkey_manager.py   — pynput global hotkey (Shift+Win): tap (<0.4s) → toggle mode, hold (≥0.4s) → hold-to-talk
├── audio_recorder.py   — sounddevice mic capture at 16 kHz mono, 100ms chunks → asyncio queue
├── transcriber.py      — faster-whisper INT8 inference; benchmarks on first launch to pick model size
├── text_injector.py    — Win32 SendInput KEYEVENTF_UNICODE (layout-independent text injection)
├── overlay_ui.py       — tkinter pill overlay: volume bars, status, dark/light theme, draggable
├── device_config.py    — JSON persistence of model selection (silicant_config.json)
└── logger.py           — per-session file logger (max 12 files), custom TRANSCRIBED level (25), exports _LOG_FILE
```

**Hotkey flow (Shift+Win):**
1. Hotkey pressed → `_start_recording()` → AudioRecorder begins capture
2. Audio chunks flow via asyncio queue → Transcriber yields partial text
3. **Hold-to-talk:** key released after ≥0.4s → `_stop_recording()` → Transcriber finalizes → TextInjector injects
4. **Tap-to-toggle:** key released before 0.4s → enters toggle mode; second Shift+Win press stops recording
5. OverlayUI reflects state throughout (idle / recording / processing)

## Key Technical Details

- **Single instance:** Enforced via Windows mutex (`Global\SilicantSingleInstance`) in `main.py` on startup.
- **Autostart:** Registered in `HKCU\...\Run` on each launch; unregistered on user-initiated quit. The `--autostart` flag adds a 5-second startup delay.
- **CUDA DLL preloading:** `transcriber.py` scans `nvidia/*/bin/*.dll` via ctypes before importing ctranslate2 (workaround for Windows DLL search path issues). `copy_cuda_dlls.py` does the same for the build output.
- **Model resolution order** (`transcriber.py`): `EXE_DIR/model-{size}/` → `EXE_DIR/model/` → immediate subdirs → recursive scan.
- **First-launch benchmark** (`transcriber.py:run_speed_benchmark`): Runs 5× inference on 3s of bandlimited noise (300–3400 Hz, via FFT), takes the median RTF. If RTF > 1.3, switches from medium to small model. Result saved to `silicant_config.json`.
- **`silicant_config.json` location:** In compiled build: `dist\Silicant\_internal\config\silicant_config.json`. In dev: next to the `.py` files. To force a re-benchmark, delete this file. Fields: `benchmark_completed` (bool), `selected_model` (`"medium"`/`"small"`), `selected_language` (ISO code, e.g. `"de"`), `click_sounds_enabled` (bool).
- **Notification kinds** (`overlay_ui.py:show_notification`): `"loading"` (spinner), `"info"` (ℹ), `"error"` (⚠), `"text"` (plain label). Model-loaded confirmations use `kind="text"`.
- **DPI awareness:** `SetProcessDpiAwareness(2)` called early for correct overlay positioning on HiDPI displays.
- **Model files** (4 required): `model.bin`, `config.json`, `tokenizer.json`, `vocabulary.txt`. The `config.json` **must be named exactly `config.json`** — the rhasspy/faster-whisper-medium-int8 download ships it as `Config` (no extension), which causes a `[json.exception.type_error.305]` crash in CTranslate2 during inference.

- **`audio_recorder (2).py`** is a stale backup — ignore it; the active file is `audio_recorder.py`.
- **CUDA model graveyard** (`main.py:_model_graveyard`): ctranslate2's CUDA destructor crashes on Windows if `__del__` is called during normal operation. After a model swap, the old (already VRAM-freed via `unload_model()`) Python object is parked in `_model_graveyard` instead of being set to `None`. This prevents `__del__` from running until Python's own shutdown, when CUDA has already torn down and the call is safe.
- **`BASE` vs `EXE_DIR`** (`transcriber.py`, `main.py`): `BASE` points to bundled resources inside the EXE (`sys._MEIPASS` when frozen, else the `.py` directory). `EXE_DIR` points to the folder containing the executable — used for external resources like the model folder that are too large to bundle.
- **Transcription finalization** (`transcriber.py:_transcribe_audio`): A segment is finalized (injected) if ≥0.7 s of silence follows it in the buffer, OR if every word in the segment has ≥95% confidence. At session end (`is_final=True`) all segments are finalized unconditionally. Up to 200 chars of finalized text are kept as `initial_prompt` for the next inference call.

## Model Locations

- **Dev models (build source):** `Modell faster wispr medium int8/` and `Modell faster wispr small int8/` — copied by `copy_models.py` into `dist\Silicant\model-medium\` and `dist\Silicant\model-small\` during the build.
- **Production reference:** `C:\silicant-model` (outside repo/OneDrive, to prevent cloud-offloading) — not directly used by current build scripts.
- **`alignment_heads`** must be present in each model's `config.json`. The rhasspy INT8 downloads omit it — patch it in manually before use.
