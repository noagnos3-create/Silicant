"""Hotkey detection: Shift+Win triggers Silicant, other shortcuts do not."""

import random
import unittest
from types import SimpleNamespace
from unittest import mock

import hotkey_manager as hk
from pynput.keyboard import Key, KeyCode

SHIFT, WIN, CTRL, ALT = Key.shift, Key.cmd, Key.ctrl_l, Key.alt_l
S, L = KeyCode.from_vk(0x53), KeyCode.from_vk(0x4C)


class FakeTimer:
    def __init__(self, delay, func):
        self.delay, self.func, self.cancelled = delay, func, False

    def start(self):
        self.due = Rig.clock + self.delay

    def cancel(self):
        self.cancelled = True


class Rig:
    """HotkeyManager with a controllable clock and a fake physical keyboard."""

    clock = 1000.0

    def __init__(self, test):
        self.events = []
        self.physical = set()
        for target, value in (
            ("threading.Timer", FakeTimer),
            ("time", SimpleNamespace(monotonic=lambda: Rig.clock)),
            ("_is_physically_down", lambda name: name in self.physical),
        ):
            patcher = mock.patch(f"hotkey_manager.{target}", value)
            patcher.start()
            test.addCleanup(patcher.stop)
        loop = SimpleNamespace(call_soon_threadsafe=lambda cb: cb())
        self.m = hk.HotkeyManager(
            loop,
            on_start=lambda: self.events.append("start"),
            on_stop=lambda: self.events.append("stop"),
            on_prepare=lambda: self.events.append("prepare"),
            on_cancel=lambda: self.events.append("cancel"),
        )

    def wait(self, seconds):
        end = Rig.clock + seconds
        timer = self.m._confirm_timer
        if timer is not None and not timer.cancelled and timer.due <= end:
            Rig.clock = timer.due
            timer.func()
        Rig.clock = end

    def down(self, *keys, injected=False):
        for key in keys:
            self.physical.add(self.m._normalise(key))
            self.m._on_press(key, injected)

    def up(self, *keys, seen=True):
        for key in keys:
            self.physical.discard(self.m._normalise(key))
            if seen:
                self.m._on_release(key, False)

    def tap(self):
        self.down(SHIFT, WIN)
        self.wait(0.1)
        self.up(WIN, SHIFT)


