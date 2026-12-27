"""Automated tests for Silicant.

Run from the project folder:  venv\\Scripts\\python -m unittest discover -t . -s tests

No microphone, model, GPU or real key presses are needed: everything that
touches the hardware is replaced by stand-ins.
"""

import logging
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

# The real logger creates a file per start and deletes old ones — not in tests.
_logger = types.ModuleType("logger")
_logger.TRANSCRIBED = 25
_logger._LOG_FILE = None
_logger.get_logger = logging.getLogger
sys.modules["logger"] = _logger
logging.disable(logging.CRITICAL)

# Skip loading the real speech engine and its CUDA libraries.
_whisper = types.ModuleType("faster_whisper")
_whisper.WhisperModel = object
sys.modules["faster_whisper"] = _whisper
_vad = types.ModuleType("faster_whisper.vad")
_vad.VadOptions = dict
_vad.get_speech_timestamps = lambda _audio, _options: []     # nobody speaks
sys.modules["faster_whisper.vad"] = _vad
for _name in ("nvidia", "ctranslate2", "huggingface_hub", "tokenizers"):
    sys.modules[_name] = types.ModuleType(_name)
