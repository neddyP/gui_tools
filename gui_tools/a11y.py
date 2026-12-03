"""The accessibility bus: how screen readers, and Claude, see the buttons and text inside other programs.

Every button, field and piece of text is a "node" with a role, a name, states and a position.
One question takes a fraction of a millisecond, but a page has thousands of nodes, so questions
are always sent in large batches.
"""

import time
from dataclasses import dataclass, field
from typing import Callable

from gi.repository import GLib

from .bus import PROPERTIES, Ask, Bus, BusError
from .shell import Window

_A = "org.a11y.atspi."
_REGISTRY = ("org.a11y.atspi.Registry", "/org/a11y/atspi/accessible/root")
_IN_WINDOW = GLib.Variant("(u)", (1,))  # positions relative to the window
_SANE = 50_000  # GTK reports random memory as the size of things that are not on screen

# State numbers, as fixed by the AT-SPI standard.
ACTIVE, BUSY, CHECKED, DEFUNCT, EDITABLE, EXPANDABLE, EXPANDED = 1, 3, 4, 6, 7, 9, 10
FOCUSABLE, FOCUSED, PRESSED, SELECTABLE, SELECTED, SENSITIVE, SHOWING = 11, 12, 20, 22, 23, 24, 25
INDETERMINATE, REQUIRED, INVALID, READ_ONLY = 32, 33, 36, 43

WEB_PAGE = 95
_TOP_LEVEL = (16, 19, 23, 69)  # dialog, file chooser, frame, window

Key = tuple[str, str]  # (program on the accessibility bus, object inside it)


@dataclass(eq=False)
class Node:
    key: Key
    parent: "Node | None" = None
    role: int = 0
    states: int = 0
    name: str = ""
    children: list["Node"] = field(default_factory=list)

    def has(self, state: int) -> bool:
        return bool(self.states >> state & 1)


def _ask(key: Key, iface: str, method: str, args: GLib.Variant | None = None) -> Ask:
    return Ask(key[0], key[1], _A + iface, method, args)


def _property(key: Key, iface: str, name: str) -> Ask:
    return Ask(key[0], key[1], PROPERTIES, "Get", GLib.Variant("(ss)", (_A + iface, name)))


def _bits(answer) -> int:
    low, high = answer[0]
    return low | high << 32


