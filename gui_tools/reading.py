"""Finding windows, and the things inside them, by name."""

import math
import re
import time
from dataclasses import dataclass, field

from . import a11y
from .a11y import A11y, Key, Node
from .control import Control
from .errors import ToolError
from .guard import Locked, NoHands
from .screen import Monitor
from .shell import Missing, Window

# What the accessibility standard's role numbers are called here.
_ALWAYS = {
    7: "check box", 8: "check menu item", 11: "combo box", 12: "date field", 15: "dial", 35: "menu item", 37: "tab",
    40: "password", 43: "button", 44: "radio button", 45: "radio menu item", 51: "slider", 52: "spin button",
    60: "terminal", 62: "toggle button", 79: "entry", 88: "link", 91: "tree item", 129: "menu button", 130: "switch",
}  # fmt: skip
# These are only worth clicking in some apps: when they can take focus or have an action of their own.
_SOMETIMES = {10: "column header", 26: "icon", 27: "image", 32: "list item", 33: "menu", 47: "row header", 56: "cell",
              57: "column header", 58: "row header", 61: "text area"}  # fmt: skip
_CONTEXT = {2: "alert", 16: "dialog", 42: "progress", 54: "status", 64: "tooltip", 83: "heading", 95: "page", 101: "notification",
            102: "info bar", 103: "level", 110: "section", 98: "list", 55: "table", 99: "group"}  # fmt: skip
_NEEDS_NAME = {110, 98, 55, 99}  # context that says nothing without a name
_INSIDE_TEXT = {2, 54, 64, 101, 102}  # their message is often in the text inside them
_PLAIN_TEXT = {29, 61, 73, 81, 85, 104, 105, 116, 117, 118, 119, 120, 122, 123}
_ROW = {32, 90}
_TYPED = {40, 60, 61, 79}
_SWITCHES = {7, 8, 44, 45, 62, 130}
_NUMBERS = {15, 42, 51, 52, 103}
_OWN_CLICK = {"click", "press", "activate", "jump", "toggle", "select", "open", "check", "uncheck"}
_PAGE, _ROW_OF_TABLE, _COMBO, _DATE, _PASSWORD = 95, 90, 11, 12, 40

_MAX_TEXT = 160
_SEARCH_CAP = 6000


@dataclass
class Element:
    """One thing on screen that can be used, or that explains where you are."""

    ref: str
    role: str
    name: str
    value: str | None
    flags: list[str]
    point: tuple[int, int] | None  # a spot inside it, in screenshot pixels
    box: tuple[int, int, int, int] | None  # left, top, right, bottom in screenshot pixels
    monitor: int
    node: Node = field(repr=False)
    usable: bool = True

    def __str__(self):
        parts = [f"[{self.ref}]"] if self.usable else []
        parts += [self.role, f'"{self.name}"'] if self.name else [self.role]
        if self.value is not None:
            plain = self.role in ("entry", "password", "text area", "combo box", "date field", "terminal")
            parts.append(f'= "{self.value}"' if plain else self.value)
        parts += self.flags
        if self.usable and self.point and "offscreen" not in self.flags:
            parts.append(f"({self.point[0]},{self.point[1]})")
        return " ".join(parts)


class _View:
    """A window, the tree inside it, and how positions in that tree translate to the screenshot."""

    def __init__(self, window: Window | None, root: Key, monitor: Monitor, origin: tuple[float, float], exact: bool):
        self.window, self.root, self.monitor, self.origin, self.exact = window, root, monitor, origin, exact

    def to_shot(self, x: float, y: float) -> tuple[int, int]:
        return self.monitor.from_logical(self.origin[0] + x, self.origin[1] + y)


