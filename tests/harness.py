"""An invisible GNOME desktop for tests.

It runs a second gnome-shell with no real screen, its own home folder, settings and message buses.
Nothing here can read or change the real desktop. The only shared thing is the PipeWire sound/video
service, used read-only to fetch the picture.
"""

import atexit
import http.server
import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
EXTENSION = "gui-tools@local"

_SYSTEM_BUS = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig><type>system</type><listen>unix:path={path}</listen>
<policy context="default"><allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/>
<allow own="*"/><allow user="*"/></policy></busconfig>"""

_SETTINGS = """[org/gnome/shell]
enabled-extensions=[{extensions}]
welcome-dialog-last-shown-version='999'

[org/gnome/desktop/interface]
toolkit-accessibility=true

[org/gnome/desktop/session]
idle-delay=uint32 0

[org/gnome/desktop/screensaver]
lock-enabled=false
"""


def wait_until(check, timeout=15.0, what="condition", every=0.05):
    """Poll until check() is truthy and return its value."""
    end = time.monotonic() + timeout
    while True:
        value = check()
        if value:
            return value
        if time.monotonic() > end:
            raise AssertionError(f"timed out after {timeout}s waiting for {what}")
        time.sleep(every)


class Desktop:
    def __init__(self, monitors=("1920x1080",), extension=True):
        self.monitors, self.extension = monitors, extension
        self.root = Path(tempfile.mkdtemp(prefix="gui-tools-test-"))
        self.runtime = self.root / "run"
        self.env = None
        self.address = None
        self.bus = None
        self.children = []

    # ---- life cycle ----

    def start(self):
        for name in ("home", "config", "data", "cache", "state", "run"):
            (self.root / name).mkdir(mode=0o700)
        keyfile = self.root / "config/glib-2.0/settings/keyfile"
        keyfile.parent.mkdir(parents=True)
        keyfile.write_text(_SETTINGS.format(extensions=f"'{EXTENSION}'" if self.extension else ""))
        if self.extension:
            shutil.copytree(REPO / "extension" / EXTENSION, self.root / "data/gnome-shell/extensions" / EXTENSION)
        drop = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_SESSION_ID", "DESKTOP_STARTUP_ID", "XDG_ACTIVATION_TOKEN",
                "GNOME_SETUP_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "DBUS_STARTER_ADDRESS", "AT_SPI_BUS_ADDRESS")  # fmt: skip
        self.env = {key: value for key, value in os.environ.items() if key not in drop} | {
            "HOME": str(self.root / "home"),
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_RUNTIME_DIR": str(self.runtime),
            "XDG_CURRENT_DESKTOP": "GNOME",
            "XDG_SESSION_TYPE": "wayland",
            "GSETTINGS_BACKEND": "keyfile",
            "PIPEWIRE_REMOTE": f"/run/user/{os.getuid()}/pipewire-0",
            "DBUS_SYSTEM_BUS_ADDRESS": f"unix:path={self.runtime}/system-bus",
        }
        conf = self.root / "system-bus.conf"
        conf.write_text(_SYSTEM_BUS.format(path=f"{self.runtime}/system-bus"))
        self.run(["dbus-daemon", f"--config-file={conf}", "--nofork", "--nopidfile"])
        session = self.run(["dbus-daemon", "--session", "--nofork", "--nopidfile", "--print-address=1"], stdout=subprocess.PIPE)
        self.address = session.stdout.readline().decode().strip()
        self.env["DBUS_SESSION_BUS_ADDRESS"] = self.address
        self.env["WAYLAND_DISPLAY"] = "gui-tools-test"
        screens = [arg for size in self.monitors for arg in ("--virtual-monitor", size)]
        self.run(["gnome-shell", "--headless", "--wayland", "--no-x11", "--wayland-display=gui-tools-test", *screens], "shell.log")
        flags = Gio.DBusConnectionFlags
        self.bus = Gio.DBusConnection.new_for_address_sync(
            self.address, flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None
        )
        for name in ("Shell", "Mutter.DisplayConfig", "Mutter.RemoteDesktop", "Mutter.ScreenCast"):
            wait_until(lambda: self.owned(f"org.gnome.{name}"), 30, f"gnome-shell to offer {name}")
        if self.extension:
            wait_until(lambda: self.owned("local.GuiTools"), 15, f"our extension to load, see {self.root}/shell.log")
            self.hide_overview()
        return self

    def hide_overview(self):
        """GNOME starts in the Activities overview. Leave it, like a person would."""
        def leave():
            self.call("org.gnome.Shell", "/org/gnome/Shell", "org.freedesktop.DBus.Properties", "Set",
                      GLib.Variant("(ssv)", ("org.gnome.Shell", "OverviewActive", GLib.Variant("b", False))))  # fmt: skip
            return not json.loads(self.extension_call("State"))["overview"]

        wait_until(leave, 15, "the overview to close", every=0.3)

    def stop(self):
        for sig in (signal.SIGTERM, signal.SIGTERM, signal.SIGKILL, signal.SIGKILL):
            pids = self.pids()
            for pid in pids:
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    pass
            if not pids:
                break
            end = time.monotonic() + 2
            while self.pids() and time.monotonic() < end:
                time.sleep(0.05)
        for child in self.children:
            child.wait()
            if child.stdout:
                child.stdout.close()
        for name in ("doc", "gvfs"):  # virtual folders that must be detached before anything is deleted
            if os.path.ismount(self.runtime / name):
                subprocess.run(["fusermount3", "-u", self.runtime / name], check=False, capture_output=True)
        if self.mounts():
            raise AssertionError(f"still mounted, refusing to delete: {self.mounts()}")
        shutil.rmtree(self.root, ignore_errors=True)

    def pids(self):
        """Every process that belongs to this desktop, found by its environment."""
        mark = f"XDG_RUNTIME_DIR={self.runtime}".encode()
        found = []
        for entry in Path("/proc").iterdir():
            if entry.name.isdigit():
                try:
                    if mark in (entry / "environ").read_bytes().split(b"\0"):
                        found.append(int(entry.name))
                except OSError:
                    pass
        return found

    def mounts(self):
        return [line.split()[1] for line in Path("/proc/mounts").read_text().splitlines() if str(self.root) in line]

    # ---- helpers ----

    def run(self, argv, log=None, **kw):
        out = open(self.root / log, "ab") if log else subprocess.DEVNULL
        process = subprocess.Popen(
            [str(a) for a in argv],
            env=self.env,
            cwd=self.env["HOME"],
            stdin=subprocess.DEVNULL,
            stdout=kw.pop("stdout", out),
            stderr=out,
            start_new_session=True,
            **kw,
        )
        if log:
            out.close()
        self.children.append(process)
        return process

    def call(self, dest, path, iface, method, args=None, timeout=8000):
        return self.bus.call_sync(dest, path, iface, method, args, None, 0, timeout, None).unpack()

    def owned(self, name):
        return self.call(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner", GLib.Variant("(s)", (name,))
        )[0]

    def extension_call(self, method, signature=None, *args):
        value = GLib.Variant(signature, args) if signature else None
        result = self.call("local.GuiTools", "/local/GuiTools", "local.GuiTools1", method, value)
        return result[0] if result else None

    def windows(self):
        return json.loads(self.extension_call("Windows"))

    def wait_window(self, part, timeout=20):
        """Wait for a window whose title or app contains the text."""
        return wait_until(
            lambda: next((w for w in self.windows() if part.lower() in f"{w['title']} {w['app']}".lower()), None),
            timeout,
            f"a window called {part!r}",
        )

    def app(self, name, *args):
        """Start one of tests/apps. Returns (process, function that lists the events it has recorded)."""
        record = self.root / f"{name}-{time.monotonic_ns()}.jsonl"
        process = self.run(["python3", HERE / "apps" / f"{name}.py", record, *args], f"{name}.log")

        def events(kind=None):
            lines = record.read_text().splitlines() if record.exists() else []
            return [event for event in map(json.loads, lines) if kind in (None, event["kind"])]

        wait_until(lambda: events("ready"), 15, f"{name} to open, see {self.root}/{name}.log")
        return process, events

    def chrome(self, url, *flags):
        return self.run(
            ["google-chrome", f"--user-data-dir={self.root}/chrome", "--no-first-run", "--no-default-browser-check",
             "--password-store=basic", "--disable-sync", "--window-size=1300,900", *flags, url],
            "chrome.log",
        )  # fmt: skip


class Web:
    """Serves tests/pages and collects whatever the pages report, independent of the code under test."""

    def __init__(self):
        reports = self.reports = []

        class Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kw):
                super().__init__(*args, directory=str(HERE / "pages"), **kw)

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.path == "/report":
                    reports.append(json.loads(body))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def last(self, kind):
        """The newest report of this kind, by when the page sent it: web requests can overtake each other."""
        return max((r for r in self.reports if r["kind"] == kind), key=lambda r: r["sent"], default=None)

    def wait(self, kind, timeout=10):
        return wait_until(lambda: self.last(kind), timeout, f"the page to report {kind!r}, got {self.reports[-5:]}")

    def close(self):
        self.server.shutdown()
        self.server.server_close()


_shared = {}


def shared(**options):
    """One desktop per set of options for the whole test run. Starting one takes a few seconds."""
    key = json.dumps(options, sort_keys=True)
    if key not in _shared:
        _shared[key] = Desktop(**options).start()
        atexit.register(_shared[key].stop)
    return _shared[key]


class DesktopTest(unittest.TestCase):
    """Base class: self.desktop is a running invisible desktop. Apps started in a test are closed after it."""

    options: dict = {}

    @classmethod
    def setUpClass(cls):
        cls.desktop = shared(**cls.options)

    def setUp(self):
        self.addCleanup(self._close_new, set(self.desktop.pids()), len(self.desktop.children))

    def _close_new(self, before, started):
        """Close every app and window the test opened."""
        if not self.desktop.extension:
            return

        def new_windows():
            return [w["pid"] for w in self.desktop.windows() if w["pid"] not in before]

        for pid in {child.pid for child in self.desktop.children[started:]} | set(new_windows()):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        for child in self.desktop.children[started:]:
            child.wait()
        wait_until(lambda: not new_windows(), 10, "test windows to close")
        self.desktop.hide_overview()
