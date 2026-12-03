"""Whole forms, uploads and saves: the first real job this was built for."""

import unittest

from gui_tools import desktop
from gui_tools.errors import ToolError
from tests import harness
from tests.harness import wait_until
from tests.test_acting import ActingWeb


class RealForm(ActingWeb):
    page = "form.html"

    def setUp(self):
        super().setUp()
        self.file = self.desktop.root / "home/my résumé 2026.txt"
        self.file.write_text("hello")

    def test_everything_in_one_call_reaches_the_page_exactly(self):
        fields = [
            {"ref": self.ref("Full name"), "value": "Zoë “Z” Tester"},
            {"ref": self.ref("Email"), "value": "zoe@example.com"},
            {"ref": self.ref("Country"), "value": "United States"},
            {"ref": self.ref("Send me news"), "value": True},
            {"ref": self.ref("Pro plan"), "value": True},
            {"ref": self.ref("Birthday"), "value": "1990-12-25"},
            {"ref": self.ref("Alarm"), "value": "18:30"},
            {"ref": self.ref("Volume"), "value": 7},
            {"ref": self.ref("Seats"), "value": 12},
            {"ref": self.ref("Notes"), "value": "line 1\nline 2 – done"},
            {"ref": self.ref("Attach: No file chosen"), "file": str(self.file)},
        ]
        report = self.claude.fill_form(fields)
        self.assertNotIn("WARNING", report)
        self.claude.click(ref=self.ref("Save account"))
        got = self.happened("submit")["data"]
        self.assertEqual(
            {**got, "notes": got["notes"].replace("\r\n", "\n")},
            {
                "full": "Zoë “Z” Tester", "email": "zoe@example.com", "pw": "", "country": "United States", "news": "on", "plan": "pro",
                "bday": "1990-12-25", "alarm": "18:30", "vol": "7", "seats": "12", "notes": "line 1\nline 2 – done", "file": self.file.name,
            },
        )  # fmt: skip
        self.assertIn("Saved Zoë", self.claude.read_ui())

    def test_replacing_old_values_and_switching_off(self):
        name, news = self.ref("Full name"), self.ref("Send me news")
        self.claude.fill_form([{"ref": name, "value": "First"}, {"ref": news, "value": True}])
        self.claude.fill_form([{"ref": name, "value": "Second"}, {"ref": news, "value": False}])
        self.assertEqual(self.named("Full name").value, "Second")
        self.assertEqual(self.named("Send me news").value, "off")
        self.claude.fill_form([{"ref": news, "value": False}])
        self.assertEqual(self.named("Send me news").value, "off", "already off must stay off")

    def test_a_wrong_option_lists_the_right_ones_and_says_what_was_done(self):
        with self.assertRaises(ToolError) as caught:
            self.claude.fill_form([{"ref": self.ref("Full name"), "value": "Done"}, {"ref": self.ref("Country"), "value": "Atlantis"}])
        message = str(caught.exception)
        for word in ("Canada", "France", "United States", "Full name"):
            self.assertIn(word, message)

    def test_mistakes_are_caught_before_anything_is_touched(self):
        name = self.ref("Full name")
        for wrong in (
            {"ref": name},
            {"ref": name, "value": "x", "file": "/tmp"},
            {"ref": self.ref("Attach: No file chosen"), "file": "/no/such/file.txt"},
            {"ref": "e9999", "value": "x"},
        ):
            with self.subTest(wrong), self.assertRaises(ToolError):
                self.claude.fill_form([{"ref": name, "value": "must not be typed"}, wrong])
            self.assertEqual(self.named("Full name").value, "")

    def test_choosing_a_file_in_an_open_dialog(self):
        self.claude.click(ref=self.ref("Attach: No file chosen"))
        self.claude.choose_file(str(self.file))
        wait_until(lambda: [e for e in self.claude.elements() if e.name == f"Attach: {self.file.name}"], 3, "the file name on the button")

    def test_choosing_without_a_dialog_explains_itself(self):
        with self.assertRaises(ToolError) as caught:
            self.claude.choose_file(str(self.file))
        self.assertIn("dialog", str(caught.exception))

    def test_saving_a_page_to_a_new_place(self):
        (self.desktop.root / "home/sub").mkdir(exist_ok=True)
        target = self.desktop.root / "home/sub/new page é.html"
        self.claude.press_key("ctrl+s")
        report = self.claude.choose_file(str(target))
        self.assertIn(f"Saved as {target}", report)
        self.assertTrue(target.exists())
        target.write_text("precious")
        self.claude.press_key("ctrl+s")
        with self.assertRaises(ToolError) as caught:  # never overwrite without being told to
            self.claude.choose_file(str(target))
        self.assertIn("already exists", str(caught.exception))
        self.assertEqual(target.read_text(), "precious")
        self.claude.choose_file(str(target), replace=True)
        self.assertIn("Account details", target.read_text())


class CustomWidgets(ActingWeb):
    page = "custom.html"

    def test_a_home_made_dropdown(self):
        self.claude.fill_form([{"ref": self.ref("Fruit"), "value": "Banana"}])
        self.assertEqual(self.happened("fruit")["value"], "Banana")

    def test_a_styled_checkbox_whose_real_box_is_invisible(self):
        self.claude.fill_form([{"ref": self.ref("Styled box"), "value": True}])
        self.assertIs(self.happened("styled")["on"], True)

    def test_a_field_that_reformats_what_is_typed(self):
        report = self.claude.fill_form([{"ref": self.ref("Phone"), "value": "5551234567"}])
        self.assertEqual(self.web.last("phone")["value"], "(555) 123-4567")
        self.assertIn("(555) 123-4567", report)
        self.assertNotIn("WARNING", report)

    def test_date_and_time_together(self):
        self.claude.fill_form([{"ref": self.ref("Meeting"), "value": "2027-03-09 08:05"}])
        wait_until(lambda: (self.web.last("meeting") or {}).get("value") == "2027-03-09T08:05", 3, f"the date, got {self.web.last('meeting')}")


class NormalApp(harness.DesktopTest):
    def test_a_gtk_form(self):
        claude = desktop.Desktop(self.desktop.address)
        claude.guard.quiet_before = 0.2
        self.addCleanup(claude.close)
        _, events = self.desktop.app("widgets")
        wait_until(lambda: self.desktop.wait_window("Widgets")["focused"], 5, "focus")
        claude.read_ui()
        refs = {e.name: e.ref for e in claude.elements()}
        claude.fill_form(
            [
                {"ref": refs["Name"], "value": "Zoë"},
                {"ref": refs["Agree"], "value": True},
                {"ref": refs["Colour"], "value": "Blue"},
                {"ref": refs["Level"], "value": 42},
                {"ref": refs["Notes"], "value": "a\nb"},
            ]
        )
        for kind, want in (("name", "Zoë"), ("agree", True), ("colour", 2), ("level", 42), ("notes", "a\nb")):
            with self.subTest(kind):
                wait_until(lambda: events(kind) and events(kind)[-1]["value"] == want, 3, f"{want!r}, got {events(kind)[-2:]}")


if __name__ == "__main__":
    unittest.main()
