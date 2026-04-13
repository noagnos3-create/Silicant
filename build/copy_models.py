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
"""Helper script: copies both Whisper model folders into dist\Silicant\."""
import shutil
import sys
from pathlib import Path

MODELS = [
    ("Modell faster wispr medium int8", "model-medium"),
    ("Modell faster wispr small int8",  "model-small"),
]
# (src_name, dst_name_in_dst)
FILES = ["model.bin", "tokenizer.json", "vocabulary.txt"]
# config.json is copied with a different destination name
CONFIG_SRC = "config.json"
CONFIG_DST = "config.json"

errors = 0
for src_name, dst_name in MODELS:
    src = Path(src_name)
    dst = Path("dist") / "Silicant" / dst_name

    if not (src / "model.bin").is_file():
        print(f"  [FEHLER] model.bin nicht gefunden in '{src_name}'")
        errors += 1
        continue

    dst.mkdir(parents=True, exist_ok=True)
    for f in FILES:
        src_file = src / f
        if src_file.is_file():
            shutil.copy2(src_file, dst / f)
            print(f"  Kopiert: {dst_name}/{f}")
        else:
            print(f"  [WARNUNG] Datei fehlt: {src_name}/{f}")

    src_config = src / CONFIG_SRC
    if src_config.is_file():
        shutil.copy2(src_config, dst / CONFIG_DST)
        print(f"  Kopiert: {dst_name}/{CONFIG_DST}  (aus {CONFIG_SRC})")
    else:
        print(f"  [WARNUNG] Datei fehlt: {src_name}/{CONFIG_SRC}")

if errors:
    sys.exit(1)
