"""Key names people and models write must become the right keys, and text must become safe typing steps."""

import unittest

from gui_tools import keys
from gui_tools.errors import ToolError

CTRL, SHIFT, ALT, SUPER = 0xFFE3, 0xFFE1, 0xFFE9, 0xFFEB


class Chords(unittest.TestCase):
    def parsed(self, text):
        return [(chord.mods, chord.key) for chord in keys.parse(text)]

    def test_common_chords(self):
        cases = {
            "ctrl+s": [((CTRL,), ord("s"))],
            "Return": [((), 0xFF0D)],
            "enter": [((), 0xFF0D)],
            "esc": [((), 0xFF1B)],
            "Escape": [((), 0xFF1B)],
            "alt+Tab": [((ALT,), 0xFF09)],
            "F5": [((), 0xFFC2)],
            "f11": [((), 0xFFC8)],
            "Page_Down": [((), 0xFF56)],
            "pgdn": [((), 0xFF56)],
            "BackSpace": [((), 0xFF08)],
            "space": [((), 0x20)],
            "a": [((), ord("a"))],
        }
        for text, want in cases.items():
            with self.subTest(text):
                self.assertEqual(self.parsed(text), want)

    def test_spaces_around_plus_do_not_split_a_chord(self):
        self.assertEqual(self.parsed("Ctrl + Shift + T"), [((CTRL, SHIFT), ord("t"))])

    def test_the_plus_key_itself(self):
        self.assertEqual(self.parsed("ctrl++"), [((CTRL,), ord("+"))])
        self.assertEqual(self.parsed("+"), [((), ord("+"))])
        self.assertEqual(self.parsed("ctrl+plus"), [((CTRL,), ord("+"))])

    def test_several_keys_in_a_row(self):
        self.assertEqual(self.parsed("Down Down Return"), [((), 0xFF54), ((), 0xFF54), ((), 0xFF0D)])

    def test_a_modifier_alone_is_a_key(self):
        self.assertEqual(self.parsed("super"), [((), SUPER)])
        self.assertEqual(self.parsed("win"), [((), SUPER)])
        self.assertEqual(self.parsed("ctrl+shift"), [((CTRL,), SHIFT)])

    def test_capital_letter_in_a_shortcut_means_the_letter_key(self):
        self.assertEqual(self.parsed("ctrl+A"), [((CTRL,), ord("a"))])

    def test_a_lone_capital_letter_stays_capital(self):
        self.assertEqual(self.parsed("A"), [((), ord("A"))])

    def test_volume_key(self):
        self.assertEqual(self.parsed("XF86AudioRaiseVolume"), [((), 0x1008FF13)])

    def test_unknown_key_suggests_the_close_one(self):
        with self.assertRaises(ToolError) as caught:
            keys.parse("ctrl+Retrun")
        self.assertIn("Retrun", str(caught.exception))
        self.assertIn("return", str(caught.exception).lower())

    def test_unknown_modifier_and_empty_text_are_refused(self):
        for text in ("banana+s", "", "   ", "s+ctrl"):
            with self.subTest(text), self.assertRaises(ToolError):
                keys.parse(text)

    def test_modifier_list_for_clicks(self):
        self.assertEqual(keys.modifiers("ctrl+shift"), (CTRL, SHIFT))
        self.assertEqual(keys.modifiers(""), ())
        with self.assertRaises(ToolError):
            keys.modifiers("s")


class TypingSteps(unittest.TestCase):
    def test_plain_text_is_key_presses(self):
        self.assertEqual(keys.steps("Hi! {a:1}"), [("keys", "Hi! {a:1}")])

    def test_newline_and_tab_are_real_keys(self):
        self.assertEqual(
            keys.steps("a\tb\nc"), [("keys", "a"), ("key", 0xFF09), ("keys", "b"), ("key", 0xFF0D), ("keys", "c")]
        )

    def test_windows_line_endings_press_enter_once(self):
        self.assertEqual(keys.steps("a\r\nb"), [("keys", "a"), ("key", 0xFF0D), ("keys", "b")])

    def test_a_line_with_any_special_character_is_inserted_whole(self):
        # Mixing key presses and inserts inside one line was measured to scramble the order.
        self.assertEqual(
            keys.steps("plain\ncafé 😀 ok\nplain"),
            [("keys", "plain"), ("key", 0xFF0D), ("insert", "café 😀 ok"), ("key", 0xFF0D), ("keys", "plain")],
        )

    def test_nothing_to_type(self):
        self.assertEqual(keys.steps(""), [])

    def test_invisible_control_characters_are_refused(self):
        with self.assertRaises(ToolError):
            keys.steps("a\x1b[31m")


if __name__ == "__main__":
    unittest.main()
