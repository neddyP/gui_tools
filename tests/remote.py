"""A bare remote-control client, written separately from the real one, to play "some other hand on the mouse"."""

import time

from gi.repository import Gio, GLib

RD, SC = "org.gnome.Mutter.RemoteDesktop", "org.gnome.Mutter.ScreenCast"
CTRL, ESC = 0xFFE3, 0xFF1B


def connect(address):
    flags = Gio.DBusConnectionFlags
    return Gio.DBusConnection.new_for_address_sync(address, flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None)


class Hand:
    def __init__(self, desktop, connector="Meta-0", bus=None, warm=True):
        self.bus = bus or connect(desktop.address)
        self.session = self._call(RD, "/org/gnome/Mutter/RemoteDesktop", RD, "CreateSession")[0]
        sid = self._call(RD, self.session, "org.freedesktop.DBus.Properties", "Get", "(ss)", RD + ".Session", "SessionId")[0]
        cast = self._call(SC, "/org/gnome/Mutter/ScreenCast", SC, "CreateSession", "(a{sv})", {"remote-desktop-session-id": GLib.Variant("s", sid)})[0]
        self.stream = self._call(SC, cast, SC + ".Session", "RecordMonitor", "(sa{sv})", connector, {})[0]
        self.do("Start")
        # A mouse that has just been plugged in: apps need a moment to notice it, or they miss its first click.
        if warm:
            self.do("NotifyPointerMotionRelative", "(dd)", 0.0, 0.0)
        time.sleep(0.15)

    def _call(self, dest, path, iface, method, signature=None, *args):
        value = GLib.Variant(signature, args) if signature else None
        return self.bus.call_sync(dest, path, iface, method, value, None, 0, 5000, None).unpack()

    def do(self, method, signature=None, *args):
        return self._call(RD, self.session, RD + ".Session", method, signature, *args)

    def move(self, x, y):
        self.do("NotifyPointerMotionAbsolute", "(sdd)", self.stream, float(x - 1), float(y))
        self.do("NotifyPointerMotionAbsolute", "(sdd)", self.stream, float(x), float(y))

    def click(self, x, y, button=272):
        self.move(x, y)
        time.sleep(0.03)
        self.do("NotifyPointerButton", "(ib)", button, True)
        time.sleep(0.03)
        self.do("NotifyPointerButton", "(ib)", button, False)
        time.sleep(0.05)

    def key(self, sym, *mods):
        for mod in mods:
            self.do("NotifyKeyboardKeysym", "(ub)", mod, True)
            time.sleep(0.015)
        self.do("NotifyKeyboardKeysym", "(ub)", sym, True)
        time.sleep(0.02)
        self.do("NotifyKeyboardKeysym", "(ub)", sym, False)
        for mod in reversed(mods):
            time.sleep(0.015)
            self.do("NotifyKeyboardKeysym", "(ub)", mod, False)
        time.sleep(0.05)

    def alive(self):
        try:
            self.do("NotifyPointerMotionRelative", "(dd)", 0.0, 0.0)
            return True
        except GLib.Error:
            return False

    def close(self):
        if not self.bus.is_closed():
            self.bus.close_sync(None)
