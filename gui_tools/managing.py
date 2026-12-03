"""Apps, windows, the clipboard, waiting, and a health check."""

import difflib
import io
import re
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

from PIL import Image

from .bus import BusError
from .errors import ToolError
from .forms import Forms
from .guard import NoHands, Stopped
from .mutter import read_monitors
from .reading import _tidy, _walk
from .shell import Missing, Refused, Window

_TEXT_KINDS = ("text/plain;charset=utf-8", "UTF8_STRING", "text/plain", "STRING")
_LONGEST_CLIP = 20_000


class Managing(Forms):
    # ---- windows ----

    def list_windows(self) -> str:
        with self._in_use():
            self.guard.ready_to_look()
            windows, state = self.windows(), self.shell.state()
            monitors = self.monitors
            lines = ["Monitors (sizes and positions are screenshot pixels):"]
            for m in monitors:
                lines.append(f"  {m.index}{' (primary)' if m.primary else ''}: {m.shot[0]}x{m.shot[1]}")
            lines.append("Windows, front first:" if windows else "No windows are open.")
            lines += [f"  {self._describe_window(w, state)}" for w in windows]
            lines.append(f"Workspace {state['workspace'] + 1} of {state['workspaces']} is showing.")
            lines.append(self.tell_front())
            return "\n".join(lines)

    def _describe_window(self, window: Window, state: dict) -> str:
        monitor = self._monitor_of(window)
        x, y, w, h = window.frame
        left, top = monitor.from_logical(x, y)
        right, bottom = monitor.from_logical(x + w, y + h)
        facts = [f'{self.window_ref(window)} {window.app} "{_tidy(window.title, 100)}" at {left},{top} size {right - left}x{bottom - top}']
        if monitor.index:
            facts.append(f"monitor {monitor.index}")
        if window.workspace not in (-1, state["workspace"]):
            facts.append(f"on workspace {window.workspace + 1}")
        facts += [word for word in ("minimized", "maximized", "fullscreen") if getattr(window, word)]
        if window.kind == "dialog":
            facts.append("dialog")
        if window.focused:
            facts.append("in front")
        return ", ".join(facts)

    def arrange(self, action: str, window: str | None = None, x=None, y=None, width=None, height=None, monitor=0, workspace=None) -> str:
        self.guard.ready_to_look()
        target = self.window(window)
        with self._action(needs_look=False) as act:
            name = f'{self.window_ref(target)} {target.app} "{_tidy(target.title, 60)}"'
            if action == "move":
                self.shell.operate(target.id, "move_resize", **self._new_place(target, x, y, width, height, monitor))
            elif action == "workspace":
                if workspace is None:
                    raise ToolError("Give the workspace number, counting from 1.")
                self.shell.operate(target.id, "workspace", index=workspace - 1)
            else:
                self.shell.operate(target.id, action)

            def now():
                return next((w for w in self.windows() if w.id == target.id), None)

            if action == "close":
                act.did = f"Asked {name} to close"
                if not self._soon(lambda: now() is None, 2):
                    act.notes.append("It is still open. It may be asking whether to save something: look before you decide.")
            else:
                if action == "focus" and not self._soon(lambda: (w := now()) and w.focused, 2):
                    act.notes.append("It did not come to the front.")
                self.guard.sleep(0.35)  # let the animation finish
                after = now()
                act.did = f"{action.capitalize()}: {self._describe_window(after, self.shell.state())}" if after else f"{name} is gone"
        return act.report

    def _new_place(self, window: Window, x, y, width, height, index: int) -> dict:
        monitor = self._monitor(index)
        scale_x, scale_y = monitor.w / monitor.shot[0], monitor.h / monitor.shot[1]
        left, top, w, h = window.frame
        return {
            "x": left if x is None else round(monitor.x + x * scale_x),
            "y": top if y is None else round(monitor.y + y * scale_y),
            "w": w if width is None else round(width * scale_x),
            "h": h if height is None else round(height * scale_y),
        }

    # ---- apps ----

    def open(self, target: str, app: str | None = None, new_window=False) -> str:
        self.guard.ready_to_look()
        uri, chosen, label = self._what_to_open(target.strip(), app)
        with self._action(needs_look=False) as act:
            before = {w.id: w.title for w in act.windows}
            front = next((w for w in act.windows if w.focused), None)
            already = bool(chosen and front and front.app_id == chosen["id"] and not uri and not new_window)
            try:
                self.shell.launch(app=chosen and chosen["id"], uri=uri, new_window=new_window)
            except Refused as refusal:
                raise ToolError(f"{label} could not be opened: {refusal}") from None

            def arrived():
                now = next((w for w in self.windows() if w.focused), None)
                return now and (now.id not in before or not front or now.id != front.id or now.title != before[now.id])

            act.did = f"Opened {label}"
            patience = 6 if chosen and chosen["running"] else 15
            if not already and not self._soon(arrived, patience):
                act.notes.append("It was started, but no new window is in front yet. Use wait_for or list_windows.")
            self.guard.sleep(0.3)
        return act.report

    def _what_to_open(self, target: str, app: str | None) -> tuple[str | None, dict | None, str]:
        """(address to open, app to use, words for the report)."""
        chosen = self._find_app(app) if app else None
        with_app = f" with {chosen['name']}" if chosen else ""
        if re.match(r"[a-z][a-z0-9+.-]*://|mailto:|about:|chrome:", target, re.I):
            return target, chosen, target + with_app
        if target.startswith(("/", "~")):
            path = self._existing(target)
            return path.as_uri(), chosen, f"{path}{with_app}"
        if re.fullmatch(r"(localhost|[\w-]+(\.[\w-]+)+)(:\d+)?(/\S*)?", target) and not target.endswith(".desktop"):
            return f"{'http' if target.startswith('localhost') else 'https'}://{target}", chosen, target + with_app
        if chosen:
            raise ToolError(f'"{target}" is neither a web address nor a full file path, so {chosen["name"]} cannot open it.')
        found = self._find_app(target)
        return None, found, found["name"]

    def _find_app(self, name: str) -> dict:
        apps = self.shell.apps("")
        want = name.lower().removesuffix(".desktop")
        words = want.split()

        def rank(app):
            title, ident = app["name"].lower(), app["id"].lower().removesuffix(".desktop")
            tests = (title == want, ident == want, title.startswith(want), all(w in title for w in words), all(w in ident for w in words))
            return next((place for place, passed in enumerate(tests) if passed), None)

        fitting = sorted((rank(app), len(app["name"]), app["name"], app["id"]) for app in apps if rank(app) is not None)
        if fitting:
            return next(app for app in apps if app["id"] == fitting[0][3])
        close = difflib.get_close_matches(want, [app["name"].lower() for app in apps], 5, 0.4)
        similar = [app["name"] for app in apps if app["name"].lower() in close] or sorted(app["name"] for app in apps)[:25]
        raise ToolError(f'No app called "{name}" is installed. Similar or available: {", ".join(similar)}.')

    # ---- clipboard ----

    def clipboard_read(self) -> tuple[str, Image.Image | None]:
        with self._in_use():
            self.guard.ready_to_look()
            kinds = self.shell.clipboard_types()
            if "text/uri-list" in kinds:
                files = [unquote(urlparse(line).path) for line in self._clip("text/uri-list").split() if line.startswith("file:")]
                if files:
                    return "The clipboard holds these files:\n" + "\n".join(files), None
            for kind in _TEXT_KINDS:
                if kind in kinds:
                    text = self._clip(kind)
                    cut = f"\n... {len(text) - _LONGEST_CLIP} more characters" if len(text) > _LONGEST_CLIP else ""
                    return f"The clipboard holds this text ({len(text)} characters):\n{text[:_LONGEST_CLIP]}{cut}", None
            picture = next((kind for kind in kinds if kind.startswith("image/") and "svg" not in kind), None)
            if picture:
                image = Image.open(io.BytesIO(self.shell.clipboard_get(picture))).convert("RGB")
                return f"The clipboard holds a picture, {image.width}x{image.height}.", image
            return "The clipboard is empty." if not kinds else f"The clipboard holds something that cannot be shown: {', '.join(kinds[:5])}.", None

    def _clip(self, kind: str) -> str:
        return self.shell.clipboard_get(kind).decode("utf-8", "replace")

    def clipboard_write(self, text: str | None = None, image: str | None = None) -> str:
        with self._in_use():
            self.guard.ready_to_look()
            if (text is None) == (image is None):
                raise ToolError("Give either text or an image path to put on the clipboard.")
            if text is not None:
                self.shell.clipboard_set("text/plain;charset=utf-8", text.encode())
                return f"Copied {len(text)} characters to the clipboard."
            out = io.BytesIO()
            Image.open(self._existing(image)).save(out, "PNG")
            self.shell.clipboard_set("image/png", out.getvalue())
            return f"Copied the picture {image} to the clipboard."

    # ---- waiting ----

    def wait_for(self, text: str | None = None, window: str | None = None, gone=False, seconds: float | None = None, timeout: float = 15) -> str:
        with self._in_use():
            self.guard.ready_to_look()
            if seconds is not None:
                self.guard.sleep(seconds)
                return f"Waited {seconds:g} s.\n{self.tell_front()}"
            if not text and not window:
                raise ToolError("Say what to wait for: a text, a window, or a number of seconds.")
            check = (lambda: self._find_text(text, window)) if text else (lambda: self._find_window(window))
            what = f'the text "{text}"' if text else f'a window matching "{window}"'
            started = time.monotonic()
            while True:
                found = check()
                if bool(found) != gone:
                    break
                if time.monotonic() - started > timeout:
                    raise ToolError(f"After {timeout:g} s {what} {'is still there' if gone else 'has not appeared'}. {self.tell_front()}")
                self.guard.sleep(0.3)
            took = f"after {time.monotonic() - started:.1f} s"
            return f"{what[0].upper()}{what[1:]} {'disappeared' if gone else 'appeared'} {took}{': ' + found if found else ''}.\n{self.tell_front()}"

    def _find_window(self, part: str) -> str:
        for window in self.windows():
            if part.lower() in f"{window.title} {window.app}".lower():
                return f'{self.window_ref(window)} {window.app} "{_tidy(window.title, 80)}"'
        return ""

    def _find_text(self, text: str, window: str | None) -> str:
        view, _ = self._view(window)
        if view is None:
            raise ToolError("This app does not share its text, so it cannot be waited for. Wait some seconds and take a screenshot.")
        tree, _ = self.a11y.tree(view.root)
        want = " ".join(text.lower().split())
        return next((f'"{_tidy(node.name, 120)}"' for node in _walk(tree) if want in " ".join(node.name.lower().split())), "")

    # ---- health ----

    def status(self, log: Path) -> str:
        """Works even when nothing else does."""
        lines = []
        try:
            state = self.shell.state()
            lines.append(f"The gui-tools extension is running (version {state['version']}, GNOME {state['shell']}).")
            if state["stopped"]:
                lines.append(str(Stopped(state["stopped"])))
            elif state["active"]:
                lines.append("Claude has the mouse and keyboard." + (" Paused: the user is using them." if state["paused"] else ""))
            else:
                lines.append("Nobody but the user has the mouse and keyboard.")
        except Missing:
            lines.append("The screen is locked." if self._is_locked() else f"PROBLEM: {NoHands()}")
        try:
            for m in read_monitors(self.bus):
                scaled = f", display scaling {m.px_w / m.w:.0%}" if m.px_w != m.w else ""
                lines.append(f"Monitor {m.index}: {m.px_w}x{m.px_h}{scaled}, screenshots are {m.shot[0]}x{m.shot[1]}.")
        except BusError as error:
            lines.append(f"PROBLEM: GNOME's display service does not answer: {error}")
        try:
            on = self.bus.get("org.a11y.Bus", "/org/a11y/bus", "org.a11y.Status", "IsEnabled")
            lines.append("Apps share their buttons and text (accessibility is on)." if on else (
                "PROBLEM: accessibility is off, so browsers do not share their pages. The user runs install.sh and restarts the browser."
            ))  # fmt: skip
        except BusError:
            lines.append("PROBLEM: the accessibility service does not answer. Only screenshots and coordinates will work.")
        lines.append("Brakes: Ctrl+Esc stops, touching the mouse or keyboard pauses. Only a click on the red pill undoes a stop.")
        lines.append(f"Every action is written to {log}")
        return "\n".join(lines)
