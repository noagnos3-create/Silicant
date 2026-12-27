"""Interplay of hotkey, microphone, transcription, typing and overlay."""

import asyncio
import threading
import time
import unittest
from unittest import mock

import main
import text_injector
from tests.test_transcriber import FakeModel, pcm, seg


class FakeUI:
    def __init__(self, **_kwargs):
        self.is_minimized, self.auto, self.recording, self.busy = True, False, False, False
        self.notification, self.log = None, []

    is_auto_expanded = property(lambda self: not self.is_minimized and self.auto)

    def expand(self, auto_close=False):
        self.is_minimized, self.auto = False, auto_close
        self.log.append("expand")

    def minimize(self):
        if not self.recording:
            self.is_minimized = True

    def set_recording(self, value): self.recording = value
    def set_busy(self, value): self.busy = value
    def show_notification(self, message, **_kwargs): self.notification = message
    def hide_notification(self): self.notification = None
    def update_status(self, _status): pass
    def update_levels(self, _frames): pass


class FakeRecorder:
    def __init__(self, loop, audio_queue, on_levels=None, on_error=None, on_ready=None):
        self.loop, self.audio_queue = loop, audio_queue
        self.on_error, self.on_ready = on_error, on_ready
        self.is_recording, self.broken = False, False

    def start(self):
        if self.broken:
            self.loop.call_soon_threadsafe(self.on_error, "Kein Mikrofon gefunden")
        else:
            self.is_recording = True
            self.loop.call_soon_threadsafe(self.on_ready)

    def stop(self):
        self.is_recording = False

    def say(self, seconds=0.5):
        assert self.is_recording
        self.audio_queue.put_nowait(pcm(seconds))


