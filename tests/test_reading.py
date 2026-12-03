"""Finding things by name: in web pages, in normal apps, on big pages and after things change."""

import time
import unittest

from gui_tools import desktop
from gui_tools.errors import ToolError
from tests import harness
from tests.harness import wait_until
from tests.webtest import WebTest


class FormPage(WebTest):
    page = "form.html"

    def test_every_field_has_a_name_a_role_and_its_current_value(self):
        want = {
            "Full name": ("entry", ""),
            "Email": ("entry", ""),
            "Password": ("password", ""),
            "Country": ("combo box", "Canada"),
            "Send me news": ("check box", "off"),
            "Free plan": ("radio button", "on"),
            "Pro plan": ("radio button", "off"),
            "Volume": ("slider", "3"),
            "Seats": ("spin button", "1"),
            "Notes": ("entry", ""),
            "Save account": ("button", None),
            "Home": ("link", None),
            "Inside frame": ("button", None),
            "Framed field": ("entry", ""),
        }
        found = {e.name: e for e in self.claude.elements()}
        for name, (role, value) in want.items():
            with self.subTest(name):
                self.assertIn(name, found)
                self.assertEqual((found[name].role, found[name].value), (role, value))
        self.assertIn("required", found["Full name"].flags)
        self.assertIn("disabled", found["Delete account"].flags)
        self.assertNotIn("disabled", found["Save account"].flags)

    def test_positions_are_inside_the_elements(self):
        window = self.desktop.wait_window("Google Chrome")
        x0, y0, w, h = window["frame"]
        for element in self.claude.elements():
            x, y = element.point
            with self.subTest(element.name):
                self.assertTrue(x0 <= x <= x0 + w and y0 <= y <= y0 + h, (x, y))
        # The Save button sits below the Attach field, which sits below Full name.
        order = [self.named(n).point[1] for n in ("Full name", "Attach: No file chosen", "Save account")]
        self.assertEqual(order, sorted(order))

    def test_the_text_version_is_short_and_says_what_matters(self):
        text = self.claude.read_ui()
        self.assertRegex(text, r'page "Form page" http://127.0.0.1:\d+/form.html')
        self.assertIn('heading "Account details"', text)
        self.assertRegex(text, r'\[e\d+\] entry "Full name" = "" required \(\d+,\d+\)')
        self.assertRegex(text, r'\[e\d+\] check box "Send me news" off')
        self.assertRegex(text, r'status "nothing yet"')
        self.assertLess(len(text), 6000)

    def test_something_below_the_fold_is_found_by_query_and_marked(self):
        self.assertNotIn("Way down here", [e.name for e in self.claude.elements()])
        text = self.claude.read_ui(query="way down")
        self.assertRegex(text, r'\[e\d+\] button "Way down here" offscreen')

    def test_query_without_a_match_says_what_to_try(self):
        self.assertIn("No element", self.claude.read_ui(query="flux capacitor"))

    def test_the_same_element_keeps_its_ref(self):
        self.assertEqual(self.named("Email").ref, self.named("Email").ref)
        self.assertEqual(self.named("Email").ref, self.claude.elements(query="Email")[0].ref)

    def test_everything_mode_includes_plain_text(self):
        self.assertNotIn('text "Full name"', self.claude.read_ui())
        self.assertIn("nothing yet", self.claude.read_ui(everything=True))

    def test_unknown_ref_is_refused(self):
        with self.assertRaises(ToolError) as caught:
            self.claude.element("e99999")
        self.assertIn("read_ui", str(caught.exception))


class TrickyPage(WebTest):
    page = "tricky.html"

    def test_things_that_are_only_clickable_by_script_are_listed(self):
        found = {e.name: e.role for e in self.claude.elements()}
        self.assertEqual(found.get("Clickable plain div"), "clickable")
        self.assertEqual(found.get("Span button"), "button")
        self.assertEqual(found.get("Icon only"), "button")
        self.assertEqual(found.get("Title only"), "button")
        self.assertEqual(found.get("Shadow button"), "button")
        self.assertIn("Rich editor", found)

    def test_a_removed_element_is_refused_instead_of_clicking_where_it_was(self):
        first = self.named("First version")
        self.claude.press(first)  # the accessibility press: no mouse needed for this test
        self.web.wait("swapped")
        with self.assertRaises(ToolError) as caught:
            wait_until(lambda: self.claude.element(first.ref) and None, 3, "the old element to be gone")
        self.assertIn("gone", str(caught.exception))
        self.assertEqual(self.named("Second version").role, "button")

    def test_dialogs_are_visible_in_the_structure(self):
        self.assertIn('dialog "Cookies"', self.claude.read_ui())


