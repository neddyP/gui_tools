"""Base for tests that drive a real Chrome on the invisible desktop."""

import time

from gui_tools import desktop
from tests import harness


class WebTest(harness.DesktopTest):
    page = "form.html"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.web = harness.Web()
        cls.addClassCleanup(cls.web.close)

    def setUp(self):
        super().setUp()
        self.claude = desktop.Desktop(self.desktop.address)
        self.addCleanup(self.claude.close)
        self.web.reports.clear()
        if self.page:
            self.browse(self.page)

    def browse(self, page):
        """Open a page in Chrome the way a person has it: already there before Claude arrives."""
        self.desktop.chrome(f"{self.web.url}/{page}")
        self.web.wait("loaded", 30)
        window = self.desktop.wait_window("Google Chrome")
        time.sleep(0.5)
        return window

    def named(self, name, **kw):
        """The one element with exactly this name."""
        found = [e for e in self.claude.elements(**kw) if e.name == name]
        self.assertEqual(len(found), 1, f"{name!r}: {[(e.ref, e.role, e.name) for e in self.claude.elements(**kw)]}")
        return found[0]
