"""Filling in whole forms, and the dialogs for opening and saving files."""

import re
import time
from pathlib import Path

from . import a11y, keys
from .acting import Acting, _Act
from .errors import ToolError
from .mutter import Session
from .reading import Element, _tidy, _View, _walk
from .shell import Window

_ON, _OFF = ("true", "on", "yes", "checked", "1"), ("false", "off", "no", "unchecked", "0")
_OPTION_ROLES = (29, 32, 35, 45, 56, 85, 91, 116)
_CONFIRM = ("select", "open", "save", "choose", "upload", "import", "export", "attach", "add", "ok", "replace")
_DIALOG_WORDS = ("open", "save", "select", "choose", "upload", "import", "export", "file", "folder")


class Forms(Acting):
    # ---- forms ----

    def fill_form(self, fields: list[dict]) -> str:
        """Set many fields in one go. Stops at the first one that does not work out."""
        for field in fields:
            if ("value" in field) == ("file" in field):
                raise ToolError(f"Give {field['ref']} either a value or a file, not both and not neither.")
            if "file" in field:
                self._existing(field["file"])
            element = self.element(field["ref"])
            if "disabled" in element.flags:
                raise ToolError(f"{self._short(element)} is disabled. Nothing was filled in.")
        done: list[str] = []
        with self._action() as act:
            for field in fields:
                try:
                    done.append("  " + self._fill(act, field))
                except ToolError as error:
                    so_far = "\n".join(done) or "  nothing"
                    raise type(error)(f"{error}\nFilled in before that:\n{so_far}") from None
            act.did = f"Filled in {len(fields)} field{'s' if len(fields) != 1 else ''}"
            act.notes += done
        return act.report

    def _fill(self, act: _Act, field: dict) -> str:
        ref = field["ref"]
        element = self.element(ref)
        if "file" in field:
            self._click_now(act, ref)
            self._pick(act.hands, self._existing(field["file"]))
            return f'{self._short(element).split(" = ")[0]} got the file {field["file"]}'
        value = field["value"]
        role = element.role
        if role in ("check box", "check menu item", "radio button", "toggle button", "switch"):
            self._switch(act, ref, value)
        elif role == "date field":
            self._fill_date(act, ref, str(value))
        elif role in ("slider", "dial"):
            self._fill_number(ref, value)
        elif role == "combo box" and not element.node.has(a11y.EDITABLE):
            self._choose(act, ref, str(value))
        elif self._takes_text(element):
            shown, problem = self._put(act.hands, ref, self._as_text(value), clear=True)
            if problem:
                return f'WARNING: {element.role} "{element.name}" now contains "{_tidy(shown or "", 200)}", not what was typed'
        else:
            raise ToolError(f"{self._short(element)} is not something to fill in. Use click for it.")
        return self._short(self.element(ref))

    @staticmethod
    def _as_text(value) -> str:
        return f"{value:g}" if isinstance(value, float) else str(value)

    def _put(self, hands: Session, ref: str, text: str, clear: bool) -> tuple[str | None, bool]:
        element = self._focus_field(hands, ref)
        before = self._field_text(element)
        self._enter(hands, text, clear, paste=False)
        shown, problem = self._compare(element, before, text, clear)
        if problem:
            self._enter(hands, text, True, paste=False, slow=True)
            shown, problem = self._compare(element, None, text, True)
        return shown, problem

    def _click_now(self, act: _Act, ref: str):
        """A click in the middle of a larger action, without a report of its own."""
        if self._press_if_better(act, ref):
            return
        element, view = self._ready(ref)
        self._glide(act.hands, view.monitor, self._clear_spot(element, view))
        self._quick_click(act.hands)

    def _quick_click(self, hands: Session):
        hands.button("left", True)
        self.guard.sleep(0.03)
        hands.button("left", False)
        self.guard.sleep(0.05)

    def _switch(self, act: _Act, ref: str, value):
        word = str(value).lower()
        if word not in _ON + _OFF:
            raise ToolError(f'For {self._short(self.element(ref))} the value must be true or false, not "{value}".')
        want = "on" if word in _ON else "off"
        for _ in range(2):
            if self.element(ref).value == want:
                return
            self._click_now(act, ref)
            if self._soon(lambda: self.element(ref).value == want):
                return
        raise ToolError(f"{self._short(self.element(ref))} could not be switched {want}.")

    def _soon(self, check, limit=1.0) -> bool:
        end = time.monotonic() + limit
        while not check():
            if time.monotonic() > end:
                return False
            self.guard.sleep(0.05)
        return True

    def _fill_number(self, ref: str, value):
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ToolError(f'{self._short(self.element(ref))} needs a number, not "{value}".') from None
        self._ready(ref)
        self.a11y.set_number(self.element(ref).node.key, number)
        if not self._soon(lambda: abs(float(self.element(ref).value or "nan") - number) < 0.5):
            raise ToolError(f"{self._short(self.element(ref))} did not accept {number:g}. It may have limits or steps.")

    # ---- dropdowns ----

    def _choose(self, act: _Act, ref: str, wanted: str):
        combo, view = self._ready(ref)
        if combo.value == wanted:
            return
        tree, _ = self.a11y.tree(combo.node.key, visible_only=False, limit=2000)
        native = [node for node in _walk(tree) if node.role == 35 and node.name.strip()] if tree else []
        if native:  # a real <select>: its options can be picked without opening it
            option = self._match([(node.name, node) for node in native], wanted, combo)
            self.a11y.press(option.key)
            if self._soon(lambda: self.element(ref).value == _tidy(option.name)):
                return
            raise ToolError(f'{self._short(self.element(ref))} did not change to "{wanted}". Open it with click and choose by hand.')
        self._click_now(act, ref)  # home-made or GTK: open it and look for the option among what appeared
        choices: list[tuple[str, a11y.Node]] = []

        def appeared():
            choices[:] = self._open_options(view, combo)
            return bool(choices)

        if not self._soon(appeared, 2.5):
            raise ToolError(f"{self._short(combo)} was opened but no options could be read. Take a screenshot and choose by hand.")
        self.guard.sleep(0.1)
        option = self._match(self._open_options(view, combo) or choices, wanted, combo)
        self._use_option(act, view, option)
        words = self._words(option)
        if not self._soon(lambda: words.lower() in f"{self.element(ref).value} {self.element(ref).name}".lower(), 2):
            raise ToolError(f'"{words}" was clicked, but {self._short(self.element(ref))} does not show it. Take a screenshot.')

    def _open_options(self, view: _View, combo: Element) -> list[tuple[str, a11y.Node]]:
        """What can be chosen right now: the entries of every visible list."""
        tree, _ = self.a11y.tree(view.root)
        found = []
        for node in _walk(tree):
            if node.role in (32, 35, 45, 91) and node.key != combo.node.key and (inside := self._words(node)):
                found.append((inside, node))
        return found

    @staticmethod
    def _words(node: a11y.Node) -> str:
        return _tidy(node.name) or _tidy(" ".join(n.name for n in _walk(node) if n.role in _OPTION_ROLES and n.name))

    def _match(self, options: list[tuple[str, a11y.Node]], wanted: str, combo: Element) -> a11y.Node:
        want = wanted.strip().lower()
        for fits in (lambda n: n == want, lambda n: n.startswith(want), lambda n: want in n):
            hits = [(name, node) for name, node in options if fits(name.strip().lower())]
            if len({name for name, _ in hits}) == 1:
                return hits[0][1]
            if hits:
                break
        listed = ", ".join(dict.fromkeys(name for name, _ in options[:40]))
        raise ToolError(f'"{wanted}" is not {"a clear" if hits else "an"} option of {combo.role} "{combo.name}". Options: {listed}.')

    def _use_option(self, act: _Act, view: _View, node: a11y.Node):
        if not view.exact:
            for candidate in _walk(node):
                action = (self.a11y.first_actions([candidate.key])[0] or "").lower()
                if action in ("click", "select", "activate", "press") and self.a11y.press(candidate.key):
                    return
        box = self.a11y.boxes([node.key])[0]
        point, _ = self._place(view, box)
        if point is None:
            self.a11y.scroll_into_view(node.key, *map(int, (box or (0, 0))[:2]))
            self.guard.sleep(0.25)
            point, _ = self._place(view, self.a11y.boxes([node.key])[0])
        if point is None:
            raise ToolError("The option could not be brought into view. Take a screenshot and choose by hand.")
        self._glide(act.hands, view.monitor, point)
        self._quick_click(act.hands)

    # ---- dates and times ----

    def _fill_date(self, act: _Act, ref: str, value: str):
        element, view = self._ready(ref)
        date = re.search(r"(\d{4})-(\d{1,2})(?:-(\d{1,2}))?", value)
        clock = re.search(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", value)
        if not date and not clock:
            raise ToolError(f'{self._short(element)} needs a date like 2026-12-25, a time like 18:30, or both, not "{value}".')
        tree, _ = self.a11y.tree(element.node.key)
        parts = [node for node in _walk(tree) if node.role == 52]
        hour = int(clock[1]) if clock else 0
        half_days = any(node.name.startswith("AM/PM") for node in parts)
        texts = {
            "Year": date and date[1], "Month": date and f"{int(date[2]):02}", "Day": date and date[3] and f"{int(date[3]):02}",
            "Hours": clock and f"{(hour % 12 or 12) if half_days else hour:02}", "Minutes": clock and clock[2],
            "Seconds": clock and (clock[3] or "00"), "AM/PM": clock and ("P" if hour >= 12 else "A"),
        }  # fmt: skip
        if not parts:
            raise ToolError(f"{self._short(element)} has no parts that can be typed into. Use its picker button instead.")
        for node in parts:
            text = next((text for name, text in texts.items() if node.name.startswith(name)), None)
            if text is None:
                raise ToolError(f'{self._short(element)} also needs its "{node.name}". Give the date and time it asks for.')
            point, _ = self._place(view, self.a11y.boxes([node.key])[0])
            self._glide(act.hands, view.monitor, point)
            self._quick_click(act.hands)
            for ch in text:
                self._tap(act.hands, ord(ch))
                self.guard.sleep(0.02)
            self.guard.sleep(0.05)
        if not self._soon(lambda: "--" not in (self.element(ref).value or "--")):
            raise ToolError(f'{element.role} "{element.name}" only shows "{self.element(ref).value}" after typing. Check it with a screenshot.')

    # ---- file dialogs ----

    def choose_file(self, path: str, replace=False) -> str:
        """Answer the open or save dialog that is on screen."""
        with self._action() as act:
            act.did = self._pick(act.hands, Path(path).expanduser(), replace)
        return act.report

    @staticmethod
    def _existing(path: str) -> Path:
        found = Path(path).expanduser()
        if not found.is_absolute():
            raise ToolError(f"Give the full path of the file, starting with /, not {path}.")
        if not found.exists():
            raise ToolError(f"There is no file {found}. Nothing was done.")
        return found

    def _file_dialog(self) -> Window | None:
        front = next((w for w in self.windows() if w.focused), None)
        if front and front.kind == "dialog":
            if "nautilus" in front.wm_class.lower() or any(word in front.title.lower() for word in _DIALOG_WORDS):
                return front
        return None

    def _pick(self, hands: Session, path: Path, replace=False) -> str:
        if not path.is_absolute():
            raise ToolError(f"Give the full path, starting with /, not {path}.")
        dialog: list[Window] = []

        def opened():
            dialog[:] = filter(None, [self._file_dialog()])
            return bool(dialog)

        if not self._soon(opened, 5):
            raise ToolError("No open or save dialog is on screen. Click the button that opens it first.")
        self.guard.sleep(0.4)  # let it load its folder
        window = dialog[0]
        if self._saves(window):
            if path.exists() and not replace:
                raise ToolError(f"{path} already exists, so nothing was saved. The dialog is still open. Choose another name, or if the user wants it overwritten, pass replace=true.")
            return self._save_as(hands, window, path)
        if not path.exists():
            raise ToolError(f"There is no file {path}. The dialog is still open, press Escape to close it.")
        self._go_to(hands, window, str(path))
        self._confirm(window)
        return f"Chose {path}"

    def _save_as(self, hands: Session, window: Window, path: Path) -> str:
        if not path.parent.is_dir():
            raise ToolError(f"There is no folder {path.parent}. The dialog is still open, press Escape to close it.")

        def stamp():
            return path.stat().st_mtime_ns if path.exists() else None

        before = stamp()
        self._name_file(hands, window, path.name)
        self._go_to(hands, window, str(path.parent))
        if not self._is_named(window, path.name):
            self._name_file(hands, window, path.name)
        if not self._soon(lambda: self._is_named(window, path.name)):
            raise ToolError("The dialog did not take the file name. It is still open: finish it by hand with read_ui and click.")
        self._confirm(window, replace=before is not None)
        if not self._soon(lambda: stamp() not in (None, before), 5):
            return f"The dialog closed, but {path} {'was not changed' if before else 'does not exist'} yet. Check that it was saved"
        return f"Saved as {path}"

    def _saves(self, window: Window) -> bool:
        return any(e.name.strip("_").lower().startswith(("save", "replace")) for e in self.elements(self.window_ref(window)) if e.role == "button")

    def _is_named(self, window: Window, name: str) -> bool:
        """GNOME shows the name in a field, or on a button with a pencil once the folder has been touched."""
        return any(name == (e.value if e.role == "entry" else e.name) for e in self.elements(self.window_ref(window)) if e.role in ("entry", "button"))

    def _name_file(self, hands: Session, window: Window, name: str):
        def fields():
            return [e for e in self.elements(self.window_ref(window)) if e.role == "entry" and "search" not in e.name.lower()]

        if not fields():  # only the button with the pencil is there
            pencil = [e for e in self.elements(self.window_ref(window)) if e.role == "button" and "." in e.name]
            if pencil:
                self.press(pencil[-1])
                self._soon(lambda: bool(fields()))
        if fields():
            self._put(hands, fields()[-1].ref, name, clear=True)

    def _is_open(self, window: Window) -> bool:
        return any(w.id == window.id for w in self.windows())

    def _go_to(self, hands: Session, window: Window, path: str):
        """Ctrl+L turns the folder bar into a text field in every GNOME file dialog."""
        for _ in range(2):
            self._chord(hands, keys.Chord((keys.CTRL,), ord("l")))
            if self._soon(lambda: (f := self._focus_or_none()) and f.role == "entry" and self.shell.state()["im_focus"], 1.5):
                break
        else:
            raise ToolError("The dialog did not offer a place to type the path. Choose the file by hand with read_ui and click.")
        self._chord(hands, keys.Chord((keys.CTRL,), ord("a")))
        # Inserted as a whole, so the dialog cannot auto-complete half of it into something else.
        if not self.shell.commit_text(path):
            self._enter(hands, path, True, paste=False)
        if not self._soon(lambda: (self._field_text(self._focus_or_none()) or "").rstrip("/") == path.rstrip("/")):
            raise ToolError("The path did not arrive in the dialog. Choose the file by hand with read_ui and click.")
        self._chord(hands, keys.Chord((), keys.RETURN))
        self.guard.sleep(0.4)

    def _confirm(self, window: Window, replace=False):
        """Press the button that accepts, once it is enabled, and make sure the dialog goes away."""

        def button():
            buttons = [e for e in self.elements(self.window_ref(window)) if e.role == "button" and "disabled" not in e.flags]
            named = [e for e in buttons if e.name.strip("_").lower().split(" ")[0] in _CONFIRM]
            return named[-1] if named else None

        def closed():
            return not self._is_open(window)

        for _ in range(2 if replace else 1):  # GNOME asks a second time before it overwrites something
            if closed():
                break
            if not self._soon(lambda: button() is not None or closed(), 3):
                raise ToolError("The dialog does not accept that choice: its confirm button stays disabled. Use read_ui to see why.")
            found = button()
            if found:
                self.press(found)
            self._soon(closed, 2)
        if not self._soon(closed, 2):
            raise ToolError("The dialog is still open. It may be asking something. Use read_ui or a screenshot.")
        self.guard.sleep(0.2)
