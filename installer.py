#!/usr/bin/python3 -I
"""Installs or removes gui_tools. Touches five things, says so, and can undo every one of them."""

import ast
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
UUID, SERVER, RULE = "gui-tools@local", "gui_tools", "mcp__gui_tools"
DATA = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "gui_tools"
EXTENSION = DATA / "gnome-shell/extensions" / UUID
SETTINGS = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json"
MEMORY = STATE / "before-install.json"
SHELL, LOOK = "org.gnome.shell", "org.gnome.desktop.interface"


def run(*argv, check=True) -> str:
    result = subprocess.run(argv, capture_output=True, text=True)
    if check and result.returncode:
        sys.exit(f"FAILED: {' '.join(argv)}\n{result.stderr or result.stdout}")
    return result.stdout.strip()


def extensions() -> list:
    return ast.literal_eval(run("gsettings", "get", SHELL, "enabled-extensions").removeprefix("@as "))


def save_extensions(uuids: list):
    run("gsettings", "set", SHELL, "enabled-extensions", repr(uuids))


def check_machine():
    missing = []
    for module, package in (("Gst", "gir1.2-gstreamer-1.0"), ("GstVideo", "gir1.2-gst-plugins-base-1.0")):
        code = f"import gi; gi.require_version('{module}', '1.0'); from gi.repository import {module}"
        if subprocess.run(["/usr/bin/python3", "-c", code], capture_output=True).returncode:
            missing += ["python3-gi", package]
    if subprocess.run(["/usr/bin/python3", "-c", "import PIL"], capture_output=True).returncode:
        missing.append("python3-pil")
    if subprocess.run(["gst-inspect-1.0", "pipewiresrc"], capture_output=True).returncode:
        missing += ["gstreamer1.0-tools", "gstreamer1.0-pipewire"]
    if missing:
        sys.exit(f"Some Ubuntu packages are missing. Run this, then run the installer again:\n  sudo apt install {' '.join(dict.fromkeys(missing))}")
    if not shutil.which("claude"):
        sys.exit("The claude command was not found. Install Claude Code first.")
    shell = run("gnome-shell", "--version")
    if " 50" not in shell:
        print(f"WARNING: this was built for GNOME 50, you have {shell}. Claude may only be able to look, not touch.")


def permission(add: bool) -> bool:
    """Add or remove the rule that lets Claude use these tools without asking each time. True if something changed."""
    settings = json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {}
    allowed = settings.setdefault("permissions", {}).setdefault("allow", [])
    if (RULE in allowed) == add:
        return False
    allowed.append(RULE) if add else allowed.remove(RULE)
    if not allowed:
        del settings["permissions"]["allow"]
    if not settings["permissions"]:
        del settings["permissions"]
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    fresh = SETTINGS.with_suffix(".gui-tools-new")
    fresh.write_text(json.dumps(settings, indent=2) + "\n")
    fresh.replace(SETTINGS)
    return True


def install():
    check_machine()
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not MEMORY.exists():
        MEMORY.write_text(json.dumps({"accessibility": run("gsettings", "get", LOOK, "toolkit-accessibility")}))
    if EXTENSION.exists():
        shutil.rmtree(EXTENSION)
    shutil.copytree(HERE / "extension" / UUID, EXTENSION)
    if UUID not in extensions():
        save_extensions([*extensions(), UUID])
    print(f"1. GNOME extension installed and enabled: {EXTENSION}")
    run("gsettings", "set", LOOK, "toolkit-accessibility", "true")
    print("2. Accessibility switched on, so apps share their buttons and text. (Not the talking screen reader.)")
    run("claude", "mcp", "remove", "--scope", "user", SERVER, check=False)
    run("claude", "mcp", "add", "--scope", "user", SERVER, "--", "/usr/bin/python3", "-I", str(HERE / "server.py"))
    print("3. Registered with Claude Code as gui_tools, for all projects.")
    permission(True)
    print(f'4. Permission rule "{RULE}" added to {SETTINGS}: Claude may use these tools without asking each time.')
    print("\nNOW LOG OUT AND BACK IN ONCE. GNOME only loads new extensions at login.")
    print("Then start Claude Code and say: check gui_tools status")
    print("\nCtrl+Esc stops Claude at any time. Undo everything with uninstall.sh")


def uninstall():
    if UUID in extensions():
        save_extensions([uuid for uuid in extensions() if uuid != UUID])
    shutil.rmtree(EXTENSION, ignore_errors=True)
    print("1. GNOME extension removed. It is gone completely after the next login.")
    if MEMORY.exists():
        run("gsettings", "set", LOOK, "toolkit-accessibility", json.loads(MEMORY.read_text())["accessibility"])
        MEMORY.unlink()
        print("2. Accessibility set back to what it was before.")
    run("claude", "mcp", "remove", "--scope", "user", SERVER, check=False)
    print("3. Removed from Claude Code.")
    permission(False)
    print(f"4. Permission rule removed. Your action log is still in {STATE}")


if __name__ == "__main__":
    uninstall() if sys.argv[1:] == ["uninstall"] else install()
