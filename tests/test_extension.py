"""The GNOME extension: windows, clipboard, special characters, and above all the brakes."""

import json
import time
import unittest

from gi.repository import GLib

from tests import harness, remote
from tests.harness import wait_until


class ExtensionTest(harness.DesktopTest):
    def setUp(self):
        super().setUp()
        self.ext = self.desktop.extension_call
        if self.state()["stopped"]:  # a failed test left it on. Do not let it drag the others down
            self.clear_stop()

    def state(self):
        return json.loads(self.ext("State"))

    def hand(self, **kw):
        hand = remote.Hand(self.desktop, **kw)
        self.addCleanup(hand.close)
        return hand

    def caller(self):
        """A separate program talking to the extension."""
        bus = remote.connect(self.desktop.address)
        self.addCleanup(lambda: bus.is_closed() or bus.close_sync(None))

        def call(method, signature=None, *args):
            value = GLib.Variant(signature, args) if signature else None
            return bus.call_sync("local.GuiTools", "/local/GuiTools", "local.GuiTools1", method, value, None, 0, 8000, None).unpack()

        return bus, call

    def take_control(self, label="Claude"):
        """Begin, open a remote session, and teach the extension which hand is ours."""
        bus, call = self.caller()
        call("Begin", "(s)", label)
        mine = self.hand(bus=bus, warm=False)
        call("Armed")
        call("Learn", "(b)", True)
        for _ in range(2):  # GNOME only reports a device when it differs from the last one used
            mine.move(700, 900)
            mine.key(0xFFE1)
        time.sleep(0.1)
        call("Learn", "(b)", False)
        self.addCleanup(self.release, bus, call)
        return bus, call, mine

    def release(self, bus, call):
        if not bus.is_closed():
            try:
                call("End")
            except GLib.Error:
                pass
            bus.close_sync(None)
        wait_until(lambda: not self.state()["active"], 5, "control to be released")

    def clear_stop(self):
        x, y, w, h = self.state()["pill"]
        self.hand().click(x + w // 2, y + h // 2)
        wait_until(lambda: not self.state()["stopped"], 3, "the pill click to clear the stop")


class Windows(ExtensionTest):
    def test_window_list_has_everything_needed_to_find_and_read_a_window(self):
        process, _ = self.desktop.app("widgets", "title=Alpha")
        window = self.desktop.wait_window("Alpha")
        self.assertEqual(window["title"], "Alpha")
        self.assertEqual(window["pid"], process.pid)
        wait_until(lambda: self.desktop.wait_window("Alpha")["focused"], 5, "focus")
        x, y, w, h = window["frame"]
        self.assertGreaterEqual(w, 520)
        self.assertTrue(0 <= x < 1920 and 0 <= y < 1080)
        self.assertGreaterEqual(window["buffer"][2], w, "the buffer includes the shadow")
        self.assertTrue(window["a11y"][0].startswith(":"), "GTK 4 windows publish their accessibility address")
        self.assertEqual((window["kind"], window["workspace"], window["monitor"]), ("window", 0, 0))
        self.assertFalse(window["minimized"] or window["maximized"] or window["fullscreen"])

    def test_focus_and_stacking_order(self):
        self.desktop.app("recorder", "title=One", "id=local.test.One")
        self.desktop.app("recorder", "title=Two", "id=local.test.Two")
        wait_until(lambda: self.desktop.wait_window("Two")["focused"], 5, "Two to open in front")
        one = self.desktop.wait_window("One")
        self.ext("WindowOp", "(tss)", one["id"], "focus", "{}")
        wait_until(lambda: self.desktop.wait_window("One")["focused"], 5, "One to get focus")
        self.assertEqual([w["title"] for w in self.desktop.windows()][:2], ["One", "Two"], "front window first")

    def test_every_window_operation(self):
        self.desktop.app("recorder", "title=Anchor", "id=local.test.Anchor")  # GNOME deletes empty workspaces
        self.desktop.wait_window("Anchor")
        self.desktop.app("recorder", "title=Box")
        box = self.desktop.wait_window("Box")

        def op(name, want, **args):
            self.ext("WindowOp", "(tss)", box["id"], name, json.dumps(args))
            wait_until(lambda: want(self.desktop.wait_window("Box")), 5, f"{name}: {self.desktop.wait_window('Box')}")

        op("move_resize", lambda w: w["frame"] == [100, 120, 500, 400], x=100, y=120, w=500, h=400)
        op("maximize", lambda w: w["maximized"] and w["frame"][2] == 1920)
        op("restore", lambda w: not w["maximized"])
        op("move_resize", lambda w: w["frame"] == [300, 200, 600, 300], x=300, y=200, w=600, h=300)
        op("fullscreen", lambda w: w["fullscreen"] and w["frame"] == [0, 0, 1920, 1080])
        op("restore", lambda w: not w["fullscreen"])
        op("minimize", lambda w: w["minimized"])
        op("restore", lambda w: not w["minimized"])
        op("workspace", lambda w: w["workspace"] == 1, index=1)
        self.assertEqual(self.state()["workspace"], 0, "moving a window must not drag the user along")
        op("focus", lambda w: w["focused"])
        wait_until(lambda: self.state()["workspace"] == 1, 3, "GNOME to follow the window to its workspace")
        op("workspace", lambda w: w["workspace"] == 0, index=0)
        op("focus", lambda w: w["focused"])
        self.ext("WindowOp", "(tss)", box["id"], "close", "{}")
        wait_until(lambda: not [w for w in self.desktop.windows() if w["title"] == "Box"], 5, "close")

    def test_moving_a_maximized_window_unmaximizes_it_first(self):
        self.desktop.app("recorder", "title=Max")
        window = self.desktop.wait_window("Max")
        self.ext("WindowOp", "(tss)", window["id"], "maximize", "{}")
        wait_until(lambda: self.desktop.wait_window("Max")["maximized"], 5, "maximize")
        self.ext("WindowOp", "(tss)", window["id"], "move_resize", json.dumps({"x": 50, "y": 60, "w": 700, "h": 500}))
        wait_until(lambda: self.desktop.wait_window("Max")["frame"] == [50, 60, 700, 500], 5, "the move")

    def test_unknown_window_and_unknown_operation_are_refused(self):
        for window_id, op in ((12345, "focus"), (None, "explode")):
            if window_id is None:
                self.desktop.app("recorder", "title=Real")
                window_id = self.desktop.wait_window("Real")["id"]
            with self.subTest(op), self.assertRaises(GLib.Error):
                self.ext("WindowOp", "(tss)", window_id, op, "{}")


class Brakes(ExtensionTest):
    def signals(self):
        seen = []
        bus, _ = self.caller()
        context = GLib.MainContext.default()
        bus.signal_subscribe(None, "local.GuiTools1", None, "/local/GuiTools", None, 0, lambda *a: seen.append((a[4], *a[5].unpack())))

        def names():
            while context.iteration(False):
                pass
            return [s[0] for s in seen]

        return names

    def test_ctrl_esc_cuts_the_connection_and_stays_stopped(self):
        names = self.signals()
        _, call, mine = self.take_control()
        self.assertTrue(mine.alive())
        self.hand().key(remote.ESC, remote.CTRL)
        wait_until(lambda: self.state()["stopped"], 2, "the stop")
        self.assertFalse(mine.alive(), "GNOME itself must have cut the remote session")
        wait_until(lambda: "Stopped" in names(), 2, "the Stopped signal")
        with self.assertRaises(GLib.Error) as caught:
            self.caller()[1]("Begin", "(s)", "Claude again")
        self.assertIn("stopped", str(caught.exception))
        self.clear_stop()
        wait_until(lambda: "Cleared" in names(), 2, "the Cleared signal")

    def test_stop_works_even_when_claude_is_not_in_control(self):
        self.hand().key(remote.ESC, remote.CTRL)
        wait_until(lambda: self.state()["stopped"], 2, "the stop")
        self.clear_stop()

    def test_pressing_it_twice_in_a_panic_does_not_switch_it_back_on(self):
        human = self.hand()
        for _ in range(4):
            human.key(remote.ESC, remote.CTRL)
        self.assertTrue(self.state()["stopped"])
        self.clear_stop()

    def test_no_message_can_clear_a_stop(self):
        self.hand().key(remote.ESC, remote.CTRL)
        wait_until(lambda: self.state()["stopped"], 2, "the stop")
        _, call = self.caller()
        for method, signature, args in (("End", None, ()), ("Armed", None, ()), ("Learn", "(b)", (True,)), ("Begin", "(s)", ("x",))):
            try:
                call(method, signature, *args)
            except GLib.Error:
                pass
            self.assertTrue(self.state()["stopped"], f"{method} cleared the stop")
        self.clear_stop()

    def test_clicking_the_pill_while_claude_works_stops_it(self):
        _, _, mine = self.take_control()
        x, y, w, h = self.state()["pill"]
        self.hand().click(x + w // 2, y + h // 2)
        wait_until(lambda: self.state()["stopped"], 2, "the stop")
        self.assertFalse(mine.alive())
        self.clear_stop()

    def test_gnomes_own_sharing_button_counts_as_a_stop(self):
        _, _, mine = self.take_control()
        mine.do("Stop")  # what GNOME does when its orange button is clicked: the session ends without our End
        wait_until(lambda: self.state()["stopped"], 2, "the stop")
        self.clear_stop()

    def test_a_crashed_controller_is_released_without_a_stop(self):
        bus, _, mine = self.take_control()
        self.assertTrue(self.state()["active"])
        bus.close_sync(None)
        wait_until(lambda: not self.state()["active"], 3, "release")
        time.sleep(0.6)
        self.assertFalse(self.state()["stopped"])

    def test_a_normal_end_is_not_a_stop(self):
        _, call, mine = self.take_control()
        call("End")
        wait_until(lambda: not mine.alive(), 1, "no pill on screen must mean no control session is open")
        time.sleep(0.6)
        self.assertFalse(self.state()["stopped"])
        self.assertFalse(self.state()["active"])

    def test_only_one_controller_at_a_time(self):
        _, call, _ = self.take_control("Session A")
        _, other = self.caller()
        with self.assertRaises(GLib.Error) as caught:
            other("Begin", "(s)", "Session B")
        self.assertIn("Session A", str(caught.exception))
        call("End")
        other("Begin", "(s)", "Session B")
        other("End")

    def test_a_stranger_cannot_end_someone_elses_control(self):
        self.take_control()
        with self.assertRaises(GLib.Error):
            self.caller()[1]("End")
        self.assertTrue(self.state()["active"])

    def test_my_own_hand_is_not_mistaken_for_the_user(self):
        names = self.signals()
        _, _, mine = self.take_control()
        for i in range(10):
            mine.move(400 + i * 10, 900)
            mine.key(ord("a"))
        self.assertNotIn("Human", names())
        self.assertFalse(self.state()["paused"])

    def test_another_hand_on_mouse_or_keyboard_is_noticed_at_once(self):
        for what in ("mouse", "keyboard"):
            with self.subTest(what):
                names = self.signals()
                bus, call, mine = self.take_control()
                mine.move(500, 900)
                human = self.hand()
                started = time.monotonic()
                human.move(600, 800) if what == "mouse" else human.key(ord("x"))
                wait_until(lambda: "Human" in names(), 1, "the Human signal", every=0.005)
                self.assertLess(time.monotonic() - started, 0.4)
                self.assertTrue(self.state()["paused"])
                self.assertLess(self.state()["human_idle_ms"], 1000)
                mine.move(510, 900)
                wait_until(lambda: not self.state()["paused"], 1, "the pause to end when I continue")
                self.release(bus, call)

    def test_how_long_the_user_has_been_still(self):
        human = self.hand()
        human.move(300, 300)
        time.sleep(0.5)
        idle = self.state()["human_idle_ms"]
        self.assertTrue(400 <= idle <= 1500, idle)
        _, _, mine = self.take_control()
        mine.move(800, 900)
        later = self.state()["human_idle_ms"]
        self.assertGreater(later, idle, "my own moves must not reset the user's idle time")


class Indicator(ExtensionTest):
    def test_the_pill_shows_only_while_it_matters(self):
        self.assertIsNone(self.state()["pill"])
        _, call, _ = self.take_control()
        x, y, w, h = self.state()["pill"]
        self.assertTrue(w > 100 and h > 10 and y < 40, (x, y, w, h))
        call("End")
        wait_until(lambda: self.state()["pill"] is None, 3, "the pill to go away")

    def test_the_frame_around_the_screen_does_not_block_clicks(self):
        _, events = self.desktop.app("recorder", "fullscreen=1")
        wait_until(lambda: self.desktop.wait_window("Recorder")["fullscreen"], 5, "fullscreen")
        _, _, mine = self.take_control()
        for x, y in ((1, 500), (1918, 500), (900, 1078), (900, 1)):
            mine.click(x, y)
            wait_until(lambda: [e for e in events("press") if (round(e["x"]), round(e["y"])) == (x, y)], 2, f"the click at {x},{y}")


class TextAndClipboard(ExtensionTest):
    def test_special_characters_reach_the_focused_field(self):
        _, events = self.desktop.app("widgets")
        wait_until(lambda: self.state()["im_focus"], 5, "the first field to have focus")
        self.assertTrue(self.ext("CommitText", "(s)", "café 😀 “hi”"))
        wait_until(lambda: events("name") and events("name")[-1]["value"] == "café 😀 “hi”", 3, "the text")

    def test_it_says_so_when_nothing_can_take_text(self):
        self.desktop.app("recorder")
        self.desktop.wait_window("Recorder")
        time.sleep(0.3)
        self.assertFalse(self.ext("CommitText", "(s)", "lost"))

    def test_clipboard_round_trip_survives_the_end_of_control(self):
        picture = bytes(range(256)) * 400
        bus, call, _ = self.take_control()
        call("ClipboardSet", "(say)", "text/plain;charset=utf-8", "héllo 😀".encode())
        self.assertEqual(bytes(call("ClipboardGet", "(s)", "text/plain;charset=utf-8")[0]).decode(), "héllo 😀")
        self.release(bus, call)
        self.assertEqual(bytes(self.ext("ClipboardGet", "(s)", "text/plain;charset=utf-8")).decode(), "héllo 😀")
        self.ext("ClipboardSet", "(say)", "image/png", picture)
        self.assertIn("image/png", self.ext("ClipboardTypes"))
        self.assertEqual(bytes(self.ext("ClipboardGet", "(s)", "image/png")), picture)

    def test_reading_a_type_that_is_not_there_is_an_error_not_a_hang(self):
        self.ext("ClipboardSet", "(say)", "text/plain;charset=utf-8", b"x")
        started = time.monotonic()
        with self.assertRaises(GLib.Error):
            self.ext("ClipboardGet", "(s)", "image/png")
        self.assertLess(time.monotonic() - started, 5)


class Apps(ExtensionTest):
    def test_finding_and_launching_an_app_gives_it_focus(self):
        found = json.loads(self.ext("Apps", "(s)", "text editor"))
        self.assertIn("org.gnome.TextEditor.desktop", [app["id"] for app in found])
        self.ext("Launch", "(s)", json.dumps({"app": "org.gnome.TextEditor.desktop"}))
        wait_until(lambda: self.desktop.wait_window("Text Editor")["focused"], 20, "the editor to open in front")

    def test_opening_a_file_with_a_chosen_app(self):
        note = self.desktop.root / "home/my note.txt"
        note.write_text("hi")
        self.ext("Launch", "(s)", json.dumps({"app": "org.gnome.TextEditor.desktop", "uri": note.as_uri()}))
        self.desktop.wait_window("my note.txt")

    def test_unknown_app_is_refused(self):
        with self.assertRaises(GLib.Error):
            self.ext("Launch", "(s)", json.dumps({"app": "no.such.App.desktop"}))


if __name__ == "__main__":
    unittest.main()
