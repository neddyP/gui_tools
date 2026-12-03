"""GNOME's own remote-control and screen-capture services (its window manager is called Mutter).

One Session is both: a live picture of every monitor, and a mouse and keyboard.
"""

import threading
import time
from typing import Callable

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import GLib, Gst, GstVideo  # noqa: E402
from PIL import Image  # noqa: E402

from .bus import Bus, BusError
from .screen import Monitor

_REMOTE, _REMOTE_PATH = "org.gnome.Mutter.RemoteDesktop", "/org/gnome/Mutter/RemoteDesktop"
_CAST, _CAST_PATH = "org.gnome.Mutter.ScreenCast", "/org/gnome/Mutter/ScreenCast"
_DISPLAY, _DISPLAY_PATH = "org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig"

BUTTONS = {"left": 272, "right": 273, "middle": 274, "back": 275, "forward": 276}
_HIDDEN_CURSOR = GLib.Variant("u", 0)
WARM_UP = 0.06  # seconds apps get to notice the new mouse
_NO_KEY = 240  # a key code that no keyboard layout uses
_CORNER = 80  # real pixels around the top left corner, where GNOME has invisible walls
_PIXELS = {"BGRx": "BGRX", "BGRA": "BGRX", "RGBx": "RGBX", "RGBA": "RGBX"}


class SessionClosed(Exception):
    """GNOME ended the session: the user stopped it, the screen locked, or the monitors changed."""


class _LivePicture:
    """Receives one monitor as video and keeps the newest frame. GNOME sends a frame only when something changes."""

    def __init__(self, node: int):
        Gst.init(None)
        formats = ",".join(_PIXELS)
        self._pipeline = Gst.parse_launch(
            f"pipewiresrc path={node} always-copy=true ! video/x-raw,format=(string){{{formats}}},max-framerate=30/1 "
            "! appsink name=sink max-buffers=1 drop=true sync=false enable-last-sample=true"
        )
        self._sink = self._pipeline.get_by_name("sink")
        self.changed_at = 0.0
        self._arrived = threading.Event()
        self._sink.get_static_pad("sink").add_probe(Gst.PadProbeType.BUFFER, self._on_frame)
        self._pipeline.set_state(Gst.State.PLAYING)

    def _on_frame(self, _pad, _info):
        self.changed_at = time.monotonic()
        self._arrived.set()
        return Gst.PadProbeReturn.OK

    def newest(self) -> Image.Image:
        if not self._arrived.wait(5):
            raise SessionClosed("GNOME sent no picture within 5 seconds")
        while (sample := self._sink.get_property("last-sample")) is None:
            time.sleep(0.002)  # the frame has passed the probe but not yet reached the sink
        info = GstVideo.VideoInfo.new_from_caps(sample.get_caps())
        buffer = sample.get_buffer()
        layout = GstVideo.buffer_get_video_meta(buffer)
        stride = layout.stride[0] if layout else info.stride[0]
        ok, mapped = buffer.map(Gst.MapFlags.READ)
        if not ok:
            raise SessionClosed("the picture could not be read")
        try:
            pixels = bytes(mapped.data)
        finally:
            buffer.unmap(mapped)
        order = _PIXELS[sample.get_caps().get_structure(0).get_string("format")]
        return Image.frombuffer("RGB", (info.width, info.height), pixels, "raw", order, stride, 1)

    def close(self):
        self._pipeline.set_state(Gst.State.NULL)


def read_monitors(bus: Bus) -> list[Monitor]:
    """The monitors as GNOME has them arranged. Number 0 is the primary one."""
    _, physical, logical, properties = bus.call(_DISPLAY, _DISPLAY_PATH, _DISPLAY, "GetCurrentState")
    modes = {spec[0]: next((m for m in available if m[6].get("is-current")), None) for spec, available, _ in physical}
    counts_real_pixels = properties.get("layout-mode", 1) == 2
    found = []
    for x, y, scale, transform, primary, specs, _ in logical:
        connector = specs[0][0]
        px_w, px_h = modes[connector][1:3]
        if transform % 2:  # turned by 90 or 270 degrees
            px_w, px_h = px_h, px_w
        scale = 1 if counts_real_pixels else scale
        found.append((not primary, x, y, connector, round(px_w / scale), round(px_h / scale), px_w, px_h))
    return [
        Monitor(index, connector, x, y, w, h, px_w, px_h, not secondary)
        for index, (secondary, x, y, connector, w, h, px_w, px_h) in enumerate(sorted(found))
    ]


