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
