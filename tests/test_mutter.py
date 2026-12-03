"""The control session: what we see and where the mouse lands, at every display scaling."""

import json
import time
import unittest

from gi.repository import GLib

from gui_tools import bus, keys, mutter, screen
from tests import harness
from tests.harness import wait_until

DC = "org.gnome.Mutter.DisplayConfig"


def arrange(desktop, *places):
    """Set monitor positions and scaling: (x, y, scale) for each one."""
    serial, monitors, _, _ = desktop.call(DC, "/org/gnome/Mutter/DisplayConfig", DC, "GetCurrentState")
    layout = []
    for (spec, modes, _), (x, y, scale) in zip(monitors, places):
        scale = min(modes[0][5], key=lambda s: abs(s - scale))
        layout.append((x, y, scale, 0, x == 0, [(spec[0], modes[0][0], {})]))
    args = GLib.Variant("(uua(iiduba(ssa{sv}))a{sv})", (serial, 1, layout, {}))
    desktop.call(DC, "/org/gnome/Mutter/DisplayConfig", DC, "ApplyMonitorsConfig", args)
    time.sleep(0.8)


class SessionTest(harness.DesktopTest):
    def open(self):
        session = mutter.Session(bus.connect_session(self.desktop.address))
        self.addCleanup(session.close)
        return session

    def pointer(self):
        return json.loads(self.desktop.extension_call("State"))["pointer"][:2]

    def assertLands(self, session, monitor, x, y):
        """Screenshot pixel -> where the desktop says the pointer is -> back to the same screenshot pixel."""
        session.move(monitor, *monitor.to_stream(x, y))
        lx, ly = wait_until(lambda: monitor.contains(*self.pointer()) and self.pointer(), 2, "the pointer to arrive")
        time.sleep(0.05)
        lx, ly = self.pointer()
        back = monitor.from_logical(lx, ly)
        self.assertLessEqual(max(abs(back[0] - x), abs(back[1] - y)), 2, f"aimed at {(x, y)}, landed at {back}")


class OneMonitor(SessionTest):
    def test_picture_and_pointer(self):
        session = self.open()
        monitor = session.monitors[0]
        self.assertEqual((monitor.px_w, monitor.px_h, monitor.primary), (1920, 1080, True))
        self.assertEqual(session.frame(0).size, (1920, 1080))
        for x, y in ((5, 5), (300, 8), (960, 540), (4, 4), (500, 3), (1915, 1075)):
            self.assertLands(session, monitor, x, y)
        self.assertFalse(json.loads(self.desktop.extension_call("State"))["overview"], "leaving the corner opened the overview")

    def test_picture_shows_what_is_on_screen_now(self):
        session = self.open()
        before = session.frame(0)
        self.desktop.app("recorder", "fullscreen=1")
        wait_until(lambda: screen.changed(before, session.frame(0), session.monitors[0]), 5, "the new window in the picture")

    def test_clicks_scrolls_and_keys_arrive(self):
        _, events = self.desktop.app("recorder", "fullscreen=1")
        wait_until(lambda: self.desktop.wait_window("Recorder")["focused"], 5, "focus")
        session = self.open()
        session.warm_up()
        session.move(session.monitors[0], 700, 500)
        for button, number in (("left", 1), ("middle", 2), ("right", 3)):
            session.button(button, True)
            time.sleep(0.02)
            session.button(button, False)
            wait_until(lambda: [e for e in events("release") if e["button"] == number], 2, f"the {button} click")
        session.wheel(0, 2)
        session.wheel(0, -1)
        wait_until(lambda: len(events("scroll")) >= 3, 2, "three wheel steps")
        self.assertEqual([e["direction"] for e in events("scroll")], ["down", "down", "up"])
        session.key(keys.SHIFT, True)
        time.sleep(0.02)
        session.key(ord("a"), True)
        session.key(ord("a"), False)
        session.key(keys.SHIFT, False)
        wait_until(lambda: "A" in [e["name"] for e in events("key")], 2, "a capital A")

    def test_quiet_returns_fast_on_a_still_screen_and_waits_out_movement(self):
        session = self.open()
        session.frame(0)
        time.sleep(0.5)
        started = time.monotonic()
        session.quiet(0.15, 2.0, time.sleep)
        self.assertLess(time.monotonic() - started, 0.35)
        self.desktop.app("recorder", "fullscreen=1")
        wait_until(lambda: self.desktop.wait_window("Recorder")["fullscreen"], 5, "fullscreen")
        time.sleep(1)
        session.key(keys.SUPER, True)
        session.key(keys.SUPER, False)  # opens the overview with an animation
        time.sleep(0.1)
        session.quiet(0.2, 3.0, time.sleep)
        still = session.frame(0)
        time.sleep(0.4)
        self.assertIsNone(screen.changed(still, session.frame(0), session.monitors[0]), "it was still moving")

    def test_closing_twice_and_using_it_afterwards(self):
        session = self.open()
        session.close()
        session.close()
        with self.assertRaises(mutter.SessionClosed):
            session.button("left", True)

    def test_caps_lock_is_reported(self):
        session = self.open()
        session.warm_up()
        self.assertFalse(session.caps_lock)
        session.key(keys.CAPS_LOCK, True)
        session.key(keys.CAPS_LOCK, False)
        wait_until(lambda: session.caps_lock, 2, "caps lock on")
        session.key(keys.CAPS_LOCK, True)
        session.key(keys.CAPS_LOCK, False)
        wait_until(lambda: not session.caps_lock, 2, "caps lock off")


class Scaling(SessionTest):
    options = {"monitors": ["1920x1080", "3440x1440"]}

    def test_both_monitors_at_several_scalings(self):
        for first, second in ((1.0, 1.0), (1.5, 1.0), (1.25, 1.5), (2.0, 1.25)):
            with self.subTest(scale=(first, second)):
                width = round(1920 / min((1.0, 1.25, 1.5, 2.0), key=lambda s: abs(s - first)))
                arrange(self.desktop, (0, 0, first), (width, 0, second))
                session = self.open()
                self.assertEqual([m.index for m in session.monitors], [0, 1])
                self.assertEqual([(m.px_w, m.px_h) for m in session.monitors], [(1920, 1080), (3440, 1440)])
                for monitor in session.monitors:
                    self.assertEqual(session.frame(monitor.index).size, (monitor.px_w, monitor.px_h))
                    w, h = monitor.shot
                    for x, y in ((10, 60), (w // 2, h // 2), (w - 10, h - 10)):
                        self.assertLands(session, monitor, x, y)
                session.close()


if __name__ == "__main__":
    unittest.main()
