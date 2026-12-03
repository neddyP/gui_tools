"""A plain-text diary of everything Claude did, for the user to read."""

import os
import re
import time
from pathlib import Path

_FULL = 2_000_000  # bytes. Then the old file is kept once, as actions.log.1


def default_path() -> Path:
    state = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state"
    return Path(state) / "gui_tools/actions.log"


class ActionLog:
    def __init__(self, path: Path):
        self.path = path

    def write(self, tool: str, outcome: str, failed: bool, seconds: float):
        """One line per action. A diary that cannot be written must never stop the work."""
        line = re.sub(r"\s+", " ", outcome).strip()
        line = line if len(line) <= 600 else line[:599] + "…"
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        entry = f"{stamp}  {tool:<12} {'NOT DONE: ' if failed else ''}{line}  ({seconds:.1f} s)\n"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if self.path.exists() and self.path.stat().st_size > _FULL:
                self.path.replace(self.path.with_name(self.path.name + ".1"))
            with open(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8") as file:
                file.write(entry)
        except OSError:
            pass
