# gui_tools

Gives Claude Code eyes and hands on your GNOME desktop: it can see the screen, use the mouse and keyboard, read web pages and apps by name, fill in forms, upload files, and manage windows.

## 🔧 Install (once)

1. `./install.sh`
2. Log out and back in. GNOME only loads new extensions at login.
3. Start Claude Code and say: **check gui_tools status**

Undo everything: `./uninstall.sh`

The installer changes four things: it adds a small GNOME extension, switches on accessibility (how apps share their buttons and text, not the talking screen reader), registers the server with Claude Code, and adds a permission rule so Claude does not ask before every click.

## 🛑 Your brakes

| Do this | What happens |
|---|---|
| **Ctrl+Esc** | Claude stops dead, in any app. GNOME itself cuts the connection |
| Click the pill in the top bar | Same |
| Touch the mouse or keyboard | Claude pauses. It may go on once you have been still for 2 seconds, and has to look at the screen again first |
| Lock the screen | Everything stops |

After a stop, **only your click on the red pill** lets Claude back in.

While Claude is in control you see an orange frame around the screen. Everything it does is written to `~/.local/state/gui_tools/actions.log`. Passwords show as dots.

## ⚠️ Know this

- Claude acts as **you**, logged in everywhere you are. A web page or email can contain text written to trick an AI. The brakes limit the damage, they do not remove the risk.
- Claude is told to ask before buying, sending, posting or deleting things you did not ask for, and to let you type passwords. Those are instructions, not locks.
- Don't want the "no questions asked" rule? Remove `mcp__gui_tools` from `~/.claude/settings.json`. Claude Code then asks each time.

## 🩺 If something is off

| Problem | Fix |
|---|---|
| "The extension is not running" | Log out and in. If that does not help: `gnome-extensions info gui-tools@local` |
| It cannot read a web page by name | Restart the browser. It must start after accessibility was switched on |
| It broke after an Ubuntu upgrade | The extension is made for GNOME 50. Ask Claude to update it in this folder |

## 🧱 What is where

- `server.py` and `gui_tools/`: the server (Python, nothing to install)
- `extension/`: the part that lives inside GNOME
- `docs/design.md`: why it is built this way
- `./run_tests.sh`: tests everything on a second, invisible desktop. Yours is never touched
