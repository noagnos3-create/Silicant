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
logger.py — Zentrales Logging für Silicant.

Erstellt bei jedem Start eine neue Log-Datei:
  logs/silicant_YYYY-MM-DD_HH-MM-SS.log

Maximal 12 Dateien werden behalten. Älteste werden automatisch gelöscht.
Kein Konsolen-Output.

Setzt außerdem sys.excepthook, sodass jede nicht abgefangene Exception
automatisch ins Log landet — kein separater Early-Crash-Handler nötig.

Eigene Log-Level:
  TRANSCRIBED (25) — markiert finalisierten Sprach-zu-Text-Output im Log.

Log-Format:
  [HH:MM:SS] [LEVEL       ] [modul] nachricht
"""

import logging
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path


# ── Pfad ────────────────────────────────────────────────────────────────────
# Immer neben der EXE (bzw. neben logger.py im Dev-Modus),
# damit Beta-Tester die Datei direkt aus dem Programmordner schicken können.
_EXE_DIR = (
    Path(sys.executable).parent if getattr(sys, "frozen", False)
    else Path(os.path.abspath(__file__)).parent
)
_LOG_DIR = _EXE_DIR / "logs"

_MAX_LOG_FILES = 12

_FORMAT  = "[%(asctime)s] [%(levelname)-12s] [%(name)s] %(message)s"
_DATEFMT = "%H:%M:%S"

# ── Eigener Log-Level ────────────────────────────────────────────────────────
TRANSCRIBED = 25
logging.addLevelName(TRANSCRIBED, "TRANSCRIBED")

_initialized = False
_LOG_FILE: Path | None = None


def _cleanup_old_logs() -> None:
    """Löscht älteste Log-Dateien, wenn mehr als _MAX_LOG_FILES vorhanden sind."""
    # Der Dateiname enthält Datum und Uhrzeit. Nicht stat() benutzen: startet Silicant
    # doppelt, kann die andere Instanz die Datei gerade gelöscht haben.
    logs = sorted(_LOG_DIR.glob("silicant_*.log"), key=lambda p: p.name)
    for old in logs[:-_MAX_LOG_FILES]:
        try:
            old.unlink()
        except Exception:
            pass


# ── Uncaught-Exception-Handler ───────────────────────────────────────────────
def _handle_uncaught_exception(exc_type, exc_val, tb):
    """Fängt jede nicht behandelte Exception ab und schreibt sie ins Log.

    Wird als sys.excepthook registriert. Schreibt über den normalen Logger,
    falls dieser bereits initialisiert ist — sonst direkt in die Log-Datei
    als absoluter Fallback (z. B. bei einem Fehler während setup_logging()).
    """
    if issubclass(exc_type, KeyboardInterrupt):
        # Ctrl+C nicht loggen — Python-Standardverhalten beibehalten
        sys.__excepthook__(exc_type, exc_val, tb)
        return

    msg = "Nicht abgefangene Exception"
    if _initialized:
        logging.getLogger("main").critical(msg, exc_info=(exc_type, exc_val, tb))
    else:
        # Absoluter Fallback: direkt in die aktuelle Session-Datei schreiben
        try:
            _LOG_DIR.mkdir(parents=True, exist_ok=True)
            target = _LOG_FILE or _LOG_DIR / f"silicant_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.log"
            with open(target, "a", encoding="utf-8") as f:
                f.write(
                    f"\n[{datetime.now().strftime('%H:%M:%S')}]"
                    f" [CRITICAL     ] [main] {msg}:\n"
                )
                traceback.print_exception(exc_type, exc_val, tb, file=f)
        except Exception:
            pass  # Absoluter Notfall — nichts mehr möglich


sys.excepthook = _handle_uncaught_exception


# ── Logger-Initialisierung ───────────────────────────────────────────────────
def setup_logging() -> None:
    """Erstellt eine neue Session-Log-Datei und richtet den Root-Logger ein.
    Sicher mehrfach aufrufbar — initialisiert sich nur einmal.
    """
    global _initialized, _LOG_FILE
    if _initialized:
        return
    _initialized = True

    _LOG_DIR.mkdir(parents=True, exist_ok=True)

    _LOG_FILE = _LOG_DIR / f"silicant_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.log"
    _cleanup_old_logs()

    formatter = logging.Formatter(_FORMAT, datefmt=_DATEFMT)

    file_handler = logging.FileHandler(_LOG_FILE, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    root.addHandler(file_handler)

    # Gesprächige Drittanbieter-Logger dämpfen
    for noisy in ("httpx", "httpcore", "filelock"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    """Gibt einen benannten Logger zurück."""
    return logging.getLogger(name)


# Auto-Initialisierung beim ersten Import — kein expliziter setup_logging()-Aufruf nötig.
setup_logging()