def _tidy(text: str, limit=_MAX_TEXT) -> str:
    text = re.sub(r"[\s￼]+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Reading(Control):
    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.a11y = A11y(self.bus, self.guard.sleep)
        self._refs: dict[Key, str] = {}
        self._known: dict[str, tuple[Key, int | None, int]] = {}  # ref -> node, window, role
        self._window_names: dict[int, str] = {}

    def close(self):
        super().close()
        self.a11y.close()

    # ---- windows ----

    def windows(self) -> list[Window]:
        """Every window, the front one first."""
        try:
            return self.shell.windows()
        except Missing:
            raise (Locked() if self._is_locked() else NoHands()) from None

    def window_ref(self, window: Window) -> str:
        """A short, lasting name such as w3."""
        return self._window_names.setdefault(window.id, f"w{len(self._window_names) + 1}")

    def window(self, which: str | None = None) -> Window:
        """Find a window by ref (w3), or by part of its title or app name. None means the one in front."""
        windows = self.windows()
        if not which:
            front = [w for w in windows if w.focused] or [w for w in windows if not w.minimized]
            if not front:
                raise ToolError("No window is open. Use the open tool to start an app.")
            return front[0]
        for window in windows:
            if self._window_names.get(window.id) == which:
                return window
        wanted = which.lower()
        found = [w for w in windows if wanted in f"{w.title} {w.app} {w.wm_class}".lower()]
        if not found:
            listed = "; ".join(f'{self.window_ref(w)} {w.app} "{_tidy(w.title, 60)}"' for w in windows) or "none"
            raise ToolError(f'No window matches "{which}". Open windows: {listed}.')
        return found[0]

    # ---- reading ----

    def read_ui(self, window: str | None = None, query: str | None = None, everything=False, limit=150) -> str:
        """The inside of a window as short text."""
        with self._in_use():
            self.guard.ready_to_look()
            view, heading = self._view(window)
            if view is None:
                return heading
            if query:
                found = self._search(view, query)[:limit]
                self.guard.looked()
                lines = [str(element) for element in found]
                return "\n".join([heading, *lines]) if found else (
                    f'{heading}\nNo element matches "{query}". Try fewer or other words, read_ui without a query, or a screenshot.'
                )  # fmt: skip
            tree, cut = self.a11y.tree(view.root)
            lines = self._lines(view, tree, everything)
            self.guard.looked()
        more = len(lines) - limit
        if more > 0:
            lines = lines[:limit] + [f"... {more} more lines. Use query to find something specific."]
        elif cut:
            lines.append("... this window is too large to read completely. Use query to find something specific.")
        return "\n".join([heading, *lines])

    def elements(self, window: str | None = None, query: str | None = None) -> list[Element]:
        """The usable things in a window: what is visible, or with a query, the whole page."""
        with self._in_use():
            self.guard.ready_to_look()
            view, _ = self._view(window)
            if view is None:
                return []
            if query:
                return [e for e in self._search(view, query) if e.usable]
            tree, _ = self.a11y.tree(view.root)
            return [e for e in self._elements(view, list(_walk(tree))) if e.usable]

    def element(self, ref: str) -> Element:
        """Look an element up again, as it is right now."""
        known = self._known.get(ref)
        if known is None:
            raise ToolError(f"There is no element {ref}. Call read_ui to get current refs.")
        key, window_id, role = known
        nodes = self.a11y.load([key])
        if not nodes or nodes[0].has(a11y.DEFUNCT) or nodes[0].role != role:
            raise ToolError(f"Element {ref} is gone, the window has changed since you read it. Call read_ui again.")
        node = nodes[0]
        view = self._view_of(window_id)
        if not node.name.strip():  # its words are in the pieces inside it
            tree, _ = self.a11y.tree(key, visible_only=False, limit=300)
            node.children = tree.children if tree else []
        return self._elements(view, [node], force=True)[0]

    def is_password(self, ref: str | None) -> bool:
        return ref in self._known and self._known[ref][2] == _PASSWORD

    def press(self, element: Element) -> bool:
        """Use an element's own action. It works without the mouse, even when something covers it."""
        return self.a11y.press(element.node.key)

    def set_text(self, element: Element, text: str) -> bool:
        return self.a11y.set_text(element.node.key, text)

    def focused(self, view: "_View | None" = None) -> Element | None:
        """The field or button that would receive typing now."""
        view = view or self._view(None)[0]
        if view is None:
            return None
        keys = self.a11y.matches(view.root, [], [a11y.FOCUSED])
        if keys is None:
            tree, _ = self.a11y.tree(view.root)
            nodes = [node for node in _walk(tree) if node.has(a11y.FOCUSED)] if tree else []
        else:
            nodes = self.a11y.load(keys)
        nodes = [node for node in nodes if node.role not in (_PAGE, 23, 69)] or nodes
        return self._elements(view, nodes[-1:], force=True)[0] if nodes else None

    def loading(self, view: "_View") -> bool:
        """Is a web page in this window still loading?"""
        if self.a11y.matches(view.root, [_PAGE], [a11y.SHOWING, a11y.BUSY]):
            return True
        buttons = self.a11y.matches(view.root, [43], [a11y.SHOWING]) or []
        return "Stop" in self.a11y.names(buttons[:12])  # while loading, browsers turn their Reload button into Stop

    # ---- how a window's tree maps to the screen ----

    def _view(self, which: str | None) -> tuple["_View | None", str]:
        """The tree to read, and a first line that says what it is. No tree: the line says what to do instead."""
        state = {"overview": False, "modal": False}
        if which is None:
            try:
                state = self.shell.state()
            except Missing:
                raise (Locked() if self._is_locked() else NoHands()) from None
        if which == "shell" or state["overview"] or state["modal"]:
            view = self._view_of(None)
            what = "GNOME's Activities overview" if state["overview"] else "a GNOME system dialog" if state["modal"] else "GNOME itself"
            return view, f"{what} (top bar, dock, notifications)"
        window = self.window(which)
        heading = f'{self.window_ref(window)} {window.app} "{_tidy(window.title, 100)}"' + ("" if window.focused else " (not in front)")
        view = self._view_of(window.id)
        if view is None:
            return None, f"{heading}\nThis app does not share its buttons and text. Use screenshot, zoom and coordinates for it."
        return view, heading

    def _view_of(self, window_id: int | None) -> "_View | None":
        if window_id is None:
            root = self.a11y.shell_root()
            if root is None:
                raise ToolError("GNOME's own buttons cannot be read. Use a screenshot.")
            return _View(None, root, self.monitors[0], (0, 0), True)
        windows = self.windows()
        window = next((w for w in windows if w.id == window_id), None)
        if window is None:
            raise ToolError("The window that element was in has been closed. Call list_windows.")
        root = self.a11y.root_of(window, windows)
        if root is None or not self.a11y.load([root]):
            return None
        self.a11y.wake(root)
        if not self.a11y._children([root])[0]:
            return None
        toolkit = self.a11y.toolkit(root)
        return _View(window, root, self._monitor_of(window), self._origin(window, root), toolkit != "GTK" or not window.a11y[0])

    def _monitor_of(self, window: Window) -> Monitor:
        x, y, w, h = window.frame
        return next((m for m in self.monitors if m.contains(x + w / 2, y + h / 2)), self.monitors[0])

    def _origin(self, window: Window, root: Key) -> tuple[float, float]:
        """Some programs measure from the visible window, others from the invisible shadow around it."""
        x, y, w, h = self.a11y.boxes([root])[0] or (0, 0, 0, 0)
        shadow = window.buffer if abs(w - window.buffer[2]) <= 2 and abs(h - window.buffer[3]) <= 2 else window.frame
        return shadow[0] - x, shadow[1] - y

    # ---- searching ----

    def _search(self, view: "_View", query: str) -> list[Element]:
        words = query.lower().split()
        # Browsers search their own tree. Try what can be used first, plain text only if that finds nothing.
        for roles in ([*_ALWAYS, *_SOMETIMES, 83], [116, 29, 73, 85]):
            keys = self.a11y.matches(view.root, roles, [])
            if keys is None:
                tree, _ = self.a11y.tree(view.root, visible_only=False, limit=_SEARCH_CAP)
                nodes = list(_walk(tree))[1:] if tree else []
                break
            hits, end = [], time.monotonic() + 8
            for start in range(0, len(keys), 3000):
                part = keys[start : start + 3000]
                hits += [key for key, name in zip(part, self.a11y.names(part)) if all(word in name.lower() for word in words)]
                self.guard.check()
                if time.monotonic() > end:
                    break
            nodes = self.a11y.load(hits[:500])
            if nodes:
                break
        unnamed = [node for node in nodes if not node.name and node.role in _ALWAYS][:400]
        for node, label in zip(unnamed, self.a11y.labels([node.key for node in unnamed])):
            node.name = label

        def rank(node):
            name = _tidy(node.name, 400).lower()
            quality = 0 if name == query.lower() else 1 if name.startswith(query.lower()) else 2 if query.lower() in name else 3
            return quality, node.role not in _ALWAYS, not node.has(a11y.SHOWING), len(name)

        hits = sorted((n for n in nodes if n.name and all(word in n.name.lower() for word in words)), key=rank)[:60]
        for node, parents in zip(hits, self._parents([node.key for node in hits])):
            node.parent = parents
        found = self._elements(view, hits, keep_text=True)
        usable_names = {element.name for element in found if element.usable}
        return [e for e in found if e.usable or e.name not in usable_names]

    def _parents(self, keys: list[Key]) -> list[Node | None]:
        answers = self.a11y._answers([a11y._property(key, "Accessible", "Parent") for key in keys])
        loaded = {node.key: node for node in self.a11y.load(list({tuple(a) for a in answers if a}))}
        return [loaded.get(tuple(answer)) if answer else None for answer in answers]

    # ---- from nodes to elements ----

    def _ref(self, node: Node, view: "_View") -> str:
        ref = self._refs.get(node.key)
        if ref is None:
            ref = self._refs[node.key] = f"e{len(self._refs) + 1}"
        self._known[ref] = node.key, view.window.id if view.window else None, node.role
        return ref

    def _elements(self, view: "_View", nodes: list[Node], force=False, keep_text=False) -> list[Element]:
        """Describe the nodes that matter. force keeps all of them, keep_text also keeps plain text."""
        a = self.a11y
        maybe = [n for n in nodes if n.role not in _ALWAYS and n.role not in _CONTEXT]
        actions = dict(zip((n.key for n in maybe), a.first_actions([n.key for n in maybe])))
        kept: list[tuple[Node, str, bool]] = []
        for node in nodes:
            own_click = (actions.get(node.key) or "").lower() in _OWN_CLICK
            if self._doubles_parent(node) and not force:
                continue
            if node.role in _ALWAYS:
                kept.append((node, _ALWAYS[node.role], True))
            elif node.role == 61 and node.has(a11y.EDITABLE):
                kept.append((node, "entry", True))
            elif node.role in _SOMETIMES and (own_click or node.has(a11y.FOCUSABLE) or node.has(a11y.EDITABLE)):
                kept.append((node, _SOMETIMES[node.role], True))
            elif own_click and node.role not in _CONTEXT and node.role != 23:
                kept.append((node, "clickable", True))
            elif node.role in _CONTEXT and (node.name or node.role not in _NEEDS_NAME):
                kept.append((node, _CONTEXT[node.role], False))
            elif force or keep_text:
                kept.append((node, _SOMETIMES.get(node.role, "text"), force))

        self._fill_names([node for node, _, _ in kept])
        values = self._values([node for node, _, _ in kept])
        boxes = a.boxes([node.key for node, _, _ in kept])
        found = []
        for (node, role, usable), value, box in zip(kept, values, boxes):
            point, shot_box = self._place(view, box)
            flags = self._flags(node, usable)
            name = _tidy(node.name)
            if usable and not name and not value and box is None and not force:
                continue
            found.append(Element(self._ref(node, view) if usable else "", role, name, value, flags, point, shot_box, view.monitor.index, node, usable))
        return found

    def _doubles_parent(self, node: Node) -> bool:
        """GTK builds menu buttons and dropdowns from two nested ones with the same name. One is enough."""
        parent = node.parent
        return bool(parent and parent.role in (_COMBO, 43, 129) and node.role in (43, 62) and parent.name == node.name)

    def _fill_names(self, nodes: list[Node]):
        unnamed = [n for n in nodes if not n.name.strip() and n.role not in _CONTEXT]
        for node, label in zip(unnamed, self.a11y.labels([n.key for n in unnamed])):
            node.name = label or " ".join(_texts(node))
        unnamed = [n for n in unnamed if not n.name.strip()]
        for node, words in zip(unnamed, self.a11y.descriptions([n.key for n in unnamed])):
            node.name = words
        for node in nodes:
            if node.role in _INSIDE_TEXT and not node.name.strip():
                node.name = " ".join(_texts(node))

    def _values(self, nodes: list[Node]) -> list[str | None]:
        a = self.a11y
        typed = [n for n in nodes if n.role in _TYPED or (n.role == _COMBO and n.has(a11y.EDITABLE))]
        texts = dict(zip((n.key for n in typed), a.texts([n.key for n in typed])))
        counted = [n for n in nodes if n.role in _NUMBERS]
        numbers = dict(zip((n.key for n in counted), a.numbers([n.key for n in counted])))
        values = []
        for node in nodes:
            if node.key in texts:
                text = texts[node.key] or ""
                values.append("•" * len(text) if node.role == _PASSWORD else _tidy(text))
            elif node.role in _SWITCHES:
                on = node.has(a11y.CHECKED) or node.has(a11y.PRESSED)
                values.append("mixed" if node.has(a11y.INDETERMINATE) else "on" if on else "off")
            elif node.key in numbers and numbers[node.key] is not None:
                values.append(f"{numbers[node.key]:g}")
            elif node.role == _COMBO:
                values.append(self._chosen(node))
            elif node.role == _DATE:
                values.append(_tidy("".join(self._inner_texts(node))))
            else:
                values.append(None)
        return values

    def _chosen(self, combo: Node) -> str:
        """Which option of a dropdown is selected."""
        tree, _ = self.a11y.tree(combo.key, visible_only=False, limit=600)
        nodes = list(_walk(tree))[1:] if tree else []
        chosen = [n.name for n in nodes if n.has(a11y.SELECTED) and n.name]
        words = [n.name for n in nodes if not n.children and n.role in _PLAIN_TEXT and n.name]
        return _tidy(next(iter(chosen + words), ""))

    def _inner_texts(self, node: Node) -> list[str]:
        """The pieces of a date field: month / day / year. A part nobody has filled in shows as --."""
        tree, _ = self.a11y.tree(node.key)
        nodes = [n for n in _walk(tree)] if tree else []
        parts = [n for n in nodes if n.role == 52]
        said = dict(zip((n.key for n in parts), (a.get("valuetext", "") for a in self.a11y.attributes([n.key for n in parts]))))
        pieces = []
        for n in nodes:
            if n.key in said:
                pieces.append(said[n.key] if re.fullmatch(r"\d+|[AP]M", said[n.key], re.I) else "--")
            elif n.role == 116 and n.parent and n.parent.role != 52:
                pieces.append(n.name)
        return pieces

    @staticmethod
    def _flags(node: Node, usable: bool) -> list[str]:
        flags = []
        if usable:
            if not node.has(a11y.SENSITIVE):
                flags.append("disabled")
            for state, word in ((a11y.FOCUSED, "focused"), (a11y.REQUIRED, "required"), (a11y.INVALID, "invalid"), (a11y.READ_ONLY, "readonly")):
                if node.has(state):
                    flags.append(word)
            if node.has(a11y.SELECTED) and node.role not in _SWITCHES:
                flags.append("selected")
            if node.has(a11y.EXPANDED):
                flags.append("expanded")
            elif node.has(a11y.EXPANDABLE):
                flags.append("collapsed")
        if not node.has(a11y.SHOWING):
            flags.append("offscreen")
        return flags

    def _place(self, view: "_View", box: tuple | None):
        """A spot inside the visible part of the element, and its outline, in screenshot pixels."""
        if box is None:
            return None, None
        x, y, w, h = box
        left, top = view.to_shot(x, y)
        right, bottom = view.to_shot(x + w, y + h)
        sw, sh = view.monitor.shot
        if view.window:
            fx, fy, fw, fh = view.window.frame
            limit = (*view.monitor.from_logical(fx, fy), *view.monitor.from_logical(fx + fw - 1, fy + fh - 1))
        else:
            limit = (0, 0, sw - 1, sh - 1)
        seen = max(left, limit[0], 0), max(top, limit[1], 0), min(right, limit[2], sw - 1), min(bottom, limit[3], sh - 1)
        if seen[0] > seen[2] or seen[1] > seen[3]:
            return None, (left, top, right, bottom)
        return (math.floor((seen[0] + seen[2]) / 2), math.floor((seen[1] + seen[3]) / 2)), (left, top, right, bottom)

    # ---- from elements to text ----

    def _lines(self, view: "_View", tree: Node | None, everything: bool) -> list[str]:
        if tree is None:
            return ["The window closed while it was being read. Call list_windows."]
        nodes = list(_walk(tree))
        shown = {element.node: element for element in self._elements(view, nodes)}
        pages = [node for node in nodes if node.role == _PAGE]
        address = {page: self.a11y.page_address(page.key) for page in pages}
        lines = []

        def text_of(node) -> str:
            return _tidy(node.name) if node.role in _PLAIN_TEXT and not node.children else ""

        def pieces(node) -> list[str]:
            """Everything inside a table row or list item, in reading order."""
            found = []
            for child in node.children:
                element = shown.get(child)
                if element and element.usable:
                    found.append(str(element))
                elif words := text_of(child):
                    found.append(words)
                else:
                    found += pieces(child)
            return found

        def visit(node, depth):
            element = shown.get(node)
            pad = "  " * min(depth, 6)
            if node.role in _ROW and not (element and element.usable):
                parts = pieces(node)
                if parts and (everything or any(part.startswith("[") for part in parts) or node.role == _ROW_OF_TABLE):
                    lines.append(f"{pad}{'row' if node.role == _ROW_OF_TABLE else 'item'}: " + " | ".join(parts))
                return
            if element:
                if node.role == _PAGE and depth:
                    element.role = "frame"
                where = f" {address[node]}" if address.get(node, "").startswith(("http", "file")) else ""
                lines.append(pad + str(element) + where)
                if element.usable and node.role != _COMBO and not any(_usable_below(node, shown)):
                    return
                if node.role in _INSIDE_TEXT | {83}:
                    for child in node.children:
                        if any(_usable_below(child, shown)) or (child in shown and shown[child].usable):
                            visit(child, depth + 1)
                    return
                if node.role == _COMBO and not node.has(a11y.EXPANDED):
                    return
                depth += 0 if element.usable else 1
            elif everything and (words := text_of(node)):
                lines.append(f'{pad}text "{words}"')
            for child in node.children:
                visit(child, depth)

        for child in tree.children:
            visit(child, 0)
        return lines or ["Nothing in this window can be read by name. Use screenshot, zoom and coordinates for it."]


def _walk(node: Node | None):
    """The node and everything below it, in reading order."""
    if node is None:
        return
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.children))


def _texts(node: Node) -> list[str]:
    """The words written inside a node."""
    found = []
    for child in node.children:
        words = _tidy(child.name)
        if words:
            found.append(words)
        else:
            found += _texts(child)
    return found


def _usable_below(node: Node, shown: dict):
    for child in list(_walk(node))[1:]:
        if child in shown and shown[child].usable:
            yield child
