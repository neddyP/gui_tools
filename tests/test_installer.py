"""Installing and removing, with the real claude and gsettings commands but a throwaway home folder."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.harness import EXTENSION, REPO


class Installer(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="gui-tools-install-", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        (self.home / "run").mkdir(mode=0o700)
        drop = ("CLAUDE_CONFIG_DIR", "DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "WAYLAND_DISPLAY")
        self.env = {k: v for k, v in os.environ.items() if k not in drop and not k.startswith("XDG_")}
        self.env |= {"HOME": str(self.home), "XDG_RUNTIME_DIR": str(self.home / "run")}
        (self.home / ".claude").mkdir()
        self.settings = self.home / ".claude/settings.json"
        self.settings.write_text(json.dumps({"model": "opus", "permissions": {"allow": ["Bash(ls:*)"]}}))

    def run_in_home(self, command):
        result = subprocess.run(["dbus-run-session", "--", "bash", "-c", command], env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def snapshot(self):
        shown = self.run_in_home("gsettings get org.gnome.shell enabled-extensions; gsettings get org.gnome.desktop.interface toolkit-accessibility")
        config = self.home / ".claude.json"
        servers = json.loads(config.read_text()).get("mcpServers", {}) if config.exists() else {}
        return shown.splitlines(), servers, json.loads(self.settings.read_text()), (self.home / f".local/share/gnome-shell/extensions/{EXTENSION}").exists()

    def test_install_twice_then_uninstall_puts_everything_back(self):
        self.run_in_home("gsettings set org.gnome.shell enabled-extensions \"['someone@else']\"")
        before = self.snapshot()
        self.run_in_home(f"{REPO}/install.sh")
        (extensions, accessible), servers, settings, copied = self.snapshot()
        self.assertEqual(extensions, f"['someone@else', '{EXTENSION}']")
        self.assertEqual(accessible, "true")
        self.assertEqual(servers["gui_tools"]["args"], ["-I", str(REPO / "server.py")])
        self.assertEqual(settings, {"model": "opus", "permissions": {"allow": ["Bash(ls:*)", "mcp__gui_tools"]}})
        self.assertTrue(copied)
        once = self.snapshot()
        self.run_in_home(f"{REPO}/install.sh")
        self.assertEqual(self.snapshot(), once, "a second install must change nothing")
        self.run_in_home(f"{REPO}/uninstall.sh")
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
