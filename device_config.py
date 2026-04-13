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


def get_selected_language() -> str:
    """Return the saved language ISO code. Defaults to 'de'."""
    try:
        return _load().get("selected_language", "de")
    except Exception as e:
        logger.warning("get_selected_language failed: %s", e)
        return "de"


def save_language_selection(language: str) -> None:
    """Persist a user-selected language code, preserving all other settings."""
    try:
        data = _load()
        data["selected_language"] = language
        _save(data)
        logger.info("Language selection saved: language=%s", language)
    except Exception as e:
        logger.error("Failed to save language selection: %s", e)


def get_click_sounds_enabled() -> bool:
    """Return whether click sounds are enabled. Defaults to True."""
    try:
        return _load().get("click_sounds_enabled", True)
    except Exception as e:
        logger.warning("get_click_sounds_enabled failed: %s", e)
        return True


def save_click_sounds_enabled(enabled: bool) -> None:
    """Persist the click sounds on/off setting."""
    try:
        data = _load()
        data["click_sounds_enabled"] = enabled
        _save(data)
        logger.info("Click sounds saved: %s", enabled)
    except Exception as e:
        logger.error("Failed to save click sounds setting: %s", e)


# ── Internal helpers ──────────────────────────────────────────────────────────

def _load() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(data: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