class A11y:
    def __init__(self, session: Bus, sleep: Callable[[float], None] = time.sleep):
        self._session, self._sleep = session, sleep
        self._bus: Bus | None = None

    @property
    def bus(self) -> Bus:
        if self._bus is None or self._bus.connection.is_closed():
            self._bus = Bus(self._session.call("org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress")[0])
        return self._bus

    def close(self):
        if self._bus:
            self._bus.close()

    def _answers(self, questions: list[Ask], timeout=3.0) -> list:
        return [answer and answer[0] for answer in self.bus.ask_many(questions, timeout)]

    # ---- finding the right tree ----

    def root_of(self, window: Window, all_windows: list[Window]) -> Key | None:
        """The node that stands for this window, or None if the program does not share its inside."""
        if window.a11y[0]:
            return tuple(window.a11y)
        programs = self._children([_REGISTRY])[0]
        pids = self._answers([Ask("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                  "GetConnectionUnixProcessID", GLib.Variant("(s)", (p[0],))) for p in programs])  # fmt: skip
        own = [program for program, pid in zip(programs, pids) if pid == window.pid]
        tops = [node for tree in self._children(own or programs) for node in self.load(tree) if node.role in _TOP_LEVEL]
        same_title = [node for node in tops if node.name == window.title]
        if not same_title and not own:
            return None
        # Windows of one program can look identical from here. But the program lists its windows in the
        # order they were opened, and so does GNOME (by id). So the second oldest is the second oldest.
        family = [w for w in all_windows if w.pid == window.pid and (not same_title or w.title == window.title)]
        family.sort(key=lambda w: w.id)
        place = [w.id for w in family].index(window.id) if window.id in [w.id for w in family] else 0
        choices = same_title or tops
        return choices[min(place, len(choices) - 1)].key if choices else None

    def shell_root(self) -> Key | None:
        """GNOME itself: top bar, dock, overview, notifications, system dialogs."""
        programs = self._children([_REGISTRY])[0]
        for node in self.load(programs):
            if node.name == "gnome-shell":
                tops = self._children([node.key])[0]
                return tops[0] if tops else None
        return None

    def wake(self, root: Key, limit=4.0):
        """Chrome and its relatives build their tree only after someone asks more than the basics.

        They also need a moment to fill it after a new page has loaded.
        """
        end = time.monotonic() + limit
        if all(path.endswith("/null") for _, path in self._raw_children([root])[0]):
            self._answers([_ask(root, "Accessible", "GetState"), _ask(root, "Accessible", "GetAttributes"),
                           _ask(root, "Component", "GetAccessibleAtPoint", GLib.Variant("(iiu)", (100, 100, 1)))])  # fmt: skip
        else:
            end = min(end, time.monotonic() + 1.5)
        while time.monotonic() < end:
            pages = self.matches(root, [WEB_PAGE], [SHOWING])
            if pages is None:  # not a browser
                return
            if pages and all(self._answers([_property(page, "Accessible", "ChildCount") for page in pages])):
                return
            if pages and all(self.page_address(page).startswith("about:") for page in pages):
                return
            if not pages and any(not path.endswith("/null") for _, path in self._raw_children([root])[0]) and time.monotonic() > end - limit + 1.5:
                return  # awake, but no page is showing
            self._sleep(0.08)

    # ---- reading ----

    def _raw_children(self, keys: list[Key]) -> list[list[Key]]:
        answers = self._answers([_ask(key, "Accessible", "GetChildren") for key in keys])
        return [[tuple(child) for child in answer or ()] for answer in answers]

    def _children(self, keys: list[Key]) -> list[list[Key]]:
        return [[key for key in group if not key[1].endswith("/null")] for group in self._raw_children(keys)]

    def load(self, keys: list[Key]) -> list[Node]:
        """Role, states and name of each. Nodes that no longer exist are left out."""
        questions = []
        for key in keys:
            questions += [_ask(key, "Accessible", "GetRole"), _ask(key, "Accessible", "GetState"), _property(key, "Accessible", "Name")]
        answers = self.bus.ask_many(questions)
        nodes = []
        for index, key in enumerate(keys):
            role, states, name = answers[index * 3 : index * 3 + 3]
            if role and states:
                nodes.append(Node(key, None, role[0], _bits(states), name[0] if name else ""))
        return nodes

    def tree(self, root: Key, visible_only=True, limit=4000) -> tuple[Node | None, bool]:
        """The whole tree under root, and whether it had to be cut short."""
        tops = self.load([root])
        if not tops:
            return None, False
        level, seen, count = tops, {root}, 1
        while level:
            fresh = []
            for parent, keys in zip(level, self._children([node.key for node in level])):
                for key in keys:
                    if key not in seen:
                        seen.add(key)
                        fresh.append(Node(key, parent))
            states = self.bus.ask_many([_ask(node.key, "Accessible", "GetState") for node in fresh])
            level = []
            for node, answer in zip(fresh, states):
                if answer is None:
                    continue
                node.states = _bits(answer)
                if node.has(SHOWING) or not visible_only:
                    node.parent.children.append(node)
                    level.append(node)
            details = self.bus.ask_many(
                [_ask(node.key, "Accessible", "GetRole") for node in level] + [_property(node.key, "Accessible", "Name") for node in level]
            )
            for index, node in enumerate(level):
                role, name = details[index], details[len(level) + index]
                node.role, node.name = role[0] if role else 0, name[0] if name else ""
            count += len(level)
            if count > limit:
                return tops[0], True
        return tops[0], False

    def matches(self, root: Key, roles: list[int], states: list[int]) -> list[Key] | None:
        """Let the program itself search its tree. Browsers can, GTK 4 cannot (None)."""
        wanted_states = sum(1 << state for state in states)
        wanted_roles = [0, 0, 0, 0, 0]
        for role in roles:
            wanted_roles[role // 32] |= 1 << role % 32

        def signed(value):
            return value - (1 << 32) if value >> 31 else value

        everything, anything = 1, 2
        rule = ([signed(wanted_states & 0xFFFFFFFF), signed(wanted_states >> 32)], everything, {}, everything,
                [signed(r) for r in wanted_roles], anything, [], everything, False)  # fmt: skip
        try:
            found = self.bus.call(*root, _A + "Collection", "GetMatches", "((aiia{ss}iaiiasib)uib)", rule, 1, 0, True, timeout=10)[0]
        except BusError:
            return None
        return [tuple(key) for key in found]

    # ---- details, asked only for the nodes that are shown ----

    def boxes(self, keys: list[Key]) -> list[tuple | None]:
        """x, y, width, height inside the window."""
        answers = self._answers([_ask(key, "Component", "GetExtents", _IN_WINDOW) for key in keys])
        return [tuple(a) if a and 0 < a[2] < _SANE and 0 < a[3] < _SANE and abs(a[0]) < _SANE * 20 else None for a in answers]

    def texts(self, keys: list[Key]) -> list[str | None]:
        """What an editable field contains."""
        return self._answers([_ask(key, "Text", "GetText", GLib.Variant("(ii)", (0, -1))) for key in keys])

    def numbers(self, keys: list[Key]) -> list[float | None]:
        """Where a slider or counter stands."""
        return self._answers([_property(key, "Value", "CurrentValue") for key in keys])

    def first_actions(self, keys: list[Key]) -> list[str | None]:
        return self._answers([_ask(key, "Action", "GetName", GLib.Variant("(i)", (0,))) for key in keys])

    def attributes(self, keys: list[Key]) -> list[dict]:
        return [answer or {} for answer in self._answers([_ask(key, "Accessible", "GetAttributes") for key in keys])]

    def labels(self, keys: list[Key]) -> list[str]:
        """Names of things that are named by another element next to them, such as GTK menu items."""
        labelled_by = 2
        relations = self._answers([_ask(key, "Accessible", "GetRelationSet") for key in keys])
        targets = [next((tuple(t[0]) for kind, t in relation or () if kind == labelled_by and t), None) for relation in relations]
        real = [target for target in targets if target]
        # GTK puts the words of a label in its text, not in its name.
        found = {target: name or text or "" for target, name, text in zip(real, self.names(real), self.texts(real))}
        return [found.get(target, "") for target in targets]

    def names(self, keys: list[Key]) -> list[str]:
        return [answer or "" for answer in self._answers([_property(key, "Accessible", "Name") for key in keys])]

    def descriptions(self, keys: list[Key]) -> list[str]:
        return [answer or "" for answer in self._answers([_property(key, "Accessible", "Description") for key in keys])]

    def page_address(self, key: Key) -> str:
        """Chrome calls it URI, Firefox calls it DocURL."""
        asked = [_ask(key, "Document", "GetAttributeValue", GLib.Variant("(s)", (name,))) for name in ("URI", "DocURL")]
        return next((answer for answer in self._answers(asked) if answer), "")

    def toolkit(self, key: Key) -> str:
        """Which kit the program is built with: "GTK", "Chromium", "Gecko"..."""
        return self._answers([_property((key[0], _REGISTRY[1]), "Application", "ToolkitName")])[0] or ""

    def under_point(self, root: Key, x: int, y: int) -> Key | None:
        """Which node the program thinks is at this spot of its window."""
        answer = self._answers([_ask(root, "Component", "GetAccessibleAtPoint", GLib.Variant("(iiu)", (x, y, 1)))])[0]
        return tuple(answer) if answer and not answer[1].endswith("/null") else None

    def ancestors(self, key: Key) -> list[Key]:
        found = []
        while len(found) < 60:
            answer = self._answers([_property(key, "Accessible", "Parent")])[0]
            if not answer or answer[1].endswith(("/null", "/root")):
                break
            key = tuple(answer)
            found.append(key)
        return found

    # ---- doing things without the mouse ----

    def press(self, key: Key) -> bool:
        """Use the element's own action. GTK menu buttons and dropdowns keep theirs on a button inside them."""
        for _ in range(3):
            if self.first_actions([key])[0] is not None:
                return bool(self._answers([_ask(key, "Action", "DoAction", GLib.Variant("(i)", (0,)))], 8)[0])
            inside = [child for child in self.load(self._children([key])[0]) if child.role in (43, 62)]
            if not inside:
                return False
            key = inside[0].key
        return False

    def focus(self, key: Key) -> bool:
        return bool(self._answers([_ask(key, "Component", "GrabFocus")])[0])

    def set_text(self, key: Key, text: str) -> bool:
        return bool(self._answers([_ask(key, "EditableText", "SetTextContents", GLib.Variant("(s)", (text,)))])[0])

    def set_number(self, key: Key, value: float) -> bool:
        args = GLib.Variant("(ssv)", (_A + "Value", "CurrentValue", GLib.Variant("d", value)))
        return self.bus.ask_many([Ask(key[0], key[1], PROPERTIES, "Set", args)])[0] is not None

    def scroll_into_view(self, key: Key, x: int, y: int) -> bool:
        """Scroll so that the element lands at this spot of the window, or anywhere visible."""
        if self._answers([_ask(key, "Component", "ScrollToPoint", GLib.Variant("(uii)", (1, x, y)))])[0]:
            return True
        return bool(self._answers([_ask(key, "Component", "ScrollTo", GLib.Variant("(u)", (6,)))])[0])
