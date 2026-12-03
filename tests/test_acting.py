"""Clicking, dragging, scrolling and typing. The page or app under test is the witness, never our own code."""

import threading
import time
import unittest

from gui_tools import desktop, guard
from gui_tools.errors import ToolError
from tests import harness, remote
from tests.harness import wait_until
from tests.webtest import WebTest


class ActingWeb(WebTest):
    """Like a user who has just asked for something and is now sitting still."""

    def setUp(self):
        super().setUp()
        self.claude.guard.quiet_before = 0.2
        self.claude.read_ui()

    def ref(self, name, **kw):
        return self.named(name, **kw).ref

    def happened(self, kind, timeout=5):
        return self.web.wait(kind, timeout)


class Clicking(ActingWeb):
    page = "tricky.html"

    def test_by_name(self):
        for name, kind in (
            ("Clickable plain div", "card"),
            ("Span button", "span"),
            ("Icon only", "icon"),
            ("Title only", "titled"),
            ("Shadow button", "shadow"),
            ("Plain button", "click"),
        ):
            with self.subTest(name):
                report = self.claude.click(ref=self.ref(name))
                self.happened(kind)
                self.assertIn(name, report)
        self.assertIs(self.web.last("click")["trusted"], True, "the page must see a real user click")

    def test_by_position_and_it_says_what_was_there(self):
        report = self.claude.click(at=self.named("Plain button").point)
        self.happened("click")
        self.assertIn('button "Plain button"', report)

    def test_modifiers_double_right_and_middle(self):
        self.claude.click(ref=self.ref("Plain button"), modifiers="ctrl+shift")
        event = self.happened("click")
        self.assertTrue(event["ctrl"] and event["shift"])
        pad = next(e for e in self.claude.elements() if e.name == "Click pad")
        self.claude.click(ref=pad.ref, count=2)
        self.happened("double")
        self.claude.click(ref=pad.ref, button="right")
        self.happened("context")
        self.claude.click(ref=pad.ref, button="middle")
        self.assertEqual(self.happened("aux")["button"], 1)
        self.web.reports.clear()
        self.claude.click(ref=pad.ref, count=3)
        wait_until(lambda: [r for r in self.web.reports if r["kind"] == "single" and r["detail"] == 3], 3, "a triple click")

    def test_a_covered_button_is_not_clicked_and_the_cover_is_named(self):
        under = self.ref("Under banner")
        with self.assertRaises(ToolError) as caught:
            self.claude.click(ref=under)
        self.assertIn("Cookies", str(caught.exception))
        self.assertIsNone(self.web.last("under"))
        self.claude.click(ref=self.ref("Accept all"))
        self.happened("accepted")
        self.claude.click(ref=under)
        self.happened("under")

    def test_an_offscreen_button_is_scrolled_to_first(self):
        low = self.claude.elements(query="Low button")[0]
        self.assertIn("offscreen", low.flags)
        self.claude.click(ref=low.ref)
        self.happened("low")

    def test_a_disabled_button_is_refused(self):
        self.browse("form.html")
        with self.assertRaises(ToolError) as caught:
            self.claude.click(ref=self.ref("Delete account", window="Form page"))
        self.assertIn("disabled", str(caught.exception))

    def test_hovering_opens_a_hover_menu(self):
        self.claude.hover(at=next(e for e in self.claude.elements(query="Hover menu") or [self.text_at("Hover menu")]).point)
        wait_until(lambda: "Hidden item" in [e.name for e in self.claude.elements()], 3, "the hidden item")
        self.claude.click(ref=self.ref("Hidden item"))
        self.happened("submenu")

    def text_at(self, words):
        return next(e for e in self.claude._search(self.claude._view(None)[0], words))

    def test_dragging_and_dropping(self):
        start, end = self.text_at("Drag me"), self.text_at("Drop here")
        self.claude.drag(start.point, end.point)
        self.assertEqual(self.happened("drop")["data"], "cargo")

    def test_scrolling_the_page_and_a_box_inside_it(self):
        page = self.claude.window().frame
        middle = (page[0] + page[2] // 2, page[1] + page[3] // 2 + 100)
        self.claude.scroll("down", 5, at=middle)
        self.assertGreater(self.happened("pagescroll")["top"], 100)
        time.sleep(0.3)
        self.claude.scroll("up", 20, at=middle)
        wait_until(lambda: self.web.last("pagescroll")["top"] == 0, 3, "the top of the page")
        self.assertIsNone(self.web.last("boxscroll"))
        box = self.text_at("Scroll box").point
        self.claude.scroll("right", 3, at=box)
        self.assertGreater(self.happened("boxscroll")["left"], 50)
        report = self.claude.scroll("up", 3, at=middle)
        self.assertIn("Nothing on screen changed", report, "already at the top: it must say that nothing moved")

    def test_a_popup_is_reported_and_text_is_not_typed_into_its_button(self):
        report = self.claude.click(ref=self.ref("Pop up"))
        self.assertIn('button "OK"', report)
        with self.assertRaises(ToolError) as caught:
            self.claude.type_text("this must not go into the popup")
        self.assertIn("not a text field", str(caught.exception))
        self.claude.press_key("Return")

    def test_a_popup_that_steals_the_focus_later_does_not_swallow_the_typing(self):
        self.claude.click(ref=self.ref("Pop up later"))
        self.claude.click(ref=self.ref("Rich editor"))
        self.web.wait("intruded", 8)
        time.sleep(0.5)
        for action in (lambda: self.claude.type_text("secret for the editor"), lambda: self.claude.press_key("Return")):
            with self.assertRaises(ToolError) as caught:
                action()
            self.assertIn("Look at the screen first", str(caught.exception))
        self.assertIn("Intruder", self.claude.read_ui())
        self.claude.type_text("now on purpose")


class Typing(ActingWeb):
    page = "tricky.html"

    def test_all_kinds_of_characters_exactly(self):
        editor = self.ref("Rich editor")
        for text in (
            "Plain ASCII: ~!@#$%^&*()_+`-={}|[]\\:\";'<>?,./ ok",
            "café naïve — “quotes” ñ ü ß € £ ™ … → ✓ Привет 你好 😀🎉",
            "mixed é then plain, then 😀 and plain again",
        ):
            with self.subTest(text):
                report = self.claude.type_text(text, ref=editor, clear=True)
                wait_until(lambda: self.web.last("rich") and self.web.last("rich")["value"].rstrip("\n") == text, 5, f"{text!r}, got {self.web.last('rich')}")
                self.assertIn("Rich editor", report)
                self.assertNotIn("WARNING", report)

    def test_several_lines(self):
        self.claude.type_text("one\ntwo é\nthree", ref=self.ref("Rich editor"), clear=True)
        wait_until(lambda: self.web.last("rich")["value"].split() == ["one", "two", "é", "three"], 5, "three lines")

    def test_a_field_that_gets_focus_late_still_gets_every_letter(self):
        report = self.claude.type_text("Every letter counts", ref=self.ref("Slow field"))
        wait_until(lambda: self.web.last("slow") and self.web.last("slow")["value"] == "Every letter counts", 5, f"the text, got {self.web.last('slow')}")
        self.assertIn("Every letter counts", report)

    def test_typing_without_a_ref_goes_to_the_focused_field_and_says_so(self):
        self.claude.click(ref=self.ref("Rich editor"))
        report = self.claude.type_text("hello")
        wait_until(lambda: self.web.last("rich")["value"].strip() == "hello", 3, "the text")
        self.assertIn('"Rich editor"', report)

    def test_caps_lock_does_not_garble_it(self):
        human = remote.Hand(self.desktop)
        human.key(0xFFE5)
        human.close()
        time.sleep(0.5)
        self.claude.read_ui()
        try:
            report = self.claude.type_text("Not SHOUTING", ref=self.ref("Rich editor"), clear=True)
            self.assertIn('It now contains "Not SHOUTING"', report)
            wait_until(lambda: self.web.last("rich")["value"].strip() == "Not SHOUTING", 3, f"the text, got {self.web.last('rich')}")
        finally:
            with self.claude.acting(needs_look=False) as hands:
                if hands.caps_lock:
                    hands.key(0xFFE5, True)
                    hands.key(0xFFE5, False)

    def test_keys_and_shortcuts(self):
        self.claude.click(ref=self.ref("Rich editor"))
        self.claude.press_key("ctrl+b")
        wait_until(lambda: [r for r in self.web.reports if r["kind"] == "keydown" and r["key"] == "b" and r["ctrl"]], 3, "ctrl+b")
        self.claude.press_key("a", repeat=3)
        wait_until(lambda: self.web.last("rich")["value"].strip() == "aaa", 3, "three letters")
        self.claude.press_key("BackSpace BackSpace")
        wait_until(lambda: self.web.last("rich")["value"].strip() == "a", 3, "two deletions")
        with self.assertRaises(ToolError):
            self.claude.press_key("ctrl+Escape")

    def test_text_into_something_that_is_not_a_field_is_refused(self):
        with self.assertRaises(ToolError):
            self.claude.type_text("x", ref=self.ref("Plain button"))


class Loading(ActingWeb):
    page = "form.html"

    def test_enter_in_the_address_bar_waits_for_the_new_page(self):
        bar = self.ref("Address and search bar")
        report = self.claude.type_text(f"{self.web.url}/dashboard.html", ref=bar, clear=True, submit=True)
        self.assertIn("Orders dashboard", report)
        self.assertIn("Refund 0", [e.name for e in self.claude.elements()])


class NormalApp(harness.DesktopTest):
    def setUp(self):
        super().setUp()
        self.claude = desktop.Desktop(self.desktop.address)
        self.claude.guard.quiet_before = 0.2
        self.addCleanup(self.claude.close)
        _, self.events = self.desktop.app("widgets")
        wait_until(lambda: self.desktop.wait_window("Widgets")["focused"], 5, "focus")
        self.claude.read_ui()

    def ref(self, name):
        return next(e.ref for e in self.claude.elements() if e.name == name)

    def last(self, kind, value):
        wait_until(lambda: self.events(kind) and self.events(kind)[-1].get("value") == value, 3, f"{kind} = {value!r}, got {self.events(kind)[-2:]}")

    def test_buttons_boxes_and_menus(self):
        self.claude.click(ref=self.ref("Press me"))
        wait_until(lambda: self.events("pressed"), 3, "the button")
        self.claude.click(ref=self.ref("Agree"))
        self.last("agree", True)
        self.claude.click(ref=self.ref("Options"))
        self.claude.click(ref=self.ref("First choice"))
        self.last("menu", "first")

    def test_typing_into_fields(self):
        self.claude.type_text("Ned Tester é", ref=self.ref("Name"))
        self.last("name", "Ned Tester é")
        self.claude.type_text("New", ref=self.ref("Name"), clear=True)
        self.last("name", "New")
        self.claude.type_text("line one\nline two", ref=self.ref("Notes"))
        self.last("notes", "line one\nline two")
        report = self.claude.type_text("hunter2", ref=self.ref("Secret"))
        self.last("secret", "hunter2")
        self.assertNotIn("hunter2", report)


class Exactness(harness.DesktopTest):
    def setUp(self):
        super().setUp()
        self.claude = desktop.Desktop(self.desktop.address)
        self.claude.guard.quiet_before = 0.2
        self.addCleanup(self.claude.close)
        _, self.events = self.desktop.app("recorder", "fullscreen=1")
        wait_until(lambda: self.desktop.wait_window("Recorder")["focused"], 5, "focus")
        self.claude.look(0)

    def test_twenty_clicks_land_on_the_pixel(self):
        spots = [(37 + i * 91, 53 + (i * 397) % 1000) for i in range(20)]
        for spot in spots:
            self.claude.click(at=spot)
        wait_until(lambda: len(self.events("press")) == 20, 3, "20 clicks")
        self.assertEqual([(round(e["x"]), round(e["y"])) for e in self.events("press")], spots)

    def test_the_user_grabbing_the_mouse_in_a_drag_releases_the_button(self):
        result = {}

        def drag():
            try:
                self.claude.drag((300, 300), (1600, 900), seconds=3)
            except Exception as error:
                result["error"] = error

        thread = threading.Thread(target=drag)
        thread.start()
        wait_until(lambda: self.events("press"), 5, "the drag to start")
        time.sleep(0.5)
        human = remote.Hand(self.desktop)
        self.addCleanup(human.close)
        human.move(700, 200)
        thread.join(3)
        self.assertIsInstance(result.get("error"), guard.Paused)
        wait_until(lambda: self.events("release"), 2, "the button to be let go")

    def test_holding_a_key(self):
        self.claude.press_key("w", hold=0.6)
        times = [e["time"] for e in self.events() if e["kind"] in ("key", "keyup") and e["name"] == "w"]
        self.assertGreater(times[-1] - times[0], 500)


if __name__ == "__main__":
    unittest.main()
