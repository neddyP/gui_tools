"""Using the mouse and keyboard, and reporting what came of it.

Every action ends with a report: what was hit, what changed, what is in front now.
A miss that looks like a success is the worst thing that can happen here.
"""

import re
import time
from contextlib import contextmanager

from . import a11y, keys
from .errors import ToolError
from .mutter import Session, SessionClosed
from .reading import Element, Reading, _tidy, _View, _walk
from .screen import Monitor, changed
from .shell import Missing, Window

Spot = tuple[int, int]

_TYPABLE = ("entry", "password", "text area", "spin button", "combo box", "terminal", "date field")
_TERMINALS = ("ptyxis", "terminal", "console", "kgx", "kitty", "alacritty", "foot", "wezterm", "ghostty", "xterm")
_KEY_STEP = 0.012  # between the parts of a key combination
_AFTER_COMBO = 0.04  # a key pressed sooner after Ctrl is released is read as Ctrl+key
_LOAD_LIMIT = 10.0
_HOT_CORNER = 80  # pixels


class FrontChanged(ToolError):
    """Something else is in front, or has the focus, than Claude was last told."""


class _Act:
    """One action from start to report."""

    def __init__(self, hands: Session, windows: list[Window]):
        self.hands = hands
        self.did = ""
        self.notes: list[str] = []
        self.windows = windows
        self.pictures = [hands.frame(m.index) for m in hands.monitors]
        self.report = ""


