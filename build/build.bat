@echo off
:: Build script for Silicant
:: Doppelklick oder Aufruf aus dem Terminal — beides funktioniert.
setlocal enabledelayedexpansion

:: Arbeitsverzeichnis auf den Ordner dieser .bat-Datei setzen
cd /d "%~dp0"

echo ============================================================
echo  Silicant Build
echo ============================================================
echo.

:: --- Python verfuegbar? ---
where python >nul 2>&1
if errorlevel 1 (
    echo [FEHLER] Python nicht gefunden. Bitte Python installieren und zum PATH hinzufuegen.
    echo.
    pause
    exit /b 1
)

:: --- PyInstaller verfuegbar? ---
python -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    echo [FEHLER] PyInstaller nicht gefunden.
    echo         Bitte ausfuehren:  pip install pyinstaller
    echo.
    pause
    exit /b 1
)

:: --- Build starten ---
echo [1/4] Starte PyInstaller...
echo.
python -m PyInstaller --noconfirm main.spec
if errorlevel 1 (
    echo.
    echo [FEHLER] Build fehlgeschlagen. Siehe Ausgabe oben.
    pause
    exit /b 1
)

:: --- CUDA-DLLs kopieren (GPU-Unterstuetzung ohne System-Installation) ---
echo.
echo [2/4] Kopiere CUDA-Bibliotheken nach dist\Silicant\ ...
python copy_cuda_dlls.py

:: --- Modelle in dist-Ordner kopieren ---
echo.
echo [3/4] Kopiere Whisper-Modelle nach dist\Silicant\ ...
python copy_models.py
if errorlevel 1 (
    echo [FEHLER] Modell-Kopieren fehlgeschlagen.
    pause
    exit /b 1
)

:done
echo.
echo [4/4] Fertig!
echo.
echo  Ausgabe:       dist\Silicant\Silicant.exe
echo  Medium-Modell: dist\Silicant\model-medium\
echo  Small-Modell:  dist\Silicant\model-small\
echo  CUDA-DLLs:     dist\Silicant\_internal\ (cublas64_12.dll etc.)
echo.
pause