class AppFlowTest(unittest.TestCase):
    def setUp(self):
        self.typed = []
        self.type_delay = 0.0

        def fake_type(text, _queue):
            time.sleep(self.type_delay)
            self.typed.append(text)

        for target, value in (
            ("main.OverlayUI", FakeUI), ("main.AudioRecorder", FakeRecorder),
            ("main.HotkeyManager", mock.Mock()),
            ("text_injector._send_unicode_string_dynamic", fake_type),
            ("device_config._load", lambda: {}),
        ):
            patcher = mock.patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.app = main.SilicantApp()
        self.addCleanup(self.app._loop.close)
        self.addCleanup(self.app.injector.shutdown)

    def play(self, script, *results, on_call=None):
        self.app.transcriber._model = FakeModel(*results, on_call=on_call)

        async def run():
            await script(self.app)
            others = asyncio.all_tasks() - {asyncio.current_task()}
            if others:
                _done, pending = await asyncio.wait(others, timeout=5)
                self.assertFalse(pending, "a task hangs")
        self.app._loop.run_until_complete(run())

    def assert_idle(self):
        ui = self.app.ui
        self.assertEqual((ui.recording, ui.busy, ui.is_minimized), (False, False, True))
        self.assertFalse(self.app.recorder.is_recording)

    def test_normal_recording(self):
        async def script(app):
            app._prepare_recording()
            app.recorder.say()           # spoken before the hotkey is confirmed
            self.assertEqual(app.ui.log, [])
            app._start_recording()
            await asyncio.sleep(0.05)
            self.assertTrue(app.ui.recording and app.ui.busy)
            app._stop_recording()
        self.play(script, [seg(" Hallo", 0.4, 0.5)])
        self.assertEqual(self.typed, [" Hallo"])
        self.assertEqual(self.app.ui.log, ["expand"])
        self.assert_idle()

    def test_start_and_stop_in_the_same_moment(self):
        async def script(app):
            app._prepare_recording()
            app.recorder.say()
            app._start_recording()
            app._stop_recording()
        self.play(script, [seg(" Kurz", 0.4, 0.5)])
        self.assertEqual(self.typed, [" Kurz"])
        self.assert_idle()

    def test_screenshot_is_invisible(self):
        async def script(app):
            app.ui.notification = "Modell wird geladen"
            app._prepare_recording()
            app.recorder.say()
            await asyncio.sleep(0.02)
            app._cancel_recording()
        self.play(script, [seg(" Vielen Dank.", 0.4, 0.99)])
        self.assertEqual((self.typed, self.app.ui.log), ([], []))
        self.assertEqual(self.app.ui.notification, "Modell wird geladen")
        self.assert_idle()

    def test_slow_screenshot_types_nothing(self):
        async def script(app):
            app._prepare_recording()
            app._start_recording()
            app.recorder.say()
            await asyncio.sleep(0.05)
            app._cancel_recording()
        self.play(script, [seg(" Vielen Dank.", 0.4, 0.99)])
        self.assertEqual(self.typed, [])
        self.assert_idle()

    def test_screenshot_right_after_dictation_keeps_the_text(self):
        async def script(app):
            app._prepare_recording()
            app._start_recording()
            app.recorder.say()
            app._stop_recording()
            app._prepare_recording()     # previous text is still being computed
            app.recorder.say()
            await asyncio.sleep(0.02)
            app._cancel_recording()
        self.play(script, [seg(" Wichtig", 0.4, 0.5)], [seg(" FALSCH", 0.4, 0.99)])
        self.assertEqual(self.typed, [" Wichtig"])
        self.assert_idle()

    def quick_restart(self, second_part):
        """Start a new recording while the final text of the last one is computed."""
        self.type_delay = 0.1
        entered, release = threading.Event(), threading.Event()

        def slow_first_inference():
            if not entered.is_set():
                entered.set()
                release.wait(3)

        async def script(app):
            app._prepare_recording()
            app._start_recording()
            app.recorder.say()
            app._stop_recording()
            await asyncio.to_thread(entered.wait, 3)
            app._prepare_recording()
            app._start_recording()
            app.recorder.say()
            await second_part(app, release.set)
        self.play(script, [seg(" Eins", 0.4, 0.5)], [seg(" Zwei", 0.4, 0.5)],
                  on_call=slow_first_inference)
        self.assertEqual(self.typed, [" Eins", " Zwei"])
        self.assert_idle()

    def test_quick_restart_keeps_both_texts_in_order(self):
        async def second_part(app, finish_first):
            app._stop_recording()          # second one ends before the first is done
            await asyncio.sleep(0.3)
            finish_first()
        self.quick_restart(second_part)

    def test_quick_restart_keeps_the_overlay_open(self):
        async def second_part(app, finish_first):
            finish_first()
            await asyncio.sleep(0.4)
            # The first recording is finished; the second one still owns the UI
            self.assertTrue(app.ui.recording and app.ui.busy and not app.ui.is_minimized)
            app._stop_recording()
        self.quick_restart(second_part)

    def test_missing_microphone(self):
        async def script(app):
            app.recorder.broken = True
            app._prepare_recording()
            await asyncio.sleep(0.02)
            app._cancel_recording()
            await asyncio.sleep(0.02)
            self.assertIsNone(app.ui.notification)     # screenshot: no message
            app._prepare_recording()
            await asyncio.sleep(0.02)
            app._start_recording()
            await asyncio.sleep(0.02)
            self.assertEqual(app.ui.notification, "Kein Mikrofon gefunden")
            app.recorder.broken = False
            app.recorder.start()                       # automatic recovery
            await asyncio.sleep(0.02)
            self.assertIsNone(app.ui.notification)
            app._stop_recording()
        self.play(script)
        self.assert_idle()


class InjectorTest(unittest.TestCase):
    def test_new_session_does_not_drop_waiting_text(self):
        typed, gate = [], threading.Event()

        def fake_type(text, _queue):
            gate.wait(3)
            typed.append(text)

        with mock.patch.object(text_injector, "_send_unicode_string_dynamic", fake_type):
            injector = text_injector.TextInjector()
            injector.inject_final_block("Eins")
            injector.inject_final_block("zwei")
            injector.reset()
            injector.inject_final_block("Neu")
            gate.set()
            injector.finalize()
            injector.shutdown()
        self.assertEqual(typed, ["Eins", " zwei", "Neu"])


if __name__ == "__main__":
    unittest.main()
