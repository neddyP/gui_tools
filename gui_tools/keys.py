"""Turn key names and text into what GNOME understands ("keysyms", the number of each key).

Names come from xkbcommon, the keyboard library every Linux desktop already uses,
plus a few friendly spellings such as "esc" and "win".
"""

import ctypes
import difflib
import re
from typing import NamedTuple

from .errors import ToolError

_xkb = ctypes.CDLL("libxkbcommon.so.0")
_xkb.xkb_keysym_from_name.argtypes = [ctypes.c_char_p, ctypes.c_int]
_xkb.xkb_keysym_from_name.restype = ctypes.c_uint32
_ANY_CASE = 1

CTRL, SHIFT, ALT, SUPER, ALTGR = 0xFFE3, 0xFFE1, 0xFFE9, 0xFFEB, 0xFE03
RETURN, TAB, DELETE, CAPS_LOCK = 0xFF0D, 0xFF09, 0xFFFF, 0xFFE5

_MODIFIERS = {
    "ctrl": CTRL, "control": CTRL, "shift": SHIFT, "alt": ALT, "option": ALT, "altgr": ALTGR,
    "super": SUPER, "win": SUPER, "windows": SUPER, "cmd": SUPER, "command": SUPER, "meta": SUPER,
}  # fmt: skip
_ALIASES = {
    "enter": "Return", "esc": "Escape", "del": "Delete", "ins": "Insert", "bksp": "BackSpace",
    "pgup": "Page_Up", "pageup": "Page_Up", "pgdn": "Page_Down", "pagedown": "Page_Down",
    "printscreen": "Print", "prtsc": "Print", "capslock": "Caps_Lock", "arrowup": "Up", "arrowdown": "Down",
    "arrowleft": "Left", "arrowright": "Right", "volumeup": "XF86AudioRaiseVolume",
    "volumedown": "XF86AudioLowerVolume", "mute": "XF86AudioMute", "playpause": "XF86AudioPlay",
}  # fmt: skip
_COMMON = [
    "Return", "Escape", "Tab", "BackSpace", "Delete", "Insert", "Home", "End", "Page_Up", "Page_Down",
    "Up", "Down", "Left", "Right", "space", "Menu", "Print", *(f"F{n}" for n in range(1, 13)), *_MODIFIERS, *_ALIASES,
]  # fmt: skip


class Chord(NamedTuple):
    """Modifiers held down while one key is tapped."""

    mods: tuple
    key: int


def parse(text: str) -> list[Chord]:
    """ "ctrl+s" or "Down Down Return" -> chords, in order."""
    tokens = re.sub(r"\s*\+\s*", "+", text.strip()).split()
    if not tokens:
        raise ToolError('No key given. Examples: "Return", "ctrl+s", "alt+Tab", "Down Down Return".')
    return [_chord(token) for token in tokens]


def modifiers(text: str) -> tuple:
    """ "ctrl+shift" -> the keys to hold during a click."""
    return tuple(_modifier(name) for name in re.split(r"[+\s]+", text.strip()) if name)


def _chord(token: str) -> Chord:
    if token == "+" or token.endswith("++"):
        names, key = [name for name in token.split("+") if name], "+"
    else:
        *names, key = token.split("+")
    mods = tuple(_modifier(name) for name in names)
    if len(key) == 1 and mods:
        key = key.lower()  # ctrl+A means the A key with Ctrl, not Ctrl+Shift+A
    return Chord(mods, _MODIFIERS.get(key.lower()) or _keysym(key))


def _modifier(name: str) -> int:
    if name.lower() in _MODIFIERS:
        return _MODIFIERS[name.lower()]
    raise ToolError(f'"{name}" is not a modifier. Use ctrl, shift, alt, super or altgr, then the key last, as in "ctrl+s".')


def _keysym(name: str) -> int:
    if len(name) == 1:
        return _char(name)
    sym = _xkb.xkb_keysym_from_name(_ALIASES.get(name.lower(), name).encode(), _ANY_CASE)
    if sym:
        return sym
    close = difflib.get_close_matches(name, _COMMON, 1, 0.5)
    raise ToolError(f'Unknown key "{name}".' + (f' Did you mean "{close[0]}"?' if close else ""))


def _char(ch: str) -> int:
    code = ord(ch)
    return code if 0x20 <= code <= 0x7E or 0xA0 <= code <= 0xFF else 0x01000000 + code


def steps(text: str) -> list[tuple]:
    """Split text into typing steps.

    ("keys", s)    plain characters, typed as real key presses
    ("insert", s)  contains characters no US key makes, so GNOME inserts it as a whole
    ("key", sym)   Return or Tab
    """
    result = []
    for part in re.split(r"(\n|\t)", text.replace("\r\n", "\n").replace("\r", "\n")):
        if part == "\n":
            result.append(("key", RETURN))
        elif part == "\t":
            result.append(("key", TAB))
        elif part:
            if any(ord(ch) < 0x20 or 0x7F <= ord(ch) < 0xA0 for ch in part):
                raise ToolError("The text contains invisible control characters. Use press_key for special keys.")
            result.append(("keys" if part.isascii() else "insert", part))
    return result
