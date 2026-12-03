"""Taking control, giving it back, and getting out of the user's way."""

import contextlib
import json
import threading
import time
import unittest

from gi.repository import Gio, GLib

from gui_tools import bus, desktop, guard, keys, mutter
from gui_tools.errors import ToolError
from gui_tools.mcp import Call
from gui_tools.mutter import SessionClosed
from tests import harness, remote
from tests.harness import wait_until
from tests.test_mutter import arrange


class ControlTest(harness.DesktopTest):
    idle_release = 20.0

    def setUp(self):
        super().setUp()
        bus.start_loop()
        self.claude = self.claude_on(self.desktop)
        if self.desktop.extension and self.state()["stopped"]:
            self.clear_stop()

    def claude_on(self, where):
        claude = desktop.Desktop(where.address, idle_release=self.idle_release)
        self.addCleanup(claude.close)
        return claude

    def state(self):
        return json.loads(self.desktop.extension_call("State"))

    def human(self):
        hand = remote.Hand(self.desktop)
        self.addCleanup(hand.close)
        return hand

    def clear_stop(self):
        x, y, w, h = self.state()["pill"]
        self.human().click(x + w // 2, y + h // 2)
        wait_until(lambda: not self.state()["stopped"], 3, "the pill to clear the stop")

    def rest(self):
        """Let the user be still for long enough."""
        time.sleep(1.1)

    def recorder(self):
        _, events = self.desktop.app("recorder", "fullscreen=1")
        wait_until(lambda: self.desktop.wait_window("Recorder")["focused"], 5, "focus")
        return events


class Taking(ControlTest):
    def test_acting_shows_the_pill_and_reaches_the_app(self):
        events = self.recorder()
        self.rest()
        self.claude.look(0)
        with self.claude.acting() as hands:
            self.assertTrue(self.state()["active"])
            hands.key(ord("k"), True)
            hands.key(ord("k"), False)
        wait_until(lambda: "k" in [e["name"] for e in events("key")], 2, "the key")
        self.assertFalse(self.state()["paused"], "its own hands must not look like the user's")

    def test_looking_alone_needs_no_hands(self):
        self.assertEqual(self.claude.look(0).size, (1920, 1080))
        self.assertFalse(self.state()["active"])

    def test_it_must_look_before_it_touches(self):
        self.rest()
        with self.assertRaises(guard.MustLook) as caught:
            with self.claude.acting():
                pass
        self.assertNotIn("user used", str(caught.exception), "do not blame the user when Claude simply never looked")
        self.claude.look(0)
        with self.claude.acting():
            pass

    def test_actions_that_do_not_depend_on_the_screen_need_no_look(self):
        self.rest()
        with self.claude.acting(needs_look=False):
            pass

    def test_it_waits_for_the_user_to_be_still(self):
        self.rest()
        human = self.human()
        human.move(400, 400)
        started = time.monotonic()
        self.claude.look(0)
        with self.claude.acting():
            waited = time.monotonic() - started
        self.assertGreater(waited, 0.8)
        self.assertLess(waited, 2.5)

    def test_it_gives_up_waiting_for_a_busy_user_and_says_why(self):
        self.claude.guard.patience = 1.5
        human = self.human()
        busy = threading.Event()

        def work():
            x = 300
            while not busy.wait(0.1):
                x += 1
                human.move(x, 400)

        worker = threading.Thread(target=work)
        worker.start()
        try:
            self.claude.look(0)
            with self.assertRaises(guard.Paused) as caught:
                with self.claude.acting():
                    pass
            self.assertIn("using", str(caught.exception))
        finally:
            busy.set()
            worker.join()

    def test_two_claudes_cannot_both_have_the_mouse(self):
        self.rest()
        self.claude.look(0)
        other = self.claude_on(self.desktop)
        other.look(0)
        with self.claude.acting():
            pass
        with self.assertRaises(ToolError) as caught:
            with other.acting():
                pass
        self.assertIn("another", str(caught.exception).lower())


class Interrupting(ControlTest):
    def press_keys_forever(self):
        """Claude holds Shift and types, until something stops it. Returns the error and how long it took."""
        result = {}

        def run():
            try:
                with self.claude.acting() as hands:
                    hands.key(keys.SHIFT, True)
                    result["running"] = True
                    for _ in range(1000):
                        hands.key(ord("a"), True)
                        self.claude.guard.sleep(0.01)
                        hands.key(ord("a"), False)
                        self.claude.guard.sleep(0.01)
            except Exception as error:
                result["error"], result["at"] = error, time.monotonic()

        thread = threading.Thread(target=run)
        thread.start()
        wait_until(lambda: result.get("running"), 10, f"Claude to start, got {result}")
        time.sleep(0.4)
        return thread, result

    def test_touching_the_mouse_cuts_it_off_and_leaves_nothing_pressed(self):
        events = self.recorder()
        self.rest()
        self.claude.look(0)
        thread, result = self.press_keys_forever()
        human = self.human()
        started = time.monotonic()
        human.move(500, 500)
        thread.join(3)
        self.assertIsInstance(result["error"], guard.Paused)
        self.assertLess(result["at"] - started, 0.4)
        time.sleep(0.2)
        down = {}
        for event in events():
            if event["kind"] in ("key", "keyup"):
                down[event["name"].lower()] = event["kind"] == "key"
        self.assertEqual([name for name, is_down in down.items() if is_down], [], "keys still held down")

    def test_after_a_takeover_it_waits_and_must_look_again(self):
        self.rest()
        self.claude.look(0)
        thread, result = self.press_keys_forever()
        self.human().move(500, 500)
        thread.join(3)
        started = time.monotonic()
        with self.assertRaises(guard.MustLook):
            with self.claude.acting():
                pass
        self.assertGreater(time.monotonic() - started, 1.3, "it must wait longer after a takeover")
        self.claude.look(0)
        with self.claude.acting():
            pass

    def test_ctrl_esc_stops_everything_until_the_pill_is_clicked(self):
        self.rest()
        self.claude.look(0)
        thread, result = self.press_keys_forever()
        self.human().key(remote.ESC, remote.CTRL)
        thread.join(3)
        self.assertIsInstance(result["error"], (guard.Stopped, guard.Paused))
        time.sleep(0.3)
        for action in (lambda: self.claude.look(0), lambda: self.claude.acting().__enter__()):
            with self.assertRaises(guard.Stopped) as caught:
                action()
            self.assertIn("pill", str(caught.exception))
        self.clear_stop()
        self.rest()
        self.claude.look(0)
        with self.claude.acting():
            pass

    def test_a_stop_before_claude_ever_started_counts_too(self):
        self.human().key(remote.ESC, remote.CTRL)
        wait_until(lambda: self.state()["stopped"], 2, "the stop")
        with self.assertRaises(guard.Stopped):
            self.claude.look(0)
        self.clear_stop()

    def test_cancelling_from_claude_code_wakes_it_at_once(self):
        call = Call()
        threading.Timer(0.2, call.cancel).start()
        started = time.monotonic()
        with self.assertRaises(guard.Cancelled):
            with self.claude.guard.during(call):
                self.claude.guard.sleep(10)
        self.assertLess(time.monotonic() - started, 0.6)
        with self.claude.guard.during(Call()):
            self.claude.guard.sleep(0.01)  # the next call starts fresh


class GivingBack(ControlTest):
    idle_release = 1.0

    def test_control_ends_by_itself_and_can_start_again(self):
        self.rest()
        self.claude.look(0)
        for _ in range(2):
            with self.claude.acting():
                self.assertTrue(self.state()["active"])
            wait_until(lambda: not self.state()["active"], 4, "control to be given back")

    def test_it_is_not_released_in_the_middle_of_something_long(self):
        self.rest()
        self.claude.look(0)
        with self.claude.acting() as hands:
            time.sleep(1.8)
            self.assertTrue(self.state()["active"])
            hands.key(keys.SHIFT, True)
            hands.key(keys.SHIFT, False)


class FakeScreenSaver:
    """The invisible desktop cannot lock (it has no login service), so this answers "are you locked?" instead."""

    def __init__(self, where):
        self.active = False
        self.bus = remote.connect(where.address)
        node = Gio.DBusNodeInfo.new_for_xml(
            '<node><interface name="org.gnome.ScreenSaver"><method name="GetActive"><arg type="b" direction="out"/></method></interface></node>'
        )
        self.bus.register_object("/org/gnome/ScreenSaver", node.interfaces[0], self._answer, None, None)
        self.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                           GLib.Variant("(su)", ("org.gnome.ScreenSaver", 4)), None, 0, 3000, None)  # fmt: skip

    def _answer(self, _c, _s, _p, _i, _m, _a, invocation):
        invocation.return_value(GLib.Variant("(b)", (self.active,)))