class Dashboard(WebTest):
    page = "dashboard.html"

    def test_rows_come_on_one_line_and_fast(self):
        self.claude.elements()  # wakes Chrome up
        started = time.monotonic()
        text = self.claude.read_ui(everything=True)
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertRegex(text, r'row: \[e\d+\] check box "Pick 0" off \(\d+,\d+\) \| \[e\d+\] link "Order #10000" \(\d+,\d+\) \| Customer 0 \| \$0.99 \| \[e\d+\] button "Refund 0"')
        self.assertNotIn("Customer 1400", text)

    def test_finding_one_row_in_1500(self):
        self.claude.elements()
        started = time.monotonic()
        found = self.claude.elements(query="Refund 1400")
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual([e.name for e in found], ["Refund 1400"])
        self.assertIn("offscreen", found[0].flags)


class TwoWindows(WebTest):
    page = None

    def test_with_identical_titles_the_front_one_is_read(self):
        self.browse("form.html")
        first = self.desktop.windows()[0]["id"]
        self.assertEqual(self.named("Full name").value, "")
        self.desktop.chrome(f"{self.web.url}/twin.html", "--new-window")  # same title, but its field is filled in
        wait_until(lambda: len(self.desktop.windows()) == 2, 15, "the second window")
        time.sleep(1.5)
        second = next(w["id"] for w in self.desktop.windows() if w["id"] != first)
        self.assertEqual(len({w["title"] for w in self.desktop.windows()}), 1)
        for window, value in ((second, "I am the twin"), (first, ""), (second, "I am the twin")):
            self.desktop.extension_call("WindowOp", "(tss)", window, "focus", "{}")
            wait_until(lambda: self.desktop.windows()[0]["id"] == window, 5, "that window in front")
            time.sleep(0.4)
            self.assertEqual(self.named("Full name").value, value, "it read the window behind")


class NormalApp(harness.DesktopTest):
    def setUp(self):
        super().setUp()
        self.claude = desktop.Desktop(self.desktop.address)
        self.addCleanup(self.claude.close)
        _, self.events = self.desktop.app("widgets")
        wait_until(lambda: self.desktop.wait_window("Widgets")["focused"], 5, "focus")

    def test_gtk_widgets_are_readable(self):
        found = {e.name: (e.role, e.value) for e in self.claude.elements()}
        for name, want in {
            "Name": ("entry", ""),
            "Secret": ("password", ""),
            "Press me": ("button", None),
            "Agree": ("check box", "off"),
            "Colour": ("combo box", "Red"),
            "Level": ("slider", "0"),
            "Notes": ("entry", ""),
        }.items():
            with self.subTest(name):
                self.assertEqual(found.get(name), want, sorted(found))
        self.assertIn("disabled", next(e for e in self.claude.elements() if e.name == "Not now").flags)

    def test_menu_items_have_names(self):
        self.claude.press(next(e for e in self.claude.elements() if e.name == "Options"))
        wait_until(lambda: "First choice" in [e.name for e in self.claude.elements()], 3, "the menu")
        self.claude.press(next(e for e in self.claude.elements() if e.name == "Second choice"))
        wait_until(lambda: self.events("menu"), 3, "the choice")
        self.assertEqual(self.events("menu")[-1]["value"], "second")

    def test_gnomes_own_top_bar_can_be_read(self):
        names = [e.name for e in self.claude.elements(window="shell")]
        self.assertTrue([n for n in names if "Activities" in n or "Workspace" in n or "System" in n], names)

    def test_an_app_without_accessibility_gets_a_useful_message(self):
        self.desktop.app("recorder", "title=Bare")
        wait_until(lambda: self.desktop.wait_window("Bare")["focused"], 5, "focus")
        self.assertIn("screenshot", self.claude.read_ui())

    def test_choosing_a_window_by_part_of_its_name(self):
        self.desktop.app("recorder", "title=Other thing")
        wait_until(lambda: self.desktop.wait_window("Other thing")["focused"], 5, "focus")
        self.assertIn("Press me", [e.name for e in self.claude.elements(window="widg")])
        with self.assertRaises(ToolError) as caught:
            self.claude.elements(window="nonsense")
        self.assertIn("Widgets", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
