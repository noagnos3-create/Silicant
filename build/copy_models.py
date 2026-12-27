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
"""Helper script: copies the Whisper model folder into dist\\Silicant\\."""
import shutil
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
DIST = Path(__file__).resolve().parent / "dist" / "Silicant"

MODEL = "model-large-v3-turbo"
# preprocessor_config.json is essential: large-v3 models use 128 instead of 80 mel bands.
FILES = ["model.bin", "config.json", "preprocessor_config.json", "tokenizer.json", "vocabulary.json"]

missing = [file for file in FILES if not (PROJECT / MODEL / file).is_file()]
if missing:
    print(f"  [FEHLER] In '{PROJECT / MODEL}' fehlt: {', '.join(missing)}")
    sys.exit(1)

(DIST / MODEL).mkdir(parents=True, exist_ok=True)
for file in FILES:
    shutil.copy2(PROJECT / MODEL / file, DIST / MODEL / file)
    print(f"  Kopiert: {MODEL}/{file}")
