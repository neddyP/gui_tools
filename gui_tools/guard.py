"""The one place that decides whether Claude may go on.

Everything that waits, waits here. So the moment the user touches the mouse, presses Ctrl+Esc,
locks the screen or cancels in Claude Code, whatever is running wakes up and ends.
"""

import threading
import time
from contextlib import contextmanager
from typing import Callable

from .errors import ToolError
from .mcp import Call
from .shell import Missing, Shell


class Interrupted(ToolError):
    """An action was cut short, or not allowed to start, by the user."""


class Stopped(Interrupted):
    def __init__(self, reason: str):
        super().__init__(
            f"The user stopped you ({reason}). Do not retry and do not work around it. Tell them you have stopped. "
            'When they want you to continue, they click the red pill "Claude is stopped" in the top bar. Only they can do that.'
        )


class Paused(Interrupted):
    pass


class Locked(Interrupted):
    def __init__(self):
        super().__init__("The screen is locked, so nothing can be seen or done. Ask the user to unlock it.")


class Cancelled(Interrupted):
    def __init__(self):
        super().__init__("Cancelled.")


class MustLook(ToolError):
    def __init__(self, never_looked: bool):
        why = "you have not looked at the screen yet" if never_looked else (
            "the user used the mouse or keyboard after you last looked, so the screen may have changed"
        )  # fmt: skip
        super().__init__(f"Nothing was done: {why}. Call read_ui or screenshot first, then decide.")


class NoHands(ToolError):
    def __init__(self):
        super().__init__(
            "The gui-tools GNOME extension is not running, so you can look but not touch. "
            "If it was just installed, the user has to log out and back in once. Otherwise they run install.sh in the gui_tools folder."
        )


class Guard:
    quiet_before = 1.0  # how long the user must have been still before Claude moves anything
    quiet_after_takeover = 2.0  # the same, after the user interrupted
    patience = 15.0  # how long to wait for a busy user before giving up

    def __init__(self, shell: Shell, locked: Callable[[], bool]):
        self._shell, self._locked = shell, locked
        self._wake = threading.Condition()
        self._call: Call | None = None
        self._acting = False
        self._stop_reason: str | None = None
        self._touched = False  # the user took over during the current action
        self._takeover = False  # ... and has not been given the extra quiet time yet
        self._looked_at = 0.0
        shell.listen(Stopped=self._on_stopped, Cleared=self._on_cleared, Human=self._on_human)

    # ---- news, arriving on the signal thread ----

    def _on_stopped(self, reason: str):
        self._stop_reason = reason
        self._nudge()

    def _on_cleared(self, _):
        self._stop_reason = None

    def _on_human(self, _device: str):
        self._touched = self._takeover = True
        self._nudge()

    def _nudge(self):
        with self._wake:
            self._wake.notify_all()

    # ---- while something runs ----

    def check(self):
        """Raise if the current action must end now."""
        if self._call and self._call.cancelled:
            raise Cancelled()
        if self._stop_reason:
            raise Stopped(self._stop_reason)
        if self._acting and self._touched:
            raise Paused(
                "Interrupted: the user took the mouse or keyboard, so you let go in the middle of this action. "
                "It may be half done. Wait for them, then look at the screen again before continuing."
            )

    def sleep(self, seconds: float):
        """Wait, but end at once (with an error) when the user steps in."""
        end = time.monotonic() + seconds
        while True:
            self.check()
            left = end - time.monotonic()
            if left <= 0:
                return
            with self._wake:
                self._wake.wait(left)

    @contextmanager
    def during(self, call: Call):
        """Everything inside belongs to this tool call and ends when the call is cancelled."""
        outer, self._call = self._call, call
        call.on_cancel(self._nudge)
        try:
            yield
        finally:
            self._call = outer

    @property
    def current_call(self) -> Call:
        return self._call or Call()

    @contextmanager
    def acting(self):
        """Inside, any touch by the user interrupts."""
        self._acting = True
        try:
            yield
        finally:
            self._acting = False

    # ---- before something starts ----

    def ready_to_look(self):
        """Looking is fine while the user works. It is not fine after a stop."""
        self._touched = False
        try:
            self._refuse_if_stopped(self._shell.state())
        except Missing:
            if self._locked():
                raise Locked() from None

    def ready_to_act(self, needs_look: bool):
        """Wait until the user has been still for a moment, then make sure Claude knows what is on screen."""
        give_up = time.monotonic() + self.patience
        while True:
            state = self._state()
            idle = state["human_idle_ms"] / 1000
            missing = (self.quiet_after_takeover if self._takeover else self.quiet_before) - idle
            if missing <= 0:
                break
            if time.monotonic() > give_up:
                raise Paused(
                    "Nothing was done: the user is using the computer right now. Do not retry in a loop. "
                    "Tell them you are waiting, and continue when they say so."
                )
            self.sleep(min(missing + 0.02, 0.5))
        self._touched = self._takeover = False
        if needs_look and time.monotonic() - idle > self._looked_at:
            raise MustLook(never_looked=self._looked_at == 0)

    def looked(self):
        """Claude has just been told what is on screen. Not if the user touched something in that moment."""
        if not self._touched:
            self._looked_at = time.monotonic()

    def _state(self) -> dict:
        try:
            state = self._shell.state()
        except Missing:
            raise (Locked() if self._locked() else NoHands()) from None
        self._refuse_if_stopped(state)
        return state

    def _refuse_if_stopped(self, state: dict):
        self._stop_reason = state["stopped"]
        if self._stop_reason:
            raise Stopped(self._stop_reason)
