"""The finished server, started as a separate program and spoken to the way Claude Code speaks to it."""

import base64
import io
import json
import os
import re
import stat
import subprocess
import time
import unittest

from PIL import Image

from tests import harness, remote
from tests.harness import wait_until
from tests.test_mcp import meta


class Server:
    def __init__(self, desktop, **env):
        self.process = subprocess.Popen(
            ["/usr/bin/python3", "-I", str(harness.REPO / "server.py")],
            env={**desktop.env, "GUI_TOOLS_QUIET": "0.2", **env},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=open(desktop.root / "server.log", "ab"),
        )  # fmt: skip
        self.next_id = 0

    def ask(self, method, **params):
        self.next_id += 1
        message = {"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": {**params, "_meta": meta()}}
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        self.process.stdin.flush()
        return json.loads(self.process.stdout.readline())

    def call(self, tool, **arguments):
        """(text, pictures, failed)"""
        result = self.ask("tools/call", name=tool, arguments=arguments)["result"]
        text = "\n".join(c["text"] for c in result["content"] if c["type"] == "text")
        pictures = [Image.open(io.BytesIO(base64.b64decode(c["data"]))) for c in result["content"] if c["type"] == "image"]
        return text, pictures, result["isError"]

    def ok(self, tool, **arguments):
        text, pictures, failed = self.call(tool, **arguments)
        assert not failed, f"{tool}: {text}"
        return text

    def close(self):
        if self.process.poll() is None:
            self.process.stdin.close()
            self.process.wait(5)
        self.process.stdout.close()


class ServerTest(harness.DesktopTest):
    page = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.web = harness.Web()
        cls.addClassCleanup(cls.web.close)

    def setUp(self):
        super().setUp()
        self.web.reports.clear()
        self.server = Server(self.desktop)
        self.addCleanup(self.server.close)
        self.ok, self.call = self.server.ok, self.server.call
        if self.page:
            self.desktop.chrome(f"{self.web.url}/{self.page}")
            self.web.wait("loaded", 30)
            self.desktop.wait_window("Google Chrome")
            time.sleep(0.7)

    def ref(self, name, text=None):
        found = re.search(rf'\[(e\d+)\] [a-z ]+ "{re.escape(name)}"', text or self.ok("read_ui", query=name))
        self.assertTrue(found, f"no ref for {name!r}")
        return found[1]


class Basics(ServerTest):
    def test_it_lists_its_tools_with_descriptions_that_fit(self):
        self.assertLess(len(self.server.ask("server/discover")["result"]["instructions"]), 4096)
        tools = {t["name"]: t for t in self.server.ask("tools/list")["result"]["tools"]}
        self.assertEqual(
            set(tools),
            {"screenshot", "zoom", "read_ui", "wait_for", "list_windows", "status", "click", "hover", "drag", "scroll", "type_text",
             "press_key", "fill_form", "choose_file", "open", "window", "clipboard", "do_steps"},
        )  # fmt: skip
        for name, tool in tools.items():
            with self.subTest(name):
                self.assertLess(len(tool["description"]), 1500)
                for key, schema in tool["inputSchema"]["properties"].items():
                    self.assertTrue(schema.get("description"), f"{name}.{key} has no description")
        self.assertTrue(tools["screenshot"]["annotations"]["readOnlyHint"])
        self.assertFalse(tools["click"]["annotations"]["readOnlyHint"])

    def test_status_says_everything_is_fine(self):
        text = self.ok("status")
        for word in ("extension", "1920x1080", "Ctrl+Esc", "actions.log"):
            self.assertIn(word, text)
        self.assertNotIn("PROBLEM", text)

    def test_screenshot_and_zoom(self):
        self.desktop.app("recorder", "fullscreen=1")
        text, pictures, _ = self.call("screenshot")
        self.assertEqual(pictures[0].size, (1920, 1080))
        self.assertIn("In front", text)
        text, pictures, _ = self.call("zoom", region=[900, 500, 1000, 560])
        self.assertGreater(pictures[0].width, 300)
        _, _, failed = self.call("zoom", region=[5000, 5000, 6000, 6000])
        self.assertTrue(failed)

    def test_it_exits_when_claude_code_goes_away_and_lets_go(self):
        self.desktop.app("recorder", "fullscreen=1")
        wait_until(lambda: self.desktop.wait_window("Recorder")["focused"], 5, "focus")
        self.ok("screenshot")
        self.ok("press_key", keys="a")
        self.assertTrue(json.loads(self.desktop.extension_call("State"))["active"])
        self.server.process.stdin.close()
        self.assertEqual(self.server.process.wait(3), 0)
        wait_until(lambda: not json.loads(self.desktop.extension_call("State"))["active"], 2, "control to be released")

    def test_a_terminate_signal_also_lets_go(self):
        self.desktop.app("recorder", "fullscreen=1")
        wait_until(lambda: self.desktop.wait_window("Recorder")["focused"], 5, "focus")
        self.ok("screenshot")
        self.ok("press_key", keys="a")
        started = time.monotonic()
        self.server.process.terminate()
        self.server.process.wait(3)
        self.assertLess(time.monotonic() - started, 0.45, "Claude Code kills it after 0.5 seconds")
        wait_until(lambda: not json.loads(self.desktop.extension_call("State"))["active"], 2, "control to be released")
        self.assertFalse(json.loads(self.desktop.extension_call("State"))["stopped"])


