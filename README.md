# Silicant

<!-- TODO: Replace this placeholder with your own tagline. -->
> **Offline speech-to-text for Windows.** Hold a hotkey, speak, and the recognised text is typed directly into whichever application has focus — fully local, no cloud, no telemetry.

<!-- TODO: Replace this longer description. -->
Silicant is a Windows desktop overlay that turns your voice into text entirely on-device using OpenAI's Whisper models via [faster-whisper](https://github.com/SYSTRAN/faster-whisper). Press a global hotkey, dictate, and the transcription is injected at your cursor in any app — browsers, Word, chat clients, IDEs, terminals.

## Screenshots

<!--
TODO: Place the three screenshots into the `docs/` folder with the filenames below:
  • docs/screenshot-minimized.png  – the small mic-only circle
  • docs/screenshot-active.png     – the pill while recording
  • docs/screenshot-settings.png   – the pill with the settings menu open
-->

<p align="center">
  <img src="docs/screenshot-settings.png" alt="Settings" height="120">
  &nbsp;&nbsp;&nbsp;
  <img src="docs/screenshot-active.png" alt="Recording" height="80">
  &nbsp;&nbsp;&nbsp;
  <img src="docs/screenshot-minimized.png" alt="Minimized" height="60">
</p>
<p align="center">
  <sub>Settings &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp; Recording &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp; Minimized</sub>
</p>

## Features

### Speech recognition
- **Fully offline.** Audio never leaves your machine — no cloud API, no telemetry, no account.
- **Streaming transcription.** Inference runs every 1.5 s on a rolling audio buffer, yielding near-real-time output instead of waiting for you to finish speaking.
- **Smart finalisation.** A segment is considered "final" either when it is followed by ≥ 700 ms of trailing silence or when every word in it has ≥ 95 % confidence — minimising both latency and visible corrections.
- **Context-aware prompting.** The last 200 characters of previously recognised text are fed back to Whisper as an `initial_prompt`, improving accuracy on follow-up chunks.
- **Faster-whisper / CTranslate2** backend with INT8 quantisation to keep VRAM and CPU footprint low.
- **CUDA GPU acceleration** with automatic CPU fallback. The bundled `nvidia-cublas-cu12`, `nvidia-cuda-runtime-cu12`, and `nvidia-cudnn-cu12` pip packages ship the required runtime DLLs; **no separate CUDA toolkit installation is needed**.
- **CUDA inference verification** on startup. After loading, Silicant runs a tiny silent inference to confirm that `cublas64_12.dll` et al. are actually callable — if the GPU path is broken, it silently falls back to CPU before the user ever presses the hotkey.
- **One-time device benchmark.** On the very first launch Silicant runs five synthetic inference passes, measures the median real-time factor, and — if the device is too slow for the medium model (RTF > 1.3) — automatically switches to the small model. The result is persisted, so subsequent launches skip the benchmark entirely.
- **Two Whisper sizes**, switchable at runtime from the UI:
  - `small` — faster, lower accuracy
  - `medium` — slower, higher accuracy
- **8 languages** out of the box: German, English, French, Italian, Spanish, Portuguese, Dutch, Polish.

### Text injection
- **Works inside any Windows program** — browsers, Office, chat apps, IDEs, terminals, remote sessions. Text is injected via Win32 `SendInput` with `KEYEVENTF_UNICODE`, which bypasses keyboard-layout remapping and always sends the exact Unicode codepoint.
- **Serialised worker thread.** Every keystroke flows through a single background queue, so concurrent Whisper updates can never interleave mid-word.
- **Incremental corrections.** As Whisper revises a partial segment, the injector walks back with `Backspace` + `SendInput` to keep the on-screen text in sync with the model's latest hypothesis.
- **Tunable inter-key delay** so even sluggish targets (web apps, remote desktops) keep up.