class HotkeyTest(unittest.TestCase):
    def setUp(self):
        self.r = Rig(self)

    # ── The hotkey itself keeps working ─────────────────────────────
    def test_hold_to_talk(self):
        for order in ((SHIFT, WIN), (WIN, SHIFT)):
            self.r.events.clear()
            self.r.down(*order)
            self.assertEqual(self.r.events, ["prepare"])
            self.r.wait(3)
            self.assertEqual(self.r.events, ["prepare", "start"])
            self.r.up(*order)
            self.assertEqual(self.r.events, ["prepare", "start", "stop"])

    def test_tap_to_toggle(self):
        self.r.tap()
        self.assertEqual(self.r.events, ["prepare", "start"])
        self.r.wait(20)
        self.assertTrue(self.r.m.is_recording)
        self.r.tap()
        self.assertEqual(self.r.events, ["prepare", "start", "stop"])
        self.assertFalse(self.r.m.is_recording)

    def test_release_between_confirm_and_tap_threshold_is_a_tap(self):
        self.r.down(SHIFT, WIN)
        self.r.wait(0.3)
        self.r.up(WIN, SHIFT)
        self.assertEqual(self.r.events, ["prepare", "start"])
        self.assertTrue(self.r.m.is_recording)

    def test_auto_repeat_does_not_restart_after_stop(self):
        self.r.tap()
        self.r.wait(5)
        self.r.down(SHIFT, WIN)
        for _ in range(30):          # second tap held, keyboard repeats Win
            self.r.wait(0.05)
            self.r.down(WIN)
        self.r.up(WIN, SHIFT)
        self.assertEqual(self.r.events, ["prepare", "start", "stop"])

    def test_text_typed_by_silicant_does_not_cancel(self):
        self.r.down(SHIFT, WIN)
        self.r.wait(0.5)
        for char in "Hallo Welt":
            self.r.down(KeyCode.from_char(char), injected=True)
        self.r.wait(2)
        self.r.up(SHIFT, WIN)
        self.assertEqual(self.r.events, ["prepare", "start", "stop"])

    # ── Bug 2: other shortcuts containing Shift+Win ─────────────────
    def test_screenshot_never_starts(self):
        for third in (S, Key.left, Key.right, CTRL, ALT):
            for hold in (0.0, 0.1, 0.24):
                with self.subTest(third=third, hold=hold):
                    self.r.events.clear()
                    self.r.down(WIN, SHIFT)
                    self.r.wait(hold)
                    self.r.down(third)
                    self.r.wait(3)
                    self.r.up(third, SHIFT, WIN)
                    self.assertEqual(self.r.events, ["prepare", "cancel"])
                    self.assertFalse(self.r.m.is_recording)

    def test_slow_screenshot_is_cancelled(self):
        self.r.down(WIN, SHIFT)
        self.r.wait(1.0)
        self.r.down(S)
        self.r.up(S, SHIFT, WIN)
        self.assertEqual(self.r.events, ["prepare", "start", "cancel"])

    def test_repeated_third_key_while_held(self):
        self.r.down(WIN, SHIFT, Key.left, Key.left, Key.left)
        self.r.up(Key.left)
        self.r.down(Key.right)
        self.r.up(Key.right, SHIFT, WIN)
        self.assertEqual(self.r.events, ["prepare", "cancel"])

    def test_hotkey_works_right_after_screenshot(self):
        self.r.down(WIN, SHIFT, S)
        self.r.up(S, SHIFT, WIN)
        self.r.events.clear()
        self.r.tap()
        self.assertEqual(self.r.events, ["prepare", "start"])

    def test_screenshot_while_dictating_keeps_recording(self):
        self.r.tap()
        self.r.wait(5)
        self.r.down(WIN, SHIFT, S)
        self.r.up(S, SHIFT, WIN)
        self.assertEqual(self.r.events, ["prepare", "start"])
        self.assertTrue(self.r.m.is_recording)
        self.r.tap()
        self.assertEqual(self.r.events, ["prepare", "start", "stop"])

    def test_accidental_key_during_long_hold_keeps_dictation(self):
        self.r.down(SHIFT, WIN)
        self.r.wait(8)
        self.r.down(S)
        self.r.up(S)
        self.r.up(SHIFT, WIN)
        self.assertEqual(self.r.events, ["prepare", "start", "stop"])

    def test_ctrl_held_first(self):
        self.r.down(CTRL, WIN, SHIFT)
        self.r.wait(1)
        self.r.up(SHIFT, WIN, CTRL)
        self.assertEqual(self.r.events, [])

    # ── Bug 3: releases that Silicant never sees ────────────────────
    def test_win_l_then_shift(self):
        self.r.down(WIN, L)
        self.r.up(L, WIN, seen=False)
        self.r.wait(0.2)
        self.r.down(SHIFT)
        self.r.up(SHIFT)
        self.assertEqual(self.r.events, [])
        self.r.tap()
        self.assertEqual(self.r.events, ["prepare", "start"])

    def test_any_missed_release_then_other_key(self):
        for stuck, pressed in ((WIN, SHIFT), (SHIFT, WIN)):
            with self.subTest(stuck=stuck):
                self.r.events.clear()
                self.r.down(stuck)
                self.r.up(stuck, seen=False)
                self.r.wait(30)
                self.r.down(pressed)
                self.r.up(pressed)
                self.assertEqual(self.r.events, [])

    def test_missed_ctrl_release_does_not_block_hotkey(self):
        self.r.down(CTRL)
        self.r.up(CTRL, seen=False)
        self.r.wait(5)
        self.r.tap()
        self.assertEqual(self.r.events, ["prepare", "start"])

    def test_really_held_shift_still_counts(self):
        self.r.down(SHIFT)
        self.r.wait(5)
        self.r.down(WIN)
        self.r.wait(1)
        self.assertEqual(self.r.events, ["prepare", "start"])

    def test_lock_during_hold_stops_recording(self):
        self.r.down(SHIFT, WIN)
        self.r.wait(5)
        self.r.down(L)
        self.r.up(L, WIN, SHIFT, seen=False)
        self.assertEqual(self.r.events, ["prepare", "start", "stop"])

    # ── Any key sequence ────────────────────────────────────────────
    def test_random_sequences_stay_consistent(self):
        """prepare → start|cancel, start → stop|cancel; and never stuck."""
        follows = {
            None: {"prepare"}, "prepare": {"start", "cancel"},
            "start": {"stop", "cancel"}, "stop": {"prepare"}, "cancel": {"prepare"},
        }
        rng = random.Random(1)
        keys = [SHIFT, WIN, SHIFT, WIN, CTRL, ALT, S, L, Key.left]
        for run in range(3000):
            self.r.up(*keys)
            if self.r.m.is_recording:
                self.r.tap()
            self.r.events.clear()
            self.assertEqual(self.r.m._state, hk.IDLE)
            for _ in range(rng.randint(1, 25)):
                key = rng.choice(keys)
                action = rng.random()
                if action < 0.5:
                    self.r.down(key, injected=key in (S, L) and rng.random() < 0.3)
                elif action < 0.8:
                    self.r.up(key, seen=rng.random() > 0.1)
                else:
                    self.r.wait(rng.choice((0.05, 0.3, 2.0)))
            last = None
            for event in self.r.events:
                self.assertIn(event, follows[last], (run, self.r.events))
                last = event
            # Whatever happened: at most two taps later the hotkey works normally
            self.r.up(*keys)
            self.r.wait(3)
            if self.r.m.is_recording:
                self.r.tap()
            self.assertEqual(self.r.m._state, hk.IDLE, (run, self.r.events))
            self.r.events.clear()
            self.r.tap()
            self.assertEqual(self.r.events, ["prepare", "start"], run)


if __name__ == "__main__":
    unittest.main()