class AppsAndWindows(ServerTest):
    def test_open_an_app_by_name_and_arrange_its_window(self):
        text = self.ok("open", target="text editor")
        self.assertIn("Text Editor", text)
        listed = self.ok("list_windows")
        window = re.search(r"(w\d+) Text Editor", listed)[1]
        self.ok("window", action="move", window=window, x=100, y=100, width=800, height=600)
        self.assertEqual(self.desktop.wait_window("Text Editor")["frame"], [100, 100, 800, 600])
        self.ok("window", action="maximize", window="text editor")
        self.assertTrue(self.desktop.wait_window("Text Editor")["maximized"])
        self.assertIn("Closed", self.ok("window", action="close", window=window))

    def test_open_type_save_without_needless_looking(self):
        self.ok("open", target="text editor")
        self.ok("type_text", text="Dear diary,\nünï 😀")
        self.ok("press_key", keys="ctrl+s")
        target = self.desktop.root / "home/diary é.txt"
        self.assertIn("Saved as", self.ok("choose_file", path=str(target)))
        self.assertEqual(target.read_text().strip(), "Dear diary,\nünï 😀")

    def test_the_activities_overview_is_called_by_its_name(self):
        self.ok("screenshot")
        self.assertIn("Activities overview", self.ok("press_key", keys="super"))
        self.assertIn("Activities overview", self.ok("read_ui"))
        self.ok("press_key", keys="Escape")

    def test_open_a_file_with_a_chosen_app(self):
        note = self.desktop.root / "home/a note.txt"
        note.write_text("hello")
        self.assertIn("a note.txt", self.ok("open", target=str(note), app="text editor"))

    def test_open_mistakes_are_explained(self):
        for target, word in (("no such program", "similar"), ("/no/such/file", "no file")):
            text, _, failed = self.call("open", target=target)
            self.assertTrue(failed)
            self.assertIn(word, text.lower())

    def test_clipboard_both_ways(self):
        self.ok("clipboard", action="write", text="héllo 😀")
        self.assertIn("héllo 😀", self.ok("clipboard", action="read"))
        picture = self.desktop.root / "dot.png"
        Image.new("RGB", (30, 20), "#ff0000").save(picture)
        self.ok("clipboard", action="write", image=str(picture))
        _, pictures, _ = self.call("clipboard", action="read")
        self.assertEqual(pictures[0].size, (30, 20))

    def test_waiting_for_a_window_and_giving_up(self):
        self.desktop.run(["bash", "-c", f"sleep 1.5; python3 {harness.HERE}/apps/recorder.py {self.desktop.root}/late.jsonl title=Latecomer"])
        self.assertIn("Latecomer", self.ok("wait_for", window="latecomer", timeout=15))
        started = time.monotonic()
        text, _, failed = self.call("wait_for", window="never", timeout=1)
        self.assertTrue(failed)
        self.assertLess(time.monotonic() - started, 3)
        self.assertIn("1 s", text)


