# Silicant

> **Offline speech-to-text for Windows.** Hold a hotkey, speak, and the recognised text is typed directly into whichever application has focus. Fully local, no cloud, no telemetry.

Silicant is a Windows desktop overlay that turns your voice into text entirely on-device using OpenAI's Whisper models via [faster-whisper](https://github.com/SYSTRAN/faster-whisper). Press a global hotkey, dictate, and the transcription is injected at your cursor in any app: browsers, Word, chat clients, IDEs, terminals.

## Screenshots

| Minimized | Recording | Settings |
|:---------:|:---------:|:--------:|
| ![Small square with a microphone](docs/screenshot-minimized.png) | ![Bar with moving voice display](docs/screenshot-recording.png) | ![Bar with language and off button above it](docs/screenshot-settings.png) |

## Features

### Speech recognition
- **Fully offline.** Audio never leaves your machine. No cloud API, no telemetry, no account. (The recognised text is kept in local log files, see [Privacy](#privacy).)
- **Streaming transcription.** Inference runs every 1.5 s on a rolling audio buffer, yielding near-real-time output instead of waiting for you to finish speaking.
- **Smart finalisation.** A segment is considered "final" when it is followed by >= 700 ms of silence. For a complete sentence in which every word has >= 95 % confidence, 300 ms are enough, so that its text appears sooner.
- **Protection against made-up text.** Whisper tends to invent sentences for breaths, noises and cut-off syllables ("Untertitelung des ZDF"). Silicant cuts the audio only in pauses and drops text that nobody could have said in the time available or that the model itself does not believe.
- **Faster-whisper / CTranslate2** backend with INT8 quantisation to keep VRAM and CPU footprint low.
- **CUDA GPU acceleration** with automatic CPU fallback. The bundled `nvidia-cublas-cu12`, `nvidia-cuda-runtime-cu12`, and `nvidia-cudnn-cu12` pip packages ship the required runtime DLLs; **no separate CUDA toolkit installation is needed**.
- **CUDA inference verification** on startup. After loading, Silicant runs a tiny silent inference to confirm that `cublas64_12.dll` et al. are actually callable. If the GPU path is broken, it silently falls back to CPU before the user ever presses the hotkey.
- **Whisper large-v3-turbo**, OpenAI's fast variant of the largest Whisper model.
- **8 languages** out of the box: German, English, French, Italian, Spanish, Portuguese, Dutch, Polish.

### Text injection
- **Works inside any Windows program**: browsers, Office, chat apps, IDEs, terminals, remote sessions. Text is injected via Win32 `SendInput` with `KEYEVENTF_UNICODE`, which bypasses keyboard-layout remapping and always sends the exact Unicode codepoint.
- **Serialised worker thread.** Every keystroke flows through a single background queue, so concurrent Whisper updates can never interleave mid-word.
- **Incremental corrections.** As Whisper revises a partial segment, the injector walks back with `Backspace` + `SendInput` to keep the on-screen text in sync with the model's latest hypothesis.
- **Tunable inter-key delay** so even sluggish targets (web apps, remote desktops) keep up.

### Audio capture
- **Low-latency real-time capture** via [sounddevice](https://python-sounddevice.readthedocs.io/) (PortAudio is statically linked, no extra DLLs to install).
- **16 kHz / 16-bit mono PCM**, the exact format Whisper expects.
- **Live frequency analysis** of the voice feeding the UI visualiser.
- **Automatic microphone recovery.** If the default input device disappears (unplugged, switched, disabled), Silicant retries every 5 seconds and seamlessly resumes once a device becomes available again. A persistent notification pill tells the user what is happening.

### Hotkeys
- **One global hotkey: `Shift` + `Win`**, with two modes chosen automatically based on how long you hold the keys:
  - **Hold-to-talk:** hold both keys while speaking, release to stop.
  - **Tap-to-toggle:** a quick tap (< 400 ms) starts a session, another tap stops it. Hands-free, no keys held down.
- **Other shortcuts stay untouched.** Combinations that merely contain `Shift` + `Win`, such as `Win` + `Shift` + `S` for screenshots, do not trigger Silicant.
- **Global listener** via [pynput](https://pynput.readthedocs.io/) running on its own thread, dispatching callbacks into the asyncio loop in a thread-safe manner.

### UI / Overlay
- **Always-on-top pill-shaped overlay.** Unobtrusive, draggable, modern, designed to sit at the edge of the screen without getting in the way.
- **Automatic dark / light theme** detection via the Windows registry, so Silicant blends in with the rest of the desktop.
- **Minimizable to a small circle** that shows only the microphone icon. Click to toggle the size.
- **Auto-expand on hotkey.** If the bar is minimized when you press the hotkey, it pops open for the duration of the session and collapses again automatically once the final transcription is injected.
- **Live voice visualiser** that follows the actual sounds: vowels move the middle, hissing sounds such as "s" the outer bars.
- **Scroll to change the language.** The mouse wheel works anywhere on the overlay.
- **Status indicator** with three states: idle checkmark, recording dots, loading spinner.
- **Notification pill** for loading progress, errors, and confirmations. Supports both persistent and auto-dismissing notifications (`info`, `loading`, `error`, `text`).
- **Per-monitor DPI aware (v2)**, positions correctly on scaled displays (125 %, 150 %, 200 %).

### Reliability
- **Single-instance guard** via a named Windows mutex prevents a second copy from starting.
- **Log files** in the `logs` folder next to the program for troubleshooting. One file per start, the last 12 are kept.
- **Graceful shutdown** of every module (recorder, transcriber, injector, UI, hotkey listener).

## Privacy

- Speech recognition runs entirely on your computer. Audio is processed in memory and never saved or sent anywhere.
- **The log files contain the text you dictate**, in plain text. They stay on your computer. Read them before you share one, for example in a bug report, and delete the `logs` folder whenever you like.

## System requirements

- **OS:** Windows 10 or 11 (64-bit)
- **Python:** 3.11 or newer (only for running from source)
- **RAM:** 8 GB recommended
- **GPU (optional):** NVIDIA GPU with CUDA 12 support. CUDA runtime libraries are shipped via pip, no manual CUDA Toolkit install required. Without a supported GPU, Silicant runs on CPU automatically.
- **Microphone:** any Windows-recognised input device
- **Whisper model:** a faster-whisper / CTranslate2 compatible Whisper model ([`dropbox-dash/faster-whisper-large-v3-turbo`](https://huggingface.co/dropbox-dash/faster-whisper-large-v3-turbo) on Hugging Face, 1.6 GB), placed next to the executable or the source folder (see [Installation](#installation)).

## Installation

> **Note:** The ready-made `Silicant.exe` of release v1.0.0 is an older version with the Medium and Small models. For the version described here, run Silicant from source or build the executable yourself.

### Running from source

```bash
git clone https://github.com/noagnos3-create/silicant.git
cd silicant
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

Download the Large Turbo model into the project folder:

```bash
hf download dropbox-dash/faster-whisper-large-v3-turbo --local-dir model-large-v3-turbo
```

The project folder then looks like this:

```
silicant/
├── src/
├── model-large-v3-turbo/
│   ├── model.bin
│   ├── config.json
│   ├── preprocessor_config.json
│   ├── tokenizer.json
│   └── vocabulary.json
└── ...
```

Then launch:

```bash
python src/main.py
```

Run the automated tests (no microphone, model or GPU needed):

```bash
python -m unittest discover -t . -s tests
```

### Building a standalone executable

Set up the virtual environment `venv` and download the model as described above, then run in the project folder:

```bash
build\build.bat
```

The script uses the Python of `venv`, builds the app with PyInstaller and copies the NVIDIA libraries and the model into it. The result is the folder `build\dist\Silicant`. It contains everything Silicant needs, so always move or copy the whole folder, not just `Silicant.exe`. Each build replaces this folder.

**Autostart:** `Silicant.exe` starts together with Windows from its first launch on. Quitting it with the off button removes it from autostart until you launch it again. When run from source, Silicant leaves autostart alone.

## Usage

1. Launch **Silicant**. It is ready as soon as the checkmark appears.
2. Place your text cursor anywhere that accepts typed input: a browser, Word, a chat window, an IDE, a terminal.
3. Press `Shift` + `Win`:
   - **Hold** both keys while speaking; release to stop.
   - Or **tap** them quickly to start, and tap again to stop (hands-free).
4. The recognised text is typed into the focused application as you speak.

### Settings overlay

Right-click the Silicant pill to show the settings buttons above it:

- **Language:** choose among the 8 supported languages by clicking, or by scrolling anywhere on the overlay.
- **Off button:** quits the application.

## Built with

| Library | Version | Purpose |
|:--------|:-------:|:--------|
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper) | 1.2.1 | Whisper speech-recognition engine |
| [CTranslate2](https://github.com/OpenNMT/CTranslate2) | 4.7.1 | Low-level transformer inference backend |
| [sounddevice](https://python-sounddevice.readthedocs.io/) | 0.5.5 | Real-time microphone capture (PortAudio) |
| [pynput](https://pynput.readthedocs.io/) | 1.8.1 | Global keyboard hotkey listener |
| [Pillow](https://python-pillow.org/) | >= 10.0 | Image processing for the overlay icons |
| [PyAV](https://pyav.org/) | 16.1.0 | Audio decoding for faster-whisper |
| [NumPy](https://numpy.org/) | 2.3.5 | Audio buffers & frequency analysis |
| [huggingface_hub](https://github.com/huggingface/huggingface_hub) | 1.5.0 | Model loading helpers |
| [tokenizers](https://github.com/huggingface/tokenizers) | 0.22.2 | Whisper tokenisation |
| nvidia-cuda-runtime-cu12 | n/a | Bundled CUDA runtime (no toolkit install needed) |
| nvidia-cublas-cu12 | n/a | Bundled cuBLAS for GPU inference |
| nvidia-cudnn-cu12 | n/a | Bundled cuDNN for GPU inference |
| [PyInstaller](https://pyinstaller.org/) | 6.11.1 | Building the standalone `.exe` |
| Tkinter *(Python stdlib)* | n/a | Overlay UI toolkit |
| Win32 / ctypes *(Python stdlib)* | n/a | Text injection, DPI awareness, single-instance mutex |

## Project layout

```
silicant/
├── src/
│   ├── main.py              # Async orchestrator, wires all modules together
│   ├── audio_recorder.py    # sounddevice capture with auto-recovery
│   ├── transcriber.py       # faster-whisper streaming transcription
│   ├── text_injector.py     # Win32 SendInput text injection worker
│   ├── hotkey_manager.py    # pynput global hotkey listener
│   ├── overlay_ui.py        # Tkinter pill overlay, visualiser, notifications
│   ├── speech_filter.py     # Drops text that nobody said
│   ├── voice_levels.py      # Frequency analysis for the visualiser
│   ├── device_config.py     # Persistent user config (JSON)
│   └── logger.py            # One log file per start, keeps the last 12
├── tests/               # Automated tests
├── assets/              # Application icon
├── requirements.txt
├── version.txt          # Version information of the .exe
├── build/               # PyInstaller build scripts (not needed at runtime)
│   ├── build.bat
│   ├── main.spec
│   ├── copy_models.py
│   └── copy_cuda_dlls.py
└── docs/                # Screenshots used in this README
```

## License

Licensed under GPLv3, see LICENSE for details.
