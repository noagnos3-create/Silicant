"""Settings menu: button row, scrolling for the language."""

import unittest
from types import SimpleNamespace
from unittest import mock

import overlay_ui
from overlay_ui import LANGUAGES, MENU_PILL_SIZE, WIN_NOTIF_GAP

CODES = [code for code, _ in LANGUAGES]


class MenuTest(unittest.TestCase):
    """Uses the real overlay window (it appears for a moment)."""

    def setUp(self):
        self.languages = []
        self.ui = overlay_ui.OverlayUI(
            on_language_change=self.languages.append, initial_language="de")
        self.addCleanup(self.ui.destroy)

    def run_ui(self, seconds):
        end = overlay_ui.time.time() + seconds
        while overlay_ui.time.time() < end:
            self.ui.update()

    def position(self, pill):
        self.ui.root.update_idletasks()
        return pill.win.winfo_x(), pill.win.winfo_y()

    def click(self, pill, x=18):
        pill._on_release(SimpleNamespace(x=x, y=18))

    def scroll(self, *deltas):
        for delta in deltas:
            self.ui._on_scroll(SimpleNamespace(delta=delta))

    # ── Button row ──────────────────────────────────────────────────

    def test_all_buttons_are_in_one_row_above_the_bar(self):
        ui, step = self.ui, MENU_PILL_SIZE + WIN_NOTIF_GAP
        ui._on_right_click(None)
        self.run_ui(0.2)
        for _ in range(2):
            x, y = ui._anchor_x - MENU_PILL_SIZE, ui._anchor_y - step
            self.assertEqual(self.position(ui._power_pill), (x, y))
            self.assertEqual(self.position(ui._lang_pill), (x - step, y))
            ui._anchor_x -= 200                 # dragged: the row follows
            ui._anchor_y -= 100
            self.run_ui(0.1)

    # ── Language ────────────────────────────────────────────────────

    def test_wheel_works_everywhere_on_the_overlay(self):
        ui = self.ui
        for canvas in (ui.canvas, ui._notif_canvas, *(pill.canvas for pill in ui._menu_pills)):
            self.assertTrue(canvas.bind("<MouseWheel>"))

    def test_scrolling_with_closed_menu_shows_the_language_for_a_moment(self):
        ui = self.ui
        with mock.patch("overlay_ui.MENU_SCROLL_STAY", 0.3):
            self.scroll(-120)
            self.assertEqual(self.languages, ["en"])
            self.assertTrue(ui.is_minimized)            # the bar itself does not change
            self.run_ui(0.15)
            self.assertTrue(ui._menu_visible)
            self.run_ui(0.4)
            self.assertFalse(ui._menu_visible)

    def test_menu_stays_while_the_mouse_is_on_a_button(self):
        with mock.patch("overlay_ui.MENU_SCROLL_STAY", 0.1):
            self.scroll(-120)
            self.ui._lang_pill.hovered = True
            self.run_ui(0.3)
            self.assertTrue(self.ui._menu_visible)

    def test_menu_opened_by_right_click_stays_open_after_scrolling(self):
        with mock.patch("overlay_ui.MENU_SCROLL_STAY", 0.1):
            self.ui._on_right_click(None)
            self.scroll(-120)
            self.run_ui(0.3)
            self.assertTrue(self.ui._menu_visible)

    def test_directions_and_wrap_around(self):
        self.scroll(120)
        self.scroll(-240)
        self.assertEqual(self.languages, [CODES[-1], CODES[1]])
        self.click(self.ui._lang_pill, x=5)
        self.click(self.ui._lang_pill, x=30)
        self.assertEqual(self.languages[2:], [CODES[0], CODES[1]])

    def test_touchpad_needs_a_whole_notch(self):
        self.scroll(*[-30] * 3)
        self.assertEqual(self.languages, [])
        self.scroll(-30)
        self.assertEqual(self.languages, ["en"])
        self.scroll(-90, 30, 30, 30)                    # new direction starts at zero
        self.assertEqual(self.languages, ["en"])
        self.scroll(30)
        self.assertEqual(self.languages, ["en", "de"])

    def test_display_turns_smoothly_to_the_language(self):
        ui = self.ui
        self.scroll(-120)
        positions = []
        for _ in range(12):
            self.run_ui(0.03)
            positions.append(ui._lang_pos)
        self.assertEqual(positions, sorted(positions))
        self.assertGreater(len({p for p in positions if 0 < p < 1}), 3)
        self.run_ui(0.3)
        self.assertEqual(ui._lang_pos, 1.0)
        texts = [ui._lang_pill.canvas.itemcget(i, "text")
                 for i in ui._lang_pill.canvas.find_all()
                 if ui._lang_pill.canvas.type(i) == "text"]
        self.assertEqual(texts, ["En"])

if __name__ == "__main__":
    unittest.main()