class OwnHands(ControlTest):
    """Claude must never mistake its own hand for the user's."""

    def test_when_gnome_is_busy_and_reports_only_one_of_the_two_devices(self):
        real, calls = mutter.Session.warm_up, []

        def merged(session):
            calls.append(1)
            if len(calls) > 1:
                return real(session)
            for down in (True, False):  # only the keyboard is noticed: GNOME merges reports that come too fast
                session._send("NotifyKeyboardKeycode", "(ub)", mutter._NO_KEY, down)
            time.sleep(0.1)

        mutter.Session.warm_up = merged
        self.addCleanup(setattr, mutter.Session, "warm_up", real)
        self.rest()
        self.claude.look(0)
        with self.claude.acting() as hands:
            for x in range(5):
                hands.move(hands.monitors[0], 1000 + x, 700)
                self.claude.guard.sleep(0.03)
        self.assertFalse(self.state()["paused"])


class Locked(ControlTest):
    """When GNOME locks, it switches extensions off. When it unlocks, it switches them back on."""

    def lock(self, on):
        self.saver.active = on
        method = "DisableExtension" if on else "EnableExtension"
        self.desktop.call("org.gnome.Shell.Extensions", "/org/gnome/Shell/Extensions", "org.gnome.Shell.Extensions",
                          method, GLib.Variant("(s)", (harness.EXTENSION,)))  # fmt: skip
        wait_until(lambda: self.desktop.owned("local.GuiTools") != on, 5, f"the extension to follow lock={on}")

    def setUp(self):
        super().setUp()
        self.saver = FakeScreenSaver(self.desktop)
        self.addCleanup(self.saver.bus.close_sync, None)

    def is_cut(self, hands):
        try:
            hands.key(keys.SHIFT, True)
            hands.key(keys.SHIFT, False)
        except SessionClosed:
            return True

    def test_nothing_works_behind_the_lock_screen_and_control_is_cut(self):
        self.rest()
        self.claude.look(0)
        with self.claude.acting() as hands:
            pass
        self.lock(True)
        try:
            wait_until(lambda: self.is_cut(hands), 1, "GNOME to cut the session, so that even a direct key press fails")
            for action in (lambda: self.claude.look(0), lambda: self.claude.acting().__enter__()):
                with self.assertRaises(guard.Locked):
                    action()
        finally:
            self.lock(False)
        self.rest()
        self.claude.look(0)
        with self.claude.acting():
            pass

    def test_a_stop_survives_locking_and_unlocking(self):
        self.human().key(remote.ESC, remote.CTRL)
        wait_until(lambda: self.state()["stopped"], 2, "the stop")
        self.lock(True)
        self.lock(False)
        self.assertTrue(self.state()["stopped"])
        with self.assertRaises(guard.Stopped):
            self.claude.look(0)
        self.clear_stop()


