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
:: Zuerst das des Projekts (venv): ein anderes hat die noetigen Pakete meist nicht.
set "PYTHON=%~dp0..\venv\Scripts\python.exe"
if not exist "%PYTHON%" set "PYTHON=python"
echo Python: %PYTHON%
echo.
"%PYTHON%" --version >nul 2>&1
if errorlevel 1 (
    echo [FEHLER] Python nicht gefunden. Bitte Python installieren und zum PATH hinzufuegen.
    echo.
    pause
    exit /b 1
)

:: --- PyInstaller verfuegbar? ---
"%PYTHON%" -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    echo [FEHLER] PyInstaller nicht gefunden.
    echo         Bitte ausfuehren:  pip install -r requirements.txt
    echo.
    pause
    exit /b 1
)

:: --- Build starten ---
echo [1/4] Starte PyInstaller...
echo.
:: --clean: Zwischendateien einer anderen PyInstaller-Version machen die .exe kaputt
"%PYTHON%" -m PyInstaller --noconfirm --clean main.spec
if errorlevel 1 (
    echo.
    echo [FEHLER] Build fehlgeschlagen. Siehe Ausgabe oben.
    pause
    exit /b 1
)

:: --- CUDA-DLLs kopieren (GPU-Unterstuetzung ohne System-Installation) ---
echo.
echo [2/4] Kopiere CUDA-Bibliotheken nach dist\Silicant\ ...
"%PYTHON%" copy_cuda_dlls.py

:: --- Modelle in dist-Ordner kopieren ---
echo.
echo [3/4] Kopiere Whisper-Modell nach dist\Silicant\ ...
"%PYTHON%" copy_models.py
if errorlevel 1 (
    echo [FEHLER] Modell-Kopieren fehlgeschlagen.
    pause
    exit /b 1
)

:done
echo.
echo [4/4] Fertig!
echo.
echo  Ausgabe:        dist\Silicant\Silicant.exe
echo  Whisper-Modell: dist\Silicant\model-large-v3-turbo\
echo  CUDA-DLLs:      dist\Silicant\_internal\ (cublas64_12.dll etc.)
echo.
pause