### Audio capture
- **Low-latency real-time capture** via [sounddevice](https://python-sounddevice.readthedocs.io/) (PortAudio is statically linked — no extra DLLs to install).
- **16 kHz / 16-bit mono PCM**, the exact format Whisper expects.
- **Live RMS volume metering** feeding the UI visualiser.
- **Automatic microphone recovery.** If the default input device disappears (unplugged, switched, disabled), Silicant retries every 5 seconds and seamlessly resumes once a device becomes available again. A persistent notification pill tells the user what is happening.

### Hotkeys
- **One global hotkey: `Shift` + `Win`**, with two modes chosen automatically based on how long you hold the keys:
  - **Hold-to-talk** — hold both keys while speaking, release to stop.
  - **Tap-to-toggle** — a quick tap (< 400 ms) starts a session, another tap stops it. Hands-free, no keys held down.
- **Global listener** via [pynput](https://pynput.readthedocs.io/) running on its own thread, dispatching callbacks into the asyncio loop in a thread-safe manner.

### UI / Overlay
- **Always-on-top pill-shaped overlay.** Unobtrusive, draggable, modern — designed to sit at the edge of the screen without getting in the way.
- **Automatic dark / light theme** detection via the Windows registry, so Silicant blends in with the rest of the desktop.
- **Minimizable to a small circle** that shows only the microphone icon. Click to toggle the size.
- **Auto-expand on hotkey.** If the bar is minimized when you press the hotkey, it pops open for the duration of the session and collapses again automatically once the final transcription is injected.
- **Live volume visualiser** — nine animated vertical bars reacting to the microphone input.
- **Status indicator** with three states: idle checkmark, recording dots, loading spinner.
- **Notification pill** for loading progress, errors, and confirmations — supports both persistent and auto-dismissing notifications (`info`, `loading`, `error`, `text`).
- **Per-monitor DPI aware (v2)** — positions correctly on scaled displays (125 %, 150 %, 200 %).
- **Click sounds** for start/stop feedback, toggleable from the settings menu.

### Reliability
- **Single-instance guard** via a named Windows mutex prevents a second copy from starting.
- **Safe CUDA model swapping.** Switching from `small` to `medium` (or vice versa) on a live CUDA device is explicitly orchestrated to avoid the hard crashes that ctranslate2's GPU destructor produces on Windows: the old model's VRAM is released through ctranslate2's own `unload_model()` API before the Python object is dropped, and empty shells are parked in a "graveyard" list so `__del__` only runs at interpreter shutdown.
- **Rotating log file** written to the user's temp directory for post-mortem debugging.
- **Graceful shutdown** of every module (recorder, transcriber, injector, UI, hotkey listener).

## System requirements

- **OS:** Windows 10 or 11 (64-bit)
- **Python:** 3.10 or newer (only for running from source)
- **RAM:** 4 GB for the small model, 8 GB recommended for the medium model
- **GPU (optional):** NVIDIA GPU with CUDA 12 support. CUDA runtime libraries are shipped via pip — no manual CUDA Toolkit install required. Without a supported GPU, Silicant runs on CPU automatically.
- **Microphone:** any Windows-recognised input device
- **Whisper model:** a faster-whisper / CTranslate2 compatible Whisper model (e.g. [`Systran/faster-whisper-medium`](https://huggingface.co/Systran/faster-whisper-medium) on Hugging Face), placed next to the executable or the source folder (see [Installation](#installation)).

## Installation

### Running from source

```bash
git clone https://github.com/noagnos3-create/silicant.git
cd silicant
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

Download a faster-whisper model (for example [`Systran/faster-whisper-medium`](https://huggingface.co/Systran/faster-whisper-medium)) and place it next to the project in a folder named `model-medium/` (or `model-small/`):

```
silicant/
├── main.py
├── model-medium/
│   ├── model.bin
│   ├── config.json
│   ├── tokenizer.json
│   └── vocabulary.txt
└── ...
```

Then launch:

```bash
python main.py
```

### Building a standalone executable

```bash
cd build
build.bat
```

The build scripts in `build/` use PyInstaller + `main.spec` to produce `dist/Silicant.exe`, and `copy_cuda_dlls.py` places the NVIDIA runtime DLLs next to it so the resulting app is fully self-contained. Copy a model folder next to `Silicant.exe` and you are ready to go.

## Usage

1. Launch **Silicant**. On the very first start, a short one-time benchmark picks the best model for your hardware.
2. Place your text cursor anywhere that accepts typed input — a browser, Word, a chat window, an IDE, a terminal.
3. Press `Shift` + `Win`:
   - **Hold** both keys while speaking; release to stop.
   - Or **tap** them quickly to start, and tap again to stop (hands-free).
4. The recognised text is typed into the focused application as you speak, with partial corrections applied live.

### Settings overlay

Click the Silicant pill to reveal the settings panel:

- **Small / Medium toggle** — switches the Whisper model on the fly. The choice is remembered across launches.
- **Language picker** — choose among the 8 supported languages.
- **Microphone icon** — toggles start/stop click sounds.
- **Beenden** — quits the application.

## Built with

| Library | Version | Purpose |
|:--------|:-------:|:--------|
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper) | 1.2.1 | Whisper speech-recognition engine |
| [CTranslate2](https://github.com/OpenNMT/CTranslate2) | 4.7.1 | Low-level transformer inference backend |
| [sounddevice](https://python-sounddevice.readthedocs.io/) | 0.5.5 | Real-time microphone capture (PortAudio) |
| [pynput](https://pynput.readthedocs.io/) | 1.8.1 | Global keyboard hotkey listener |
| [Pillow](https://python-pillow.org/) | ≥ 10.0 | Image processing for the overlay icons |
| [NumPy](https://numpy.org/) | 2.3.5 | Audio buffers & benchmark signal generation |
| [huggingface_hub](https://github.com/huggingface/huggingface_hub) | 1.5.0 | Model loading helpers |
| [tokenizers](https://github.com/huggingface/tokenizers) | 0.22.2 | Whisper tokenisation |
| nvidia-cuda-runtime-cu12 | — | Bundled CUDA runtime (no toolkit install needed) |
| nvidia-cublas-cu12 | — | Bundled cuBLAS for GPU inference |
| nvidia-cudnn-cu12 | — | Bundled cuDNN for GPU inference |
| [PyInstaller](https://pyinstaller.org/) | 6.11.1 | Building the standalone `.exe` |
| Tkinter *(Python stdlib)* | — | Overlay UI toolkit |
| Win32 / ctypes *(Python stdlib)* | — | Text injection, DPI awareness, single-instance mutex |

## Project layout

```
silicant/
├── main.py              # Async orchestrator — wires all modules together
├── audio_recorder.py    # sounddevice capture with auto-recovery
├── transcriber.py       # faster-whisper streaming transcription
├── text_injector.py     # Win32 SendInput text injection worker
├── hotkey_manager.py    # pynput global hotkey listener
├── overlay_ui.py        # Tkinter pill overlay, visualiser, notifications
├── device_config.py     # Persistent user config (JSON)
├── logger.py            # Shared logger with rotating file handler
├── requirements.txt
├── build/               # PyInstaller build scripts (not needed at runtime)
│   ├── build.bat
│   ├── main.spec
│   ├── copy_models.py
│   └── copy_cuda_dlls.py
└── docs/                # Screenshots used in this README
```

## License

<!-- TODO: Confirm license choice and add a LICENSE file at the repo root. -->
Silicant is released under the **MIT License**. See [LICENSE](LICENSE) for the full text.