class MonitorChanges(ControlTest):
    options = {"monitors": ["1920x1080", "1280x720"]}

    def test_plugging_or_rescaling_is_not_mistaken_for_a_stop(self):
        self.rest()
        self.claude.look(0)
        with self.claude.acting():
            pass
        arrange(self.desktop, (0, 0, 1.5), (1280, 0, 1.0))
        time.sleep(0.6)
        self.assertFalse(self.state()["stopped"])
        self.claude.look(0)
        self.assertEqual((self.claude.monitors[0].w, self.claude.monitors[0].h), (1280, 720), "it must notice the new scaling")
        self.rest()
        self.claude.look(0)
        with self.claude.acting():
            pass
        arrange(self.desktop, (0, 0, 1.0), (1920, 0, 1.0))


class SharingButton(ControlTest):
    def test_gnomes_orange_button_stops_claude_even_when_it_only_looks(self):
        picture = self.claude.look(0)
        time.sleep(0.4)
        picture = self.claude.look(0)
        orange = [(x, y) for x in range(960, 1920) for y in range(8, 24) if picture.getpixel((x, y)) == (255, 120, 0)]
        self.assertTrue(orange, "GNOME shows its sharing button while the screen is being captured")
        with contextlib.suppress(GLib.Error):  # that button ends every remote session, the test's own one too
            self.human().click(orange[0][0] + 12, 16)
        wait_until(lambda: self.state()["stopped"], 3, "the stop")
        with self.assertRaises(guard.Stopped):
            self.claude.look(0)
        self.clear_stop()


class WithoutExtension(ControlTest):
    options = {"extension": False}

    def test_it_can_look_but_not_touch(self):
        self.assertEqual(self.claude.look(0).size, (1920, 1080))
        with self.assertRaises(ToolError) as caught:
            with self.claude.acting():
                pass
        self.assertIn("log out", str(caught.exception))


del ControlTest  # the base class has no tests of its own

if __name__ == "__main__":
    unittest.main()
