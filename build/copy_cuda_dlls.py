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
"""Helper script: copies CUDA DLLs from nvidia packages into dist\Silicant\."""
import importlib.util
import shutil
from pathlib import Path

dst = Path("dist") / "Silicant" / "_internal"
spec = importlib.util.find_spec("nvidia")
if not spec or not spec.submodule_search_locations:
    print("  [HINWEIS] nvidia-Pakete nicht gefunden.")
    print("  Bitte ausfuehren: pip install nvidia-cuda-runtime-cu12 nvidia-cublas-cu12 nvidia-cudnn-cu12")
else:
    copied = 0
    for nvidia_root in spec.submodule_search_locations:
        for dll in Path(nvidia_root).glob("*/bin/*.dll"):
            shutil.copy2(dll, dst / dll.name)
            print("  Kopiert:", dll.name)
            copied += 1
    print(f"  {copied} CUDA-DLL(s) kopiert.")