class Session:
    """hands=False only looks. GNOME then creates no mouse or keyboard at all."""

    def __init__(self, bus: Bus, hands: bool = True, on_closed: Callable[[], None] | None = None):
        self._bus, self.hands, self._on_closed = bus, hands, on_closed
        self.outdated = False  # a monitor was added, removed or rescaled since
        self._closed = False
        self._signals = []
        self._pictures: list[_LivePicture] = []
        self._held: list[tuple[str, int]] = []
        self._free_on = None  # the monitor the pointer is on, when nothing can be holding it there
        self.monitors = read_monitors(bus)
        try:
            self._open()
        except BusError as error:
            self.close()
            raise SessionClosed(f"GNOME refused a control session: {error}") from None

    def _open(self):
        link = {}
        if self.hands:
            self._service = _REMOTE
            self._path = self._bus.call(_REMOTE, _REMOTE_PATH, _REMOTE, "CreateSession")[0]
            session_id = self._bus.get(_REMOTE, self._path, _REMOTE + ".Session", "SessionId")
            link = {"remote-desktop-session-id": GLib.Variant("s", session_id)}
        cast = self._bus.call(_CAST, _CAST_PATH, _CAST, "CreateSession", "(a{sv})", link)[0]
        if not self.hands:
            self._service, self._path = _CAST, cast
        nodes, ready = {}, threading.Event()
        self._streams = []
        for monitor in self.monitors:
            wanted = {"cursor-mode": _HIDDEN_CURSOR}
            stream = self._bus.call(_CAST, cast, _CAST + ".Session", "RecordMonitor", "(sa{sv})", monitor.connector, wanted)[0]

            def added(node, stream=stream):
                nodes[stream] = node
                if len(nodes) == len(self.monitors):
                    ready.set()

            self._signals.append(self._bus.on_signal(_CAST, _CAST + ".Stream", "PipeWireStreamAdded", stream, added))
            self._streams.append(stream)
        self._signals.append(self._bus.on_signal(self._service, self._service + ".Session", "Closed", self._path, self._was_closed))
        self._signals.append(self._bus.on_signal(_DISPLAY, _DISPLAY, "MonitorsChanged", _DISPLAY_PATH, self._monitors_changed))
        self._send("Start")
        if not ready.wait(5):
            raise SessionClosed("GNOME did not start the screen picture")
        self._pictures = [_LivePicture(nodes[stream]) for stream in self._streams]

    # ---- seeing ----

    def frame(self, index: int) -> Image.Image:
        """What monitor number index shows right now, in real pixels, without the mouse pointer."""
        if self._closed:
            raise SessionClosed("the control session has ended")
        return self._pictures[index].newest()

    def quiet(self, still: float, limit: float, sleep: Callable[[float], None]) -> bool:
        """Wait until nothing on screen has changed for `still` seconds. False if `limit` passed first."""
        end = time.monotonic() + limit
        while True:
            now = time.monotonic()
            left = still - (now - max(picture.changed_at for picture in self._pictures))
            if left <= 0:
                return True
            if now >= end:
                return False
            sleep(min(left, end - now))

    # ---- acting ----

    def _send(self, method, signature=None, *args):
        if self._closed:
            raise SessionClosed("the control session has ended")
        try:
            return self._bus.call(self._service, self._path, self._service + ".Session", method, signature, *args)
        except BusError as error:
            if error.gone:
                self._was_closed()
                raise SessionClosed("the control session has ended") from None
            raise

    def move(self, monitor: Monitor, x: float, y: float):
        """Put the pointer on a real pixel of a monitor."""
        stream = self._streams[monitor.index]
        if self._free_on != monitor.index:
            # A jump out of the top left corner pushes against the wall of GNOME's "hot corner", which holds the
            # pointer and opens the Activities overview. A small step down first gets past it unnoticed.
            self._send("NotifyPointerMotionRelative", "(dd)", 0.0, float(_CORNER + 10))
        self._send("NotifyPointerMotionAbsolute", "(sdd)", stream, float(x), float(y))
        self._free_on = None if x < _CORNER and y < _CORNER else monitor.index

    def forget_pointer(self):
        """Someone else moved the mouse, so it could be anywhere."""
        self._free_on = None

    def button(self, name: str, down: bool):
        self._hold("button", BUTTONS[name], down)
        self._send("NotifyPointerButton", "(ib)", BUTTONS[name], down)

    def key(self, keysym: int, down: bool):
        self._hold("key", keysym, down)
        self._send("NotifyKeyboardKeysym", "(ub)", keysym, down)

    def wheel(self, right: int, down: int):
        """Turn the wheel. One step is one click of a real wheel, negative is left or up."""
        for axis, steps in ((0, down), (1, right)):
            if steps:
                self._send("NotifyPointerAxisDiscrete", "(ui)", axis, steps)

    def warm_up(self):
        """Use mouse and keyboard without any effect.

        Apps need a moment to notice a new mouse or they miss its first click, and our extension
        needs to see which devices are ours. Twice, because GNOME only reports a device
        when it differs from the one used before it.
        """
        for _ in range(2):
            self._send("NotifyPointerMotionRelative", "(dd)", 0.0, 0.0)
            self._send("NotifyKeyboardKeycode", "(ub)", _NO_KEY, True)
            self._send("NotifyKeyboardKeycode", "(ub)", _NO_KEY, False)
        time.sleep(WARM_UP)

    @property
    def caps_lock(self) -> bool:
        return self._bus.get(_REMOTE, self._path, _REMOTE + ".Session", "CapsLockState")

    def _hold(self, kind, code, down):
        if down:
            self._held.append((kind, code))
        elif (kind, code) in self._held:
            self._held.remove((kind, code))

    def let_go(self):
        """Release every key and button that is still down. Used when an action is cut short."""
        for kind, code in reversed(self._held):
            method, signature = ("NotifyPointerButton", "(ib)") if kind == "button" else ("NotifyKeyboardKeysym", "(ub)")
            try:
                self._send(method, signature, code, False)
            except SessionClosed:
                break  # GNOME lets go of everything itself when a session ends
        self._held.clear()

    # ---- ending ----

    @property
    def usable(self) -> bool:
        return not self._closed and not self.outdated

    def _monitors_changed(self):
        self.outdated = True

    def _was_closed(self, *_):
        if not self._closed:
            self._closed = True
            if self._on_closed:
                self._on_closed()

    def close(self):
        """End the session. Safe to call more than once."""
        if not self._closed and hasattr(self, "_path"):
            self._closed = True
            try:
                self._bus.call(self._service, self._path, self._service + ".Session", "Stop")
            except BusError:
                pass
        self._closed = True
        for signal in self._signals:
            self._bus.off(signal)
        self._signals.clear()
        for picture in self._pictures:
            picture.close()
        self._pictures.clear()
