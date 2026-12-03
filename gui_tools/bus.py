"""D-Bus, the messaging system every Linux desktop program uses to talk to the others.

Calls can be made from any thread. Signals arrive on one background thread.
"""

import os
import threading
from typing import Callable, NamedTuple

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

PROPERTIES = "org.freedesktop.DBus.Properties"
_BATCH = 400  # how many questions may be in flight at once

_loop_lock = threading.Lock()
_loop_thread = None


class BusError(Exception):
    """A call failed. name is the D-Bus error name, the text is the human part."""

    def __init__(self, error: GLib.Error):
        self.name = Gio.DBusError.get_remote_error(error) or ""
        Gio.DBusError.strip_remote_error(error)
        super().__init__(error.message)

    @property
    def gone(self) -> bool:
        """The other side no longer exists."""
        return self.name.rpartition(".")[2] in ("UnknownMethod", "UnknownObject", "ServiceUnknown", "NameHasNoOwner", "NoReply", "Disconnected")


def start_loop():
    """Signals and parallel answers need something that listens. One thread does it for everything."""
    global _loop_thread
    with _loop_lock:
        if _loop_thread is None:
            loop = GLib.MainLoop()
            _loop_thread = threading.Thread(target=loop.run, name="signals", daemon=True)
            _loop_thread.start()


class Ask(NamedTuple):
    """One question for Bus.ask_many."""

    dest: str
    path: str
    iface: str
    method: str
    args: GLib.Variant | None = None


class Bus:
    def __init__(self, address: str):
        start_loop()
        flags = Gio.DBusConnectionFlags
        self.connection = Gio.DBusConnection.new_for_address_sync(
            address, flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None
        )
        self.connection.set_exit_on_close(False)

    def call(self, dest, path, iface, method, signature=None, *args, timeout=5.0):
        """Ask and wait. Returns the list of answers (often just one, often none)."""
        value = GLib.Variant(signature, args) if signature else None
        try:
            return self.connection.call_sync(dest, path, iface, method, value, None, 0, int(timeout * 1000), None).unpack()
        except GLib.Error as error:
            raise BusError(error) from None

    def get(self, dest, path, iface, name, timeout=5.0):
        return self.call(dest, path, PROPERTIES, "Get", "(ss)", iface, name, timeout=timeout)[0]

    def ask_many(self, questions: list[Ask], timeout=3.0) -> list:
        """Send many questions without waiting in between. A failed one gives None."""
        results = [None] * len(questions)
        for start in range(0, len(questions), _BATCH):
            batch = range(start, min(start + _BATCH, len(questions)))
            left = [len(batch)]
            done = threading.Event()

            def answered(connection, result, index):
                try:
                    results[index] = connection.call_finish(result).unpack()
                except GLib.Error:
                    pass
                left[0] -= 1
                if not left[0]:
                    done.set()

            for index in batch:
                dest, path, iface, method, args = questions[index]
                self.connection.call(dest, path, iface, method, args, None, 0, int(timeout * 1000), None, answered, index)
            done.wait(timeout + 1)
        return results

    def on_signal(self, sender, iface, name, path, callback: Callable) -> int:
        """callback(*values) runs on the signal thread. Returns an id for off()."""
        return self.connection.signal_subscribe(
            sender, iface, name, path, None, 0, lambda _c, _s, _p, _i, _n, values: callback(*values.unpack())
        )

    def on_owner_lost(self, name, callback: Callable[[], None]) -> int:
        """Call back when the program that owns this bus name goes away."""
        return self.connection.signal_subscribe(
            "org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged", "/org/freedesktop/DBus", name, 0,
            lambda _c, _s, _p, _i, _n, values: values.unpack()[2] == "" and callback(),
        )  # fmt: skip

    def off(self, subscription: int):
        self.connection.signal_unsubscribe(subscription)

    def has(self, name: str) -> bool:
        return self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner", "(s)", name)[0]

    def close(self):
        if not self.connection.is_closed():
            try:
                self.connection.close_sync(None)
            except GLib.Error:
                pass


def connect_session(address: str | None = None) -> Bus:
    """The user's own message bus."""
    address = address or os.environ.get("DBUS_SESSION_BUS_ADDRESS") or f"unix:path=/run/user/{os.getuid()}/bus"
    return Bus(address)
