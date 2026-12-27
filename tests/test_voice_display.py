"""Voice display and overlay: bars follow the sounds, off button, no click sound."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest import mock

import numpy as np

import audio_recorder
import overlay_ui
from voice_levels import BAND_COUNT, SAMPLE_RATE, VoiceAnalyzer

RNG = np.random.RandomState(0)


def tone(hz, seconds=0.5, volume=0.1):
    t = np.arange(int(seconds * SAMPLE_RATE)) / SAMPLE_RATE
    return (np.sin(2 * np.pi * hz * t) * volume * 32767).astype(np.int16)


def noise(seconds, volume):
    return (RNG.randn(int(seconds * SAMPLE_RATE)) * volume * 32767).astype(np.int16)


class VoiceAnalyzerTest(unittest.TestCase):
    def levels(self, samples, analyzer=None):
        """Mean level per band over the second half of *samples*, in 100 ms chunks."""
        analyzer = analyzer or VoiceAnalyzer()
        frames = []
        for i in range(0, len(samples), 1600):
            result = analyzer.process(samples[i:i + 1600])
            self.assertEqual(len(result), 5)         # one every 20 ms
            frames += result
        self.assertTrue(all(0.0 <= x <= 1.0 for f in frames for x in f))
        return np.mean(frames[len(frames) // 2:], axis=0)

    def test_low_and_high_sounds_move_different_bars(self):
        low, high = self.levels(tone(200)), self.levels(tone(5000))
        self.assertEqual((low.argmax(), high.argmax()), (1, BAND_COUNT - 1))
        self.assertGreater(low[1], 0.8)
        self.assertLess(low[-1], 0.1)
        self.assertGreater(high[-1], 0.8)
        self.assertLess(high[0], 0.1)

    def test_quiet_voice_is_still_visible(self):
        self.assertGreater(self.levels(tone(300, volume=0.01)).max(), 0.5)

    def test_silence_is_flat(self):
        self.assertEqual(self.levels(np.zeros(8000, np.int16)).max(), 0.0)

    def test_background_noise_settles(self):
        self.assertLess(self.levels(noise(12, 0.001)).max(), 0.1)

    def test_voice_over_background_noise(self):
        analyzer = VoiceAnalyzer()
        self.levels(noise(6, 0.001), analyzer)
        analyzer.reset()
        voice = tone(300, 1) + noise(1, 0.001)
        self.assertGreater(self.levels(voice, analyzer).max(), 0.6)


class RecorderTest(unittest.TestCase):
    def callback(self, on_levels, analyzer=None):
        queue = asyncio.Queue()
        loop = SimpleNamespace(call_soon_threadsafe=lambda f, *a: f(*a))
        recorder = audio_recorder.AudioRecorder(loop, queue, on_levels=on_levels)
        recorder._recording = True
        if analyzer:
            recorder._analyzer = analyzer
        chunk = tone(300, 0.1).reshape(-1, 1)
        recorder._audio_callback(chunk, len(chunk), None, None)
        return queue, chunk

    def test_audio_and_levels(self):
        frames = []
        queue, chunk = self.callback(frames.extend)
        self.assertEqual(queue.get_nowait(), chunk.tobytes())
        self.assertEqual((len(frames), len(frames[0])), (5, BAND_COUNT))

    def test_broken_display_never_costs_audio(self):
        queue, chunk = self.callback(print, mock.Mock(**{"process.side_effect": ValueError}))
        self.assertEqual(queue.get_nowait(), chunk.tobytes())


class OverlayTest(unittest.TestCase):
    """Uses the real overlay window (it appears for a moment)."""

    def setUp(self):
        self.quit = mock.Mock()
        self.ui = overlay_ui.OverlayUI(on_quit=self.quit)
        self.addCleanup(self.ui.destroy)

    def run_ui(self, seconds):
        end = overlay_ui.time.time() + seconds
        while overlay_ui.time.time() < end and not self.quit.called:
            self.ui.update()

    def click_menu(self, x, y=18):
        self.ui._power_pill._on_release(SimpleNamespace(x=x, y=y))

    def test_click_on_microphone_only_closes_the_menu(self):
        self.ui._on_right_click(None)
        self.run_ui(0.5)
        items = len(self.ui.canvas.find_withtag("vis_mic"))
        self.ui._on_press(SimpleNamespace(x_root=0, y_root=0))
        self.ui._on_release(SimpleNamespace(x=22, y=25))
        self.run_ui(0.1)
        self.assertFalse(self.ui._menu_visible)
        self.assertEqual(items, 4)        # microphone without a line through it
        self.assertEqual(len(self.ui.canvas.find_withtag("vis_mic")), 4)

    def test_off_button_quits(self):
        self.ui._on_right_click(None)
        self.run_ui(0.1)
        self.click_menu(18)
        self.run_ui(3)
        self.quit.assert_called_once()

    def test_releasing_the_mouse_outside_the_off_button_does_nothing(self):
        self.ui._on_right_click(None)
        for x, y in ((-5, 18), (60, 18), (18, 60)):
            self.click_menu(x, y)
        self.run_ui(0.2)
        self.assertTrue(self.ui._menu_visible)
        self.quit.assert_not_called()

    def test_bars_follow_the_levels_and_come_to_rest(self):
        ui, middle = self.ui, overlay_ui.VIS_BAR_COUNT // 2
        ui.expand()
        self.run_ui(0.5)
        ui.set_recording(True)
        for _ in range(4):
            ui.update_levels([[0.0] * (BAND_COUNT - 1) + [1.0]] * 5)     # like "sss"
            self.run_ui(0.1)
        self.assertGreater(min(ui._bar_heights[0], ui._bar_heights[-1]), 25)
        self.assertLess(ui._bar_heights[middle], 7)
        ui.set_recording(False)
        self.run_ui(1.0)
        self.assertAlmostEqual(max(ui._bar_heights), overlay_ui.VIS_HEIGHT_MIN, delta=0.3)

    def test_theme_change_while_running(self):
        ui = self.ui
        ui._on_right_click(None)
        for dark in (True, False, True):
            with mock.patch("overlay_ui._detect_dark_mode", lambda dark=dark: dark):
                ui._last_theme_check = 0.0
                self.run_ui(0.15)
                self.assertEqual(ui._is_dark, dark)


if __name__ == "__main__":
    unittest.main()
