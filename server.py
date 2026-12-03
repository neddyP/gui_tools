#!/usr/bin/python3 -I
"""gui_tools: gives Claude Code eyes and hands on this GNOME desktop. Claude Code starts this program by itself."""

import os
import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gui_tools import __version__  # noqa: E402
from gui_tools.mcp import Server  # noqa: E402
from gui_tools.tools import INSTRUCTIONS, Toolbox  # noqa: E402


def main():
    # Only protocol messages may reach Claude Code. Anything else that prints goes to the error log instead.
    outfile = os.fdopen(os.dup(1), "wb", buffering=0)
    os.dup2(2, 1)
    toolbox = Toolbox()

    def leave(*_):
        toolbox.close()  # let go of the mouse and keyboard before anything else
        os._exit(0)

    signal.signal(signal.SIGTERM, leave)
    signal.signal(signal.SIGINT, leave)
    Server("gui_tools", __version__, INSTRUCTIONS, toolbox.tools()).serve(sys.stdin.buffer, outfile)
    leave()


if __name__ == "__main__":
    main()
