"""Talks to our GNOME extension: windows, clipboard, special characters, launching, and the brakes."""

import json
from dataclasses import dataclass

from .bus import Bus, BusError

NAME, PATH, IFACE = "local.GuiTools", "/local/GuiTools", "local.GuiTools1"


class Missing(Exception):
    """The extension is not answering: not installed, not loaded yet, or switched off by the lock screen."""


class Refused(Exception):
    """The extension said no, and why."""


@dataclass(frozen=True)
class Window:
    id: int
    title: str
    app: str
    app_id: str
    wm_class: str
    pid: int
    kind: str  # "window" or "dialog"
    parent: int | None
    frame: list  # x, y, width, height of what you see, in logical units
    buffer: list  # the same including the invisible shadow around it
    monitor: int
    workspace: int  # -1 means all of them
    focused: bool
    minimized: bool
    maximized: bool
    fullscreen: bool
    x11: bool
    a11y: list  # accessibility address, for apps that publish it


class Shell:
    def __init__(self, bus: Bus):
        self._bus = bus

    def _call(self, method, signature=None, *args, timeout=8.0):
        try:
            answer = self._bus.call(NAME, PATH, IFACE, method, signature, *args, timeout=timeout)
        except BusError as error:
            if error.gone:
                raise Missing() from None
            raise Refused(str(error)) from None
        return answer[0] if answer else None

    def listen(self, **callbacks):
        """listen(Stopped=f, Cleared=g, Human=h): each gets one text."""
        for signal, callback in callbacks.items():
            self._bus.on_signal(None, IFACE, signal, PATH, callback)

    def state(self) -> dict:
        return json.loads(self._call("State"))

    def windows(self) -> list[Window]:
        """Every window, the front one first."""
        return [Window(**window) for window in json.loads(self._call("Windows"))]

    def operate(self, window_id: int, operation: str, **args):
        self._call("WindowOp", "(tss)", window_id, operation, json.dumps(args))

    # ---- control ----

    def begin(self, label: str):
        self._call("Begin", "(s)", label)

    def armed(self):
        self._call("Armed")

    def learn(self, on: bool):
        self._call("Learn", "(b)", on)

    def end(self):
        self._call("End")

    def stop(self, reason: str):
        self._call("Stop", "(s)", reason)

    # ---- text, clipboard, apps ----

    def commit_text(self, text: str) -> bool:
        """Insert text into the focused field. False when nothing there can take it."""
        return self._call("CommitText", "(s)", text)

    def clipboard_types(self) -> list[str]:
        return self._call("ClipboardTypes")

    def clipboard_get(self, mime: str) -> bytes:
        return bytes(self._call("ClipboardGet", "(s)", mime))

    def clipboard_set(self, mime: str, data: bytes):
        self._call("ClipboardSet", "(say)", mime, data)

    def apps(self, query: str) -> list[dict]:
        return json.loads(self._call("Apps", "(s)", query))

    def launch(self, app: str | None = None, uri: str | None = None, new_window=False):
        self._call("Launch", "(s)", json.dumps({"app": app, "uri": uri, "new_window": new_window}), timeout=20)
