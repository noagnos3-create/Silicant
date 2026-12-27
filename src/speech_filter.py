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
speech_filter.py — Recognises text that Whisper made up.

Whisper always wants to write something. If it gets only a breath, a noise or
the last syllable of a word, it answers with typical phrases from its training
data (film subtitles such as "Untertitelung des ZDF, 2020") or with sentences
nobody said. The rules below only use evidence from the audio, never the mere
fact that a sentence occurs twice: people do repeat themselves.
"""

import re

# Nobody speaks this fast. Measured against the length of the detected speech
# including its margins; very fast speakers reach about 20.
MAX_CHARS_PER_SEC = 32

# Average word probability below which the model does not believe its own text.
# Real speech is usually above 0.8, made-up sentences are mostly below 0.25.
MIN_PROBABILITY = 0.3

# The phrases below are only accepted if the model clearly heard them.
MIN_PHRASE_PROBABILITY = 0.75
_PHRASES = {
    "vielen dank", "vielen dank fürs zuschauen", "vielen dank für's zuschauen",
    "danke fürs zuschauen", "vielen dank für die aufmerksamkeit",
    "bis zum nächsten mal", "tschüss",
    "you", "bye", "thank you", "thanks for watching", "thank you for watching",
    "merci", "merci d'avoir regardé cette vidéo",
    "grazie", "grazie per la visione", "grazie a tutti",
    "gracias", "gracias por ver el video", "gracias por ver el vídeo",
    "obrigado", "obrigada", "obrigado por assistir",
    "dank u wel", "bedankt voor het kijken",
    "dziękuję", "dziękuję za uwagę", "dziękuję za oglądanie",
}

# Credits of film subtitles, always as a complete segment.
_STATIONS = r"(?:zdf|ard|wdr|swr|br|ndr|mdr|orf|srf|funk)"
_CREDITS = re.compile(
    r"(?:untertitel|subtitle|sous-titr|sottotitol|subt[ií]tul|legenda|ondertitel|napisy)"
    r".*\bamara\W?org\b.*"
    rf"|untertitel(?:ung)?\W+(?:im auftrag )?(?:des |der |von )?{_STATIONS}\b"
    r"(?: für funk)?\W*(?:\d{4})?"
    rf"|(?:copyright )?{_STATIONS} \d{{4}}"
    r"|untertitel von stephanie geiges"
    r"|sous-titrage (?:st' ?501|société radio-canada)"
    r"|sottotitoli e revisione a cura di qtss"
    r"|transcription by castingwords",
    re.IGNORECASE,
)


def too_fast(segments, speech_sec: float) -> bool:
    """True if nobody could have said all of this within *speech_sec*."""
    chars = sum(len(s.text.strip()) for s in segments)
    return chars > MAX_CHARS_PER_SEC * speech_sec


def is_invented(segment) -> bool:
    """True if this segment was most likely never spoken."""
    text = segment.text.strip(" .,!?…-")
    if _CREDITS.fullmatch(text):
        return True
    words = segment.words
    if not words:
        return False
    probability = sum(w.probability for w in words) / len(words)
    if text.lower().replace("’", "'") in _PHRASES:
        return probability < MIN_PHRASE_PROBABILITY
    return probability < MIN_PROBABILITY
