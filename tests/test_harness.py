"""If the test desktop leaked into the real one, every other test would be dangerous."""

import os
import unittest
from pathlib import Path

from tests import harness


class InvisibleDesktop(unittest.TestCase):
    def test_it_starts_isolated_and_stops_without_leftovers(self):
        real = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "dconf/user"
        before = real.stat().st_mtime_ns if real.exists() else None
        desktop = harness.Desktop(extension=False)
        try:
            desktop.start()
            self.assertNotEqual(desktop.address, os.environ.get("DBUS_SESSION_BUS_ADDRESS"))
            self.assertFalse(desktop.owned("org.gnome.SessionManager"), "it must not see the real session")
            process = desktop.run(["python3", "-c", "import os; print(os.environ['HOME'])"], "home.txt")
            process.wait(10)
            self.assertIn(str(desktop.root), (desktop.root / "home.txt").read_text())
        finally:
            desktop.stop()
        self.assertEqual(desktop.pids(), [])
        self.assertEqual(desktop.mounts(), [])
        self.assertFalse(desktop.root.exists())
        self.assertEqual(real.stat().st_mtime_ns if real.exists() else None, before, "the real settings changed")


if __name__ == "__main__":
    unittest.main()
