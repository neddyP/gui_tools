"""Taking control of the desktop, and giving it back."""

import threading
from contextlib import contextmanager

from PIL import Image

from . import bus as buses
from .bus import BusError
from .errors import ToolError
from .guard import Guard, Locked, NoHands, Stopped
from .mutter import Session, SessionClosed
from .shell import Missing, Refused, Shell

_SAVER = ("org.gnome.ScreenSaver", "/org/gnome/ScreenSaver", "org.gnome.ScreenSaver")
_SESSION_MANAGER = ("org.gnome.SessionManager", "/org/gnome/SessionManager", "org.gnome.SessionManager")
_KEEP_AWAKE = 8  # "do not blank or lock the screen for being idle"


class Control:
    def __init__(self, address: str | None = None, idle_release: float = 20.0, label: str = "Claude"):
        self.bus = buses.connect_session(address)
        self.shell = Shell(self.bus)
        self.guard = Guard(self.shell, self._is_locked)
        self._label, self._idle_release = label, idle_release
        self._busy = threading.RLock()  # one action at a time
        self._session: Session | None = None
        self._awake: int | None = None
        self._timer: threading.Timer | None = None

    def _is_locked(self) -> bool:
        try:
            return self.bus.call(*_SAVER, "GetActive")[0]
        except BusError:
            return False

    # ---- eyes ----

    def look(self, index: int = 0) -> Image.Image:
        """The picture of one monitor. Works without the extension, and while the user is busy."""
        with self._in_use():
            self.guard.ready_to_look()
            frame = self._eyes().frame(index)
            self.guard.looked()
            return frame

    @property
    def monitors(self):
        with self._in_use():
            return self._eyes().monitors

    def _eyes(self) -> Session:
        if self._session is None or not self._session.usable:
            self._release()
            self._session = Session(self.bus, hands=False, on_closed=self._view_closed)
        return self._session

    def _view_closed(self):
        """The picture ended without us. If nothing else explains it, the user clicked GNOME's sharing button."""

        def decide():
            if not self._session_expired_by_itself(view):
                try:
                    self.shell.stop("the sharing button in the top bar")
                except (Missing, Refused):
                    pass

        view = self._session
        threading.Timer(0.3, decide).start()

    def _session_expired_by_itself(self, session: Session | None) -> bool:
        return session is None or session.outdated or self._is_locked()

    # ---- hands ----

    @contextmanager
    def acting(self, needs_look: bool = True):
        """Take control for one action. Gives the session to press keys and move the mouse with."""
        with self._in_use():
            self.guard.ready_to_act(needs_look)
            session = self._hands()
            try:
                with self.guard.acting():
                    yield session
            except SessionClosed:
                self._explain_lost_control()
            finally:
                session.let_go()

    def _hands(self) -> Session:
        if self._session and self._session.hands and self._session.usable:
            return self._session
        self._release()
        try:
            self.shell.begin(self._label)
        except Refused as refusal:
            if "busy" in str(refusal):
                raise ToolError("Another Claude session is using the mouse and keyboard. Wait for it to finish, or ask the user.") from None
            raise Stopped(str(refusal)) from None
        except Missing:
            raise NoHands() from None
        try:
            self._session = Session(self.bus, hands=True)
            self.shell.armed()
            self._introduce_hands(self._session)
        except (SessionClosed, Refused, Missing):
            self._release()
            self._explain_lost_control()
        self._stay_awake(True)
        return self._session

    def _introduce_hands(self, session: Session):
        """Let the extension learn which mouse and keyboard are ours, so it can tell them from the user's.

        GNOME reports them when it gets around to it, which takes longer when it is busy. So this waits for
        both instead of trusting a fixed delay. Otherwise our own hand would look like the user's and pause us.
        """
        self.shell.learn(True)
        for _ in range(10):
            session.warm_up()
            for _ in range(10):
                if self.shell.state()["hands"] >= 2:
                    self.shell.learn(False)
                    return
                self.guard.sleep(0.02)
        self._release()
        raise ToolError("GNOME did not recognise the mouse and keyboard in time. It may be very busy. Try again in a moment.")

    def _explain_lost_control(self):
        """The control session died under us. Say why, if we can find out."""
        self._release()
        self.guard.check()
        try:
            state = self.shell.state()
        except Missing:
            raise (Locked() if self._is_locked() else NoHands()) from None
        if state["stopped"]:
            raise Stopped(state["stopped"])
        raise ToolError("GNOME ended the control session, perhaps because a monitor changed. Look at the screen and try again.")

    def _stay_awake(self, on: bool):
        """Keep the screen from locking in the middle of a long job. Harmless if GNOME's session manager is not there."""
        try:
            if on and self._awake is None:
                self._awake = self.bus.call(*_SESSION_MANAGER, "Inhibit", "(susu)", "gui_tools", 0, "Claude is working", _KEEP_AWAKE)[0]
            elif not on and self._awake is not None:
                cookie, self._awake = self._awake, None
                self.bus.call(*_SESSION_MANAGER, "Uninhibit", "(u)", cookie)
        except BusError:
            self._awake = None

    # ---- giving back ----

    @contextmanager
    def _in_use(self):
        """Hold the one-at-a-time lock. When nothing has happened for a while afterwards, control is given back."""
        with self._busy:
            if self._timer:
                self._timer.cancel()
            try:
                yield
            finally:
                self._timer = threading.Timer(self._idle_release, self._release_if_idle)
                self._timer.daemon = True
                self._timer.start()

    def _release_if_idle(self):
        if self._busy.acquire(blocking=False):
            try:
                self._release()
            finally:
                self._busy.release()

    def _release(self):
        session, self._session = self._session, None
        if session is None:
            return
        if session.hands:
            try:
                self.shell.end()  # first, so the extension knows the session did not end by itself
            except (Missing, Refused):
                pass
        session.close()
        self._stay_awake(False)

    def close(self):
        with self._busy:
            if self._timer:
                self._timer.cancel()
            self._release()
        self.bus.close()