class Acting(Reading):
    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self._told_front: int | str | None = None  # the window Claude believes is in front
        self._told_focus: a11y.Key | None = None  # ... and the element it believes has the focus

    # ---- what Claude has been told ----

    def look(self, index: int = 0):
        frame = super().look(index)
        self.tell_front()
        return frame

    def read_ui(self, *args, **kw) -> str:
        text = super().read_ui(*args, **kw)
        self.tell_front()
        return text

    def tell_front(self) -> str:
        """One line about what is in front and where typing would go. Remembers that Claude now knows it."""
        try:
            self._told_front, where = self._front()
        except Missing:
            return ""
        focus = self._focus_or_none()
        self._told_focus = focus and focus.node.key
        self.guard.looked()
        return f"In front: {where}." + (f" Focus: {self._short(focus)}." if focus else "")

    def _front(self) -> tuple[int | str | None, str]:
        """What is on top, as an id to compare and as words."""
        state = self.shell.state()
        if state["overview"]:
            return "overview", "GNOME's Activities overview, on top of all windows (Escape closes it)"
        if state["modal"]:
            return "dialog", "a GNOME system dialog, on top of all windows"
        window = next((w for w in self.shell.windows() if w.focused), None)
        if window is None:
            return None, "no window"
        return window.id, f'{self.window_ref(window)} {window.app} "{_tidy(window.title, 100)}"'

    def _focus_or_none(self) -> Element | None:
        try:
            return self.focused()
        except ToolError:
            return None

    @staticmethod
    def _short(element: Element) -> str:
        """An element without its position, for sentences."""
        return re.sub(r" \(\d+,\d+\)$", "", str(element))

    def _refuse_if_surprised(self, typing: bool):
        """Coordinates and bare typing rely on what Claude last saw. If that is out of date, do nothing."""
        front, where = self._front()
        if front != self._told_front:
            raise FrontChanged(f"Nothing was done: {where} is in front now, not what you last saw. Look at the screen first (screenshot or read_ui).")
        if typing:
            focus = self._focus_or_none()
            if self._told_focus and (focus and focus.node.key) != self._told_focus:
                where = self._short(focus) if focus else "nothing"
                raise FrontChanged(f"Nothing was typed: the focus is now on {where}, not where it last was. Look at the screen first (screenshot or read_ui).")

    # ---- the frame around every action ----

    @contextmanager
    def _action(self, trusts_memory=False, typing=False, needs_look=True):
        with self._in_use():
            with self.acting(needs_look) as hands:
                act = _Act(hands, self.windows())
                if trusts_memory:
                    self._refuse_if_surprised(typing)
                yield act
            self._finish(act)

    def _finish(self, act: _Act):
        """Wait until the screen has settled, then say what happened."""
        try:
            self.guard.sleep(0.07)
            act.hands.quiet(0.15, 1.5, self.guard.sleep)
            if self._wait_until_loaded():
                act.hands.quiet(0.15, 1.0, self.guard.sleep)
            areas = [changed(before, act.hands.frame(m.index), m) for before, m in zip(act.pictures, act.hands.monitors)]
        except SessionClosed:
            areas = []
        lines = [act.did + ".", *act.notes]
        after = self.windows()
        known = {w.id: w for w in act.windows}
        for window in after:
            if window.id not in known:
                lines.append(f'Opened: {self.window_ref(window)} {window.kind} "{_tidy(window.title, 80)}" ({window.app}).')
            elif window.focused and window.title != known[window.id].title:
                lines.append(f'Its title is now "{_tidy(window.title, 100)}".')
        for window in act.windows:
            if window.id not in {w.id for w in after}:
                lines.append(f'Closed: {self.window_ref(window)} "{_tidy(window.title, 80)}".')
        if not any(areas) and len(lines) == 1 + len(act.notes):
            lines.append("Nothing on screen changed.")
        for index, area in enumerate(areas):
            if area:
                lines.append(f"Screen changed in {area[0]},{area[1]} to {area[2]},{area[3]}" + (f" on monitor {index}." if index else "."))
        lines.append(self.tell_front())
        act.report = "\n".join(line for line in lines if line)

    def _wait_until_loaded(self) -> bool:
        """If a browser is in front and busy with a page, wait for it. True if there was something to wait for."""
        front = next((w for w in self.windows() if w.focused), None)
        if front is None:
            return False
        try:
            view = self._view_of(front.id)
        except ToolError:
            return False
        if view is None or not self.loading(view):
            return False
        end = time.monotonic() + _LOAD_LIMIT
        while time.monotonic() < end:
            self.guard.sleep(0.15)
            if not self.loading(view):
                return True
        return True

    # ---- aiming ----

    def _monitor(self, index: int) -> Monitor:
        monitors = self.monitors
        if index >= len(monitors):
            raise ToolError(f"There is no monitor {index}. Monitors: 0 to {len(monitors) - 1}.")
        return monitors[index]

    def _bring_to_front(self, window_id: int | None):
        if window_id is None or any(w.id == window_id and w.focused for w in self.windows()):
            return
        self.shell.operate(window_id, "focus")
        end = time.monotonic() + 2
        while not any(w.id == window_id and w.focused for w in self.windows()):
            if time.monotonic() > end:
                raise ToolError("That window did not come to the front. Another window may be blocking it. Take a screenshot.")
            self.guard.sleep(0.03)
        self.guard.sleep(0.2)  # let the window finish sliding in

    def _ready(self, ref: str) -> tuple[Element, _View]:
        """Bring an element into reach: its window in front, the element scrolled into view."""
        element = self.element(ref)
        if "disabled" in element.flags:
            raise ToolError(f"{self._short(element)} is disabled, so it cannot be used right now.")
        window_id = self._known[ref][1]
        self._bring_to_front(window_id)
        view = self._view_of(window_id)
        element = self.element(ref)
        if element.point is None or "offscreen" in element.flags:
            x, y, w, h = self.a11y.boxes([view.root])[0] or (0, 0, 800, 600)
            self.a11y.scroll_into_view(element.node.key, x + w // 4, y + h // 2)
            self.guard.sleep(0.25)
            element = self.element(ref)
            if element.point is None or "offscreen" in element.flags:
                raise ToolError(f"{self._short(element)} could not be scrolled into view. It may be inside a closed menu or tab. Take a screenshot.")
        return element, view

    def _clear_spot(self, element: Element, view: _View) -> Spot:
        """A place where a click really hits the element, or an error that names what is in the way."""
        if not view.exact or view.window is None or element.box is None:
            return element.point
        key = element.node.key
        left, top, right, bottom = element.box
        inset_x, inset_y = min(12, (right - left) // 4), min(10, (bottom - top) // 2)
        parents = self.a11y.ancestors(key)
        rough, cover = None, None
        for spot in (element.point, (left + inset_x, top + inset_y), (right - inset_x, bottom - inset_y)):
            lx, ly = view.monitor.to_logical(*spot)
            hit = self.a11y.under_point(view.root, int(lx - view.origin[0]), int(ly - view.origin[1]))
            if hit is None or hit == key:
                return spot
            above = self.a11y.ancestors(hit)
            if key in above:
                return spot
            meeting = next((parent for parent in above if parent in parents), None)
            # A hit on its container is a rough answer. A hit on a close neighbour is usually its own label.
            if hit in parents or (meeting and parents.index(meeting) <= 1 and self.a11y.load([meeting])[0].role != a11y.WEB_PAGE):
                rough = rough or spot
            else:
                cover = cover or [hit, *above[: above.index(meeting) if meeting else 3]]
        if rough:
            return rough
        raise ToolError(
            f"{self._short(element)} is covered by {self._describe_cover(cover)}. Deal with that first (close it, accept it, or scroll), then try again."
        )

    def _describe_cover(self, chain: list[a11y.Key]) -> str:
        nodes = self.a11y.load(chain)
        named = [n for n in nodes if n.name.strip()]
        best = next((n for n in named if n.role in (2, 16, 110)), named[-1] if named else nodes[0] if nodes else None)
        if best is None:
            return "something else"
        return f'{"dialog" if best.role == 16 else "another element"} "{_tidy(best.name, 80)}"' if best.name.strip() else "an unnamed element"

    def _what_is_at(self, monitor: Monitor, spot: Spot) -> str:
        """What a click at this spot would hit, as far as the app tells."""
        lx, ly = monitor.to_logical(*spot)
        state = self.shell.state()
        for window in self.windows():
            x, y, w, h = window.frame
            if window.minimized or window.workspace not in (-1, state["workspace"]) or not (x <= lx < x + w and y <= ly < y + h):
                continue
            place = f'in {self.window_ref(window)} {window.app}'
            view = self._view_of(window.id)
            if view is None or not view.exact:
                return place
            hit = self.a11y.under_point(view.root, int(lx - view.origin[0]), int(ly - view.origin[1]))
            if hit:
                chain = self.a11y.load([hit, *self.a11y.ancestors(hit)[:6]])
                usable = [e for e in self._elements(view, chain) if e.usable]
                if usable:
                    return f"on {self._short(usable[0])} {place}"
            return place
        return "on the desktop or GNOME's own bar"

    # ---- moving ----

    def _glide(self, hands: Session, monitor: Monitor, spot: Spot):
        """Move like a hand does. Menus and drag areas react to the way there, not just the arrival."""
        x, y = spot
        monitor.check(x, y)
        px, py = self.shell.state()["pointer"][:2]
        sx, sy = monitor.from_logical(px, py) if monitor.contains(px, py) else (x, y)
        if sx < _HOT_CORNER and sy < _HOT_CORNER:  # leaving slowly from there opens the Activities overview
            sx, sy = monitor.shot[0] // 2, monitor.shot[1] // 2
        for step in range(1, 9):
            t = step / 8
            t = t * t * (3 - 2 * t)
            hands.move(monitor, *monitor.to_stream(sx + (x - sx) * t, sy + (y - sy) * t))
            self.guard.sleep(0.006)
        for _ in range(3):
            want, have = monitor.to_logical(x, y), self.shell.state()["pointer"]
            if max(abs(want[0] - have[0]), abs(want[1] - have[1])) <= 2:
                return
            hands.forget_pointer()
            hands.move(monitor, *monitor.to_stream(x, y))
            self.guard.sleep(0.02)
        raise ToolError("The mouse pointer did not reach that spot. Take a screenshot to see what is going on.")

    def _hold(self, hands: Session, held: tuple, down: bool):
        for key in held if down else reversed(held):
            hands.key(key, down)
            self.guard.sleep(_KEY_STEP)

    def _resolve(self, act: _Act, ref: str | None, at, monitor: int) -> tuple[Monitor, Spot, str]:
        """A ref or a position, as (monitor, spot, words for the report)."""
        if ref:
            element, view = self._ready(ref)
            return view.monitor, self._clear_spot(element, view), self._short(element)
        screen = self._monitor(monitor)
        screen.check(*at)
        return screen, tuple(at), self._what_is_at(screen, tuple(at))

    # ---- mouse actions ----

    def click(self, ref: str | None = None, at: Spot | None = None, button="left", count=1, modifiers="", monitor=0) -> str:
        held = keys.modifiers(modifiers)
        with self._action(trusts_memory=not ref) as act:
            plain = (button, count, held) == ("left", 1, ())
            if not (ref and plain and self._press_if_better(act, ref)):
                screen, spot, what = self._resolve(act, ref, at, monitor)
                self._glide(act.hands, screen, spot)
                self._hold(act.hands, held, True)
                for _ in range(count):
                    act.hands.button(button, True)
                    self.guard.sleep(0.03)
                    act.hands.button(button, False)
                    self.guard.sleep(0.04)
                self._hold(act.hands, held, False)
                verb = {1: "Clicked", 2: "Double-clicked", 3: "Triple-clicked"}[count] + ("" if button == "left" else f" ({button} button)")
                act.did = f"{verb}{' with ' + modifiers if held else ''} {what} at ({spot[0]},{spot[1]})"
        return act.report

    def _press_if_better(self, act: _Act, ref: str) -> bool:
        """GTK reports positions a few pixels off, but its own "press" never misses."""
        element, view = self._ready(ref)
        if view.exact or not self.press(element):
            return False
        act.did = f"Pressed {self._short(element)}"
        return True

    def hover(self, ref: str | None = None, at: Spot | None = None, monitor=0) -> str:
        with self._action(trusts_memory=not ref) as act:
            screen, spot, what = self._resolve(act, ref, at, monitor)
            self._glide(act.hands, screen, spot)
            self.guard.sleep(0.15)
            act.did = f"Moved the pointer to {what} at ({spot[0]},{spot[1]})"
        return act.report

    def drag(self, start: str | Spot, end: str | Spot, modifiers="", monitor=0, seconds=0.5) -> str:
        held = keys.modifiers(modifiers)

        def resolve(act, place):
            return self._resolve(act, place, None, monitor) if isinstance(place, str) else self._resolve(act, None, place, monitor)

        with self._action(trusts_memory=not isinstance(start, str)) as act:
            screen, (x0, y0), from_what = resolve(act, start)
            target, (x1, y1), to_what = resolve(act, end)
            if target != screen:
                raise ToolError("Dragging from one monitor to another is not supported. Use the window tool to move windows.")
            self._glide(act.hands, screen, (x0, y0))
            self._hold(act.hands, held, True)
            act.hands.button("left", True)
            self.guard.sleep(0.1)
            steps = max(15, round(seconds * 60))
            for step in range(1, steps + 1):
                t = step / steps
                act.hands.move(screen, *screen.to_stream(x0 + (x1 - x0) * t, y0 + (y1 - y0) * t))
                self.guard.sleep(seconds / steps)
            self.guard.sleep(0.15)
            act.hands.button("left", False)
            self._hold(act.hands, held, False)
            act.did = f"Dragged from {from_what} at ({x0},{y0}) to {to_what} at ({x1},{y1})"
        return act.report

    def scroll(self, direction: str, amount=5, ref: str | None = None, at: Spot | None = None, modifiers="", monitor=0) -> str:
        right, down = {"down": (0, 1), "up": (0, -1), "right": (1, 0), "left": (-1, 0)}[direction]
        held = keys.modifiers(modifiers)
        with self._action(trusts_memory=not ref) as act:
            if not ref and not at:
                window = self.window()
                screen = self._monitor_of(window)
                x, y, w, h = window.frame
                monitor, at = screen.index, screen.from_logical(x + w / 2, y + h / 2)
            screen, spot, what = self._resolve(act, ref, at, monitor)
            self._glide(act.hands, screen, spot)
            self._hold(act.hands, held, True)
            for _ in range(amount):
                act.hands.wheel(right, down)
                self.guard.sleep(0.02)
            self._hold(act.hands, held, False)
            act.did = f"Scrolled {direction} {amount} steps {what} at ({spot[0]},{spot[1]})"
        return act.report

    # ---- keyboard actions ----

    def _tap(self, hands: Session, key: int):
        hands.key(key, True)
        hands.key(key, False)

    def _chord(self, hands: Session, chord: keys.Chord, hold=0.02):
        self._hold(hands, chord.mods, True)
        hands.key(chord.key, True)
        self.guard.sleep(hold)
        hands.key(chord.key, False)
        self.guard.sleep(_KEY_STEP)
        self._hold(hands, chord.mods, False)
        self.guard.sleep(_AFTER_COMBO if chord.mods else 0.01)

    def press_key(self, text: str, repeat=1, hold=0.0) -> str:
        chords = keys.parse(text)
        if any(chord == keys.Chord((keys.CTRL,), 0xFF1B) for chord in chords):
            raise ToolError("Ctrl+Escape is the user's emergency stop. You cannot press it.")
        with self._action(trusts_memory=True, typing=True) as act:
            for _ in range(repeat):
                for chord in chords:
                    self._chord(act.hands, chord, max(hold, 0.02))
            act.did = f"Pressed {text}" + (f" {repeat} times" if repeat > 1 else "") + (f" for {hold:g} s" if hold else "")
        return act.report

    def type_text(self, text: str, ref: str | None = None, clear=False, submit=False, paste=False) -> str:
        with self._action(trusts_memory=not ref, typing=True) as act:
            field = self._focus_field(act.hands, ref) if ref else self._focus_or_none()
            if field and not ref and not self._takes_text(field):
                raise ToolError(f"Nothing was typed: the focus is on {self._short(field)}, which is not a text field. Pass the ref of the field, or click it first.")
            before = self._field_text(field)
            self._enter(act.hands, text, clear, paste)
            shown, problem = self._compare(field, before, text, clear)
            if problem and ref:  # letters got lost. Start the field over, slower
                self._enter(act.hands, (before or "") + text if not clear else text, True, paste, slow=True)
                shown, problem = self._compare(field, None, (before or "") + text if not clear else text, True)
            if submit:
                self.guard.sleep(0.05)
                self._chord(act.hands, keys.Chord((), keys.RETURN))
            where = f'{field.role} "{field.name}"' if field else f"{self.window().app} (no field could be identified)"
            act.did = f"Typed {len(text)} characters into {where}" + (" and pressed Return" if submit else "")
            if shown is not None:
                act.notes.append(f'WARNING: it now contains "{_tidy(shown, 300)}", which is not what was typed. Check before going on.' if problem
                                 else f'It now contains "{_tidy(shown, 300)}".')  # fmt: skip
        return act.report

    @staticmethod
    def _takes_text(element: Element) -> bool:
        return element.role in _TYPABLE or element.node.has(a11y.EDITABLE)

    def _focus_field(self, hands: Session, ref: str) -> Element:
        """Put the cursor into a field and make sure it stays there."""
        element, view = self._ready(ref)
        if not self._takes_text(element):
            raise ToolError(f"{self._short(element)} is not a text field. Use click for it.")
        key = element.node.key
        if not element.node.has(a11y.FOCUSED) or view.exact:
            if view.exact or not self.a11y.focus(key):
                screen, spot = view.monitor, self._clear_spot(element, view)
                self._glide(hands, screen, spot)
                hands.button("left", True)
                self.guard.sleep(0.03)
                hands.button("left", False)
        steady, end = 0, time.monotonic() + 3
        while steady < 4:  # some pages take the focus away again and give it back later
            nodes = self.a11y.load([key])
            steady = steady + 1 if nodes and nodes[0].has(a11y.FOCUSED) else 0
            if time.monotonic() > end:
                if nodes and not steady and self.a11y.focus(key):
                    self.guard.sleep(0.1)
                    if self.a11y.load([key])[0].has(a11y.FOCUSED):
                        break
                raise ToolError(f"{self._short(element)} did not take the cursor, so nothing was typed. Take a screenshot.")
            self.guard.sleep(0.03)
        return element

    def _enter(self, hands: Session, text: str, clear: bool, paste: bool, slow=False):
        if clear:
            self._chord(hands, keys.Chord((keys.CTRL,), ord("a")))
            if not text:
                self._chord(hands, keys.Chord((), keys.DELETE))
        shouting = hands.caps_lock
        if shouting:
            self._chord(hands, keys.Chord((), keys.CAPS_LOCK))
        try:
            if paste:
                self._paste(hands, text)
                return
            pace = 0.012 if slow else 0.002 if len(text) < 500 else 0
            for kind, value in keys.steps(text):
                if kind == "keys":
                    for ch in value:
                        self._tap(hands, ord(ch))
                        self.guard.sleep(pace)
                    self.guard.sleep(0.03)
                elif kind == "insert":
                    self.guard.sleep(0.05)
                    if not self.shell.commit_text(value):
                        self._paste(hands, value)
                    self.guard.sleep(0.05)
                else:
                    self._chord(hands, keys.Chord((), value))
                    self.guard.sleep(0.02)
        finally:
            if shouting and hands.usable:
                self._tap(hands, keys.CAPS_LOCK)

    def _paste(self, hands: Session, text: str):
        """Insert through the clipboard, then put back what the user had copied."""
        saved = self._save_clipboard()
        self.shell.clipboard_set("text/plain;charset=utf-8", text.encode())
        self.guard.sleep(0.08)
        app = self.window()
        in_terminal = any(name in f"{app.wm_class} {app.app}".lower() for name in _TERMINALS)
        self._chord(hands, keys.Chord((keys.CTRL, keys.SHIFT) if in_terminal else (keys.CTRL,), ord("v")))
        self.guard.sleep(0.3)  # the app fetches the text after the key press
        if saved:
            self.shell.clipboard_set(*saved)

    def _save_clipboard(self) -> tuple[str, bytes] | None:
        kinds = self.shell.clipboard_types()
        for mime in ("text/plain;charset=utf-8", "UTF8_STRING", "text/plain", "image/png"):
            if mime in kinds:
                try:
                    data = self.shell.clipboard_get(mime)
                except Exception:
                    return None
                return ("image/png" if mime == "image/png" else "text/plain;charset=utf-8", data)
        return None

    # ---- reading back what was typed ----

    def _field_text(self, field: Element | None) -> str | None:
        """What a field contains now. None when it cannot be read."""
        if field is None or field.role in ("terminal", "date field", "button", "link") or not field.usable:
            return None
        text = self.a11y.texts([field.node.key])[0]
        if text and "￼" in text:  # a rich editor: every line is an element of its own
            tree, _ = self.a11y.tree(field.node.key, visible_only=False)
            text = "\n".join(n.name for n in _walk(tree) if n.role == 116) if tree else None
        return text

    def _compare(self, field: Element | None, before: str | None, typed: str, replaced: bool) -> tuple[str | None, bool]:
        """(what the field shows, whether that looks wrong). Apps may format what was typed, as in (555) 123-4567."""
        if field is None or self._field_text(field) is None:
            return None, False
        secret = field.role == "password"

        def core(text):
            return re.sub(r"\W+", "", text) or re.sub(r"\s+", "", text)

        end = time.monotonic() + 1.0
        while True:
            now = self._field_text(field) or ""
            if secret:
                right = len(now) == len(typed) + (0 if replaced else len(before or ""))
            else:
                right = re.sub(r"\s+", "", typed) in re.sub(r"\s+", "", now) or core(typed) in core(now)
            if right or time.monotonic() > end:
                return ("•" * len(now) if secret else now), not right
            self.guard.sleep(0.05)
