# -*- mode: python ; coding: utf-8 -*-
#
# PyInstaller spec file for Silicant.
#
# Build with:
#   pyinstaller main.spec
#
# Or from scratch (generates a new spec):
#   pyinstaller --collect-all faster_whisper \
#               --collect-all ctranslate2 \
#               --collect-all pynput \
#               --collect-all sounddevice \
#               --collect-all PIL \
#               --hidden-import huggingface_hub \
#               --hidden-import tokenizers \
#               --hidden-import pynput.keyboard._win32 \
#               --hidden-import pynput.mouse._win32 \
#               --hidden-import PIL.Image \
#               --hidden-import PIL.ImageDraw \
#               --hidden-import PIL.ImageFile \
#               --hidden-import PIL.PngImagePlugin \
#               --noconsole \
#               main.py

from importlib.util import find_spec

from PyInstaller.utils.hooks import collect_all

# PyInstaller only warns about missing packages, and the finished .exe would not start.
missing = [name for name in (
    'faster_whisper', 'ctranslate2', 'pynput', 'sounddevice', 'numpy', 'PIL',
    'huggingface_hub', 'tokenizers', 'av',
) if find_spec(name) is None]
if missing:
    raise SystemExit(f"Missing packages: {', '.join(missing)}. Run: pip install -r requirements.txt")

# Collect all files (binaries, data, hiddenimports) for dynamically-loaded packages
datas_fw,     binaries_fw,     hiddenimports_fw     = collect_all('faster_whisper')
datas_ct2,    binaries_ct2,    hiddenimports_ct2    = collect_all('ctranslate2')
datas_pynput, binaries_pynput, hiddenimports_pynput = collect_all('pynput')
datas_sd,     binaries_sd,     hiddenimports_sd     = collect_all('sounddevice')
datas_np,     binaries_np,     hiddenimports_np     = collect_all('numpy')
datas_pil,    binaries_pil,    hiddenimports_pil    = collect_all('PIL')

a = Analysis(
    ['../src/main.py'],
    pathex=[],
    binaries=binaries_fw + binaries_ct2 + binaries_pynput + binaries_sd + binaries_np + binaries_pil,
    datas=datas_fw + datas_ct2 + datas_pynput + datas_sd + datas_np + datas_pil,
    hiddenimports=(
        hiddenimports_fw
        + hiddenimports_ct2
        + hiddenimports_pynput
        + hiddenimports_sd
        + hiddenimports_np
        + hiddenimports_pil
        + [
            'huggingface_hub',
            'tokenizers',
            'pynput.keyboard._win32',
            'pynput.mouse._win32',
            'PIL.Image',
            'PIL.ImageDraw',
            'PIL.ImageFile',       # base class required by all PIL format plugins
            'PIL.PngImagePlugin',  # needed for img.save(buf, format='PNG') at runtime
        ]
    ),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['torch', 'torchaudio', 'torchvision'],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Silicant',
    icon='../assets/Logo-Silicant-dark-mode.ico',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,       # No console window (GUI app)
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version='../version.txt',   # Windows VERSIONINFO: Produktname, Hersteller, Version
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='Silicant',
)
