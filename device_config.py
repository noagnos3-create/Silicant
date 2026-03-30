"""
device_config.py — Persistent device configuration for Silicant.

Stores the result of the first-launch speed benchmark in a small JSON
file (silicant_config.json). In the compiled build it lives inside the
_internal subfolder to keep the installation root tidy. In dev it sits
next to this .py file.
"""

import json
import os
import sys
from pathlib import Path

from logger import get_logger

logger = get_logger("device_config")

# ── Paths ────────────────────────────────────────────────────────────────────
# EXE_DIR — directory that holds Silicant.exe (or this .py in dev).
EXE_DIR = (
    Path(sys.executable).parent
    if getattr(sys, "frozen", False)
    else Path(os.path.dirname(os.path.abspath(__file__)))
)

# In the compiled build: store config inside _internal/config/ to keep _internal tidy.
# In dev: store next to this .py file.
if getattr(sys, "frozen", False):
    CONFIG_PATH = EXE_DIR / "_internal" / "config" / "silicant_config.json"
else:
    CONFIG_PATH = EXE_DIR / "silicant_config.json"


# ── Public API ────────────────────────────────────────────────────────────────

def is_first_launch() -> bool:
    """Return True if no benchmark result has been saved yet."""
    try:
        return not CONFIG_PATH.exists() or not _load().get("benchmark_completed", False)
    except Exception as e:
        logger.warning("is_first_launch check failed: %s", e)
        return True


def get_selected_model() -> str:
    """Return the saved model size ('medium' or 'small'). Defaults to 'medium'."""
    try:
        return _load().get("selected_model", "medium")
    except Exception as e:
        logger.warning("get_selected_model failed: %s", e)
        return "medium"


def save_benchmark_result(model_size: str) -> None:
    """Persist the benchmark result so future launches skip the benchmark."""
    try:
        _save({"benchmark_completed": True, "selected_model": model_size})
        logger.info("Benchmark result saved: model=%s", model_size)
    except Exception as e:
        logger.error("Failed to save benchmark result: %s", e)


def save_model_selection(model_size: str) -> None:
    """Persist a user-selected model size, preserving the benchmark result."""
    try:
        data = _load()
        data["selected_model"] = model_size
        _save(data)
        logger.info("Model selection saved: model=%s", model_size)
    except Exception as e:
        logger.error("Failed to save model selection: %s", e)


# ── Internal helpers ──────────────────────────────────────────────────────────

def _load() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(data: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
