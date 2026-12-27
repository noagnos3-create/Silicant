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
device_config.py — Persistent user configuration for Silicant.

Stores the selected language in a small JSON file (silicant_config.json). In the compiled build it lives inside the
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


# ── Internal helpers ──────────────────────────────────────────────────────────

def _load() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(data: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