class Website(ServerTest):
    page = "tricky.html"

    def test_wait_for_text_that_appears_and_disappears(self):
        self.ok("click", ref=self.ref("Start slow job"))
        self.assertIn("Finished loading", self.ok("wait_for", text="finished loading", timeout=8))
        self.ok("click", ref=self.ref("Accept all"))
        self.ok("wait_for", text="We use cookies", gone=True, timeout=5)

    def test_steps_run_in_order_and_end_with_a_picture(self):
        listing = self.ok("read_ui")
        text, pictures, failed = self.call(
            "do_steps",
            steps=[
                {"tool": "click", "args": {"ref": self.ref("Accept all", listing)}},
                {"tool": "type_text", "args": {"ref": self.ref("Rich editor", listing), "text": "step two"}},
                {"tool": "press_key", "args": {"keys": "ctrl+a"}},
            ],
        )
        self.assertFalse(failed, text)
        self.assertEqual(len(pictures), 1)
        self.assertEqual(self.web.wait("rich")["kind"], "rich")
        wait_until(lambda: self.web.last("rich")["value"].strip() == "step two", 3, "the text")

    def test_steps_stop_at_the_first_failure(self):
        text, _, failed = self.call(
            "do_steps",
            steps=[
                {"tool": "click", "args": {"ref": self.ref("Span button")}},
                {"tool": "click", "args": {"ref": "e99999"}},
                {"tool": "click", "args": {"ref": self.ref("Icon only")}},
            ],
        )
        self.assertTrue(failed)
        self.assertIn("Step 2", text)
        self.assertIn("1 done", text)
        time.sleep(0.3)
        self.assertIsNone(self.web.last("icon"))

    def test_hover_drag_scroll_and_position_clicks_work_through_the_server(self):
        listing = self.ok("read_ui", everything=True)
        self.ok("screenshot")
        x, y = map(int, re.search(r'button "Plain button" \((\d+),(\d+)\)', listing).groups())
        self.ok("hover", coordinate=[x, y])
        self.ok("click", coordinate=[x, y])
        self.web.wait("click")
        self.ok("scroll", direction="down", amount=3, coordinate=[x, y])
        self.web.wait("pagescroll")


class Records(ServerTest):
    page = "form.html"

    def test_the_log_is_private_readable_and_never_shows_passwords(self):
        listing = self.ok("read_ui")
        self.ok("type_text", ref=self.ref("Email", listing), text="me@example.com")
        self.ok("type_text", ref=self.ref("Password", listing), text="hunter2secret")
        self.ok("fill_form", fields=[{"ref": self.ref("Password", listing), "value": "other-secret"}])
        self.call("click", ref="e99999")
        log = self.desktop.root / "state/gui_tools/actions.log"
        text = log.read_text()
        self.assertEqual(stat.S_IMODE(os.stat(log).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(log.parent).st_mode), 0o700)
        self.assertIn("me@example.com", text)
        self.assertNotIn("hunter2secret", text)
        self.assertNotIn("other-secret", text)
        self.assertRegex(text, r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d +type_text ")
        self.assertRegex(text, r"click +NOT DONE: There is no element e99999")


class Stopping(ServerTest):
    def test_a_stopped_server_only_answers_status(self):
        hand = remote.Hand(self.desktop)
        self.addCleanup(hand.close)
        hand.key(remote.ESC, remote.CTRL)
        try:
            for tool, args in (("screenshot", {}), ("read_ui", {}), ("press_key", {"keys": "a"}), ("open", {"target": "text editor"}),
                               ("list_windows", {}), ("clipboard", {"action": "read"}), ("wait_for", {"seconds": 1}),
                               ("window", {"action": "minimize", "window": "x"}), ("do_steps", {"steps": [{"tool": "screenshot"}]})):  # fmt: skip
                with self.subTest(tool):
                    text, pictures, failed = self.call(tool, **args)
                    self.assertTrue(failed)
                    self.assertIn("pill", text)
                    self.assertEqual(pictures, [])
            self.assertIn("stopped", self.ok("status").lower())
        finally:
            x, y, w, h = json.loads(self.desktop.extension_call("State"))["pill"]
            hand.click(x + w // 2, y + h // 2)


if __name__ == "__main__":
    unittest.main()
