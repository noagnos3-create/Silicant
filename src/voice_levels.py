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
voice_levels.py — Turns microphone audio into levels for the voice display.

Splits the voice into frequency bands, from low (vowels, hum of the voice) to
high (hissing sounds such as "s" or "z"), so that the overlay reacts to what is
being said and not only to how loud it is.
"""

import numpy as np

SAMPLE_RATE = 16_000
BAND_COUNT  = 8
FRAME_SEC   = 0.02                              # one set of levels every 20 ms

_HOP    = int(FRAME_SEC * SAMPLE_RATE)
_WINDOW = 2 * _HOP
_FFT    = 1024

# High sounds carry far less energy than low ones. These gains (dB per band)
# make all bands use about the same range for normal speech.
_BAND_GAIN = np.array([0, 0, 3, 8, 16, 21, 25, 30], dtype=np.float32)

_RANGE_DB   = 26.0    # from "bar at rest" to "full height"
_MIN_REF_DB = 2.0     # quieter voices are not amplified any further
_REF_DECAY  = 4.0     # dB per second the reference sinks after loud passages
_NOISE_RISE = 3.0     # dB per second the estimated background noise may rise
_NOISE_GATE = 10.0    # dB above the background noise before a bar moves


class VoiceAnalyzer:
    """Converts consecutive audio chunks into band levels between 0 and 1."""

    def __init__(self):
        edges = np.geomspace(120, 6000, BAND_COUNT + 1)
        freqs = np.fft.rfftfreq(_FFT, 1 / SAMPLE_RATE)
        self._bands = [np.flatnonzero((freqs >= lo) & (freqs < hi))
                       for lo, hi in zip(edges, edges[1:])]
        self._window = np.hanning(_WINDOW).astype(np.float32)
        self._noise = np.full(BAND_COUNT, -18.0, dtype=np.float32)
        self.reset()

    def reset(self):
        """Start of a new recording. The background noise estimate is kept."""
        self._tail = np.zeros(_WINDOW - _HOP, dtype=np.float32)
        self._ref = _MIN_REF_DB   # the first loud sound raises it immediately

    def process(self, samples: np.ndarray) -> list[list[float]]:
        """Return one list of BAND_COUNT levels per FRAME_SEC of *samples* (int16)."""
        audio = np.concatenate([self._tail, samples.astype(np.float32) / 32768.0])
        frames = []
        for start in range(0, len(audio) - _WINDOW + 1, _HOP):
            spectrum = np.fft.rfft(audio[start:start + _WINDOW] * self._window, _FFT)
            power = np.abs(spectrum) ** 2
            db = np.array([10 * np.log10(power[band].mean() + 1e-9) for band in self._bands],
                          dtype=np.float32) + _BAND_GAIN
            frames.append(self._to_levels(db))
        self._tail = audio[len(audio) - (_WINDOW - _HOP):]
        return frames

    def _to_levels(self, db: np.ndarray) -> list[float]:
        # Automatic gain: full height = loudest recent sound of this voice
        self._ref = max(float(db.max()), self._ref - _REF_DECAY * FRAME_SEC, _MIN_REF_DB)
        level = np.clip((db - (self._ref - _RANGE_DB)) / _RANGE_DB, 0.0, 1.0)

        # Steady background noise (fan, hiss) must not move the bars
        self._noise = np.maximum(np.minimum(self._noise + _NOISE_RISE * FRAME_SEC, db), -40.0)
        gate = np.clip((db - self._noise - _NOISE_GATE) / 8.0, 0.0, 1.0)
        return (level ** 1.2 * gate).tolist()
