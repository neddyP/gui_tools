# gui_tools Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans. The user chose "go straight through", so there is no approval stop between tasks. Steps use checkbox (`- [ ]`) syntax.

**Goal:** An MCP server that lets Claude Code see and control the user's GNOME desktop, with brakes the user always holds.

**Architecture:** A dependency-free Python stdio server talks to GNOME's remote-control and screen-capture services, the accessibility bus, and a small GNOME Shell extension. The extension does only what GNOME blocks from outside: windows, brakes, indicator, special characters, clipboard, launching.

**Tech Stack:** Python 3.14 stdlib + PyGObject + GStreamer + Pillow (all preinstalled). GNOME Shell 50 extension in JavaScript. Tests: stdlib `unittest`.

**Spec:** `docs/design.md`

## Global Constraints

- No pip, npm or sudo. System `python3` only.
- Nothing except MCP messages may reach stdout.
- Never set `ScreenReaderEnabled` or `screen-reader-enabled`: it starts the talking screen reader. Only `toolkit-accessibility` may be switched on, and only by the installer.
- Tests never touch the real desktop. They run on an invisible one with its own HOME, XDG dirs, session bus and empty system bus.
- Never kill by name pattern. Track PIDs. Unmount `gvfs` and `doc` before deleting a test runtime dir.
- Input tools refuse to run without the extension. Looking does not need it.
- A hard stop can be cleared only by a click on the pill.
- Coordinates in every tool input and output are pixels of the full screenshot of a monitor.
- Extension UUID `gui-tools@local`, bus name `local.GuiTools`, path `/local/GuiTools`, interface `local.GuiTools1`.
- Timings: key combo step 12 ms; after a combo 40 ms; quiet time before acting 1.0 s, after a takeover 2.0 s; control released 20 s after the last call; wait limits never above 90 s.

## Review Focus

1. **The field was not focused when typing started** (slow page): text must still arrive whole, or the result must say it did not.
2. **A surprise dialog takes focus mid-sequence**: the next keys must not be reported as a success in the old window.
3. **The user grabs the mouse in the middle of a long type or drag**: no button or modifier may stay held down.
4. **An element ref points at something that was removed or replaced by a re-render**: refuse with "read again", never click the old spot.
5. **Two windows of one browser have the same title**: the tree that is read must belong to the window in front.

## Files

| File | One job |
|---|---|
| `server.py` | Launcher |
| `gui_tools/mcp.py` | MCP over stdio, both protocol eras, queue, cancel |
| `gui_tools/schema.py` | Check tool arguments, fill defaults, readable errors |
| `gui_tools/keys.py` | Key names to key codes, text to typing steps |
| `gui_tools/screen.py` | Monitor geometry, scaling, zoom rulers, encoding, change detection |
| `gui_tools/bus.py` | D-Bus connections, main loop thread, pipelined calls |
| `gui_tools/mutter.py` | Remote-control + capture session, live frames |
| `gui_tools/shell.py` | Client for our extension |
| `gui_tools/guard.py` | Stop, pause, lock, cancel: the one place that decides "may I?" |
| `gui_tools/a11y.py` | Accessibility tree: wake, read, search, act |
| `gui_tools/elements.py` | Refs, naming, describing elements as text |
| `gui_tools/desktop.py` | High-level actions built from the parts above |
| `gui_tools/tools.py` | Tool names, schemas, descriptions, result text |
| `gui_tools/actionlog.py` | The action log |
| `extension/gui-tools@local/*` | The GNOME extension |
| `tests/harness.py` | Invisible desktop |
| `install.sh`, `uninstall.sh`, `README.md` | Setup and plain-English guide |

## Tasks

### Task 1: Protocol + argument checks
Produces: `mcp.Tool(name, title, description, schema, handler, read_only)`, `mcp.ToolError(message)`, `mcp.Server(name, version, instructions, tools).serve(infile, outfile)`, `mcp.Call(cancelled: threading.Event)`, `mcp.text(str)`, `mcp.image(bytes, mime)`, `schema.check(schema, value) -> dict`.
- [ ] Tests `tests/test_mcp.py`: discover answers `2026-07-28`; unknown modern version gives `-32022` with `supported`; modern request without `_meta` before a handshake gives `-32602`; `initialize` with `2025-06-18` echoes it, with an unknown one answers `2025-11-25`; `tools/list` order is stable; unknown tool gives `-32602`; bad argument gives `isError` naming the argument; handler crash gives `isError`, server survives; calls run in order; a cancelled call sends nothing; garbage line gives `-32700` and the next line still works; end of input exits within 1 s even while a tool runs.
- [ ] Tests `tests/test_schema.py`: defaults, enum message lists choices, unknown key suggests the close one, `"[10, 20]"` and `"3"` are accepted where a list or number is expected.
- [ ] Implement, pass, commit.

### Task 2: Keys
Produces: `keys.parse(text) -> list[Chord(mods, key)]`, `keys.steps(text) -> list[(kind, value)]` with kinds `keys`, `insert`, `key`.
- [ ] Tests: `ctrl+s`, `ctrl++`, `Ctrl + Shift + T`, `Down Down Return`, `super`, `F5`, `esc`, unknown name suggests a close one; text with an accent becomes one `insert` run per line, newlines become Return, tabs become Tab, plain ASCII stays `keys`.
- [ ] Implement, pass, commit.

### Task 3: Screen maths and pictures
Produces: `screen.fit(w, h)`, `screen.Monitor`, `.to_stream(x, y)`, `.from_logical(x, y)`, `.to_logical(x, y)`, `screen.shot(img, mon)`, `screen.zoom(img, mon, region)`, `screen.encode(img)`, `screen.changed(a, b, mon)`.
- [ ] Tests: 1920x1080 untouched; 3440x1440 fits 2,700 tokens and 2,576 edge; round trip at 100/125/150/200% stays within 1 px; second monitor offset; zoom region out of range is clamped; change box finds a 12x12 change and ignores an identical frame.
- [ ] Implement, pass, commit.

### Task 4: Invisible desktop for tests
Produces: `harness.Desktop(monitors=["1920x1080"])` context manager with `.env`, `.run(argv)`, `.bus`, `.stop()`; `harness.DesktopTest` base class sharing one desktop per module; `tests/apps/gtk_app.py`; `tests/pages/*.html`.
- [ ] Test: starts, our extension is active, real `~/.config/dconf/user` is untouched, stop leaves no process and no mount.
- [ ] Implement, pass, commit.

### Task 5: The extension
Produces methods `State() s`, `Windows() s`, `WindowOp(s id, s op, s args) s`, `Begin(s label)`, `Armed()`, `Learn(b)`, `End()`, `CommitText(s) b`, `ClipboardGet(s) ay`, `ClipboardSet(s, ay)`, `ClipboardTypes() as`, `Apps(s) s`, `Launch(s) s`; signals `Stopped(s)`, `Human(s)`, `Cleared()`.
- [ ] Tests: window list has id, title, app, pid, rects, focus, accessibility address; each window op; Ctrl+Esc stops and the remote session is dead; stop survives `End` and `Begin`; only a click on the pill clears it; a second controller is refused; controller crash releases without a stop; another program's input raises `Human`, ours does not; text with emoji is committed; clipboard round trip for text and PNG survives `End`.
- [ ] Implement, pass, commit.

### Task 6: Control session and live picture
Produces: `mutter.Session(bus, on_closed)` with `.monitors`, `.frame(i)`, `.move`, `.button`, `.wheel`, `.key`, `.caps_lock`, `.quiet(min_quiet, limit, guard)`, `.close()`.
- [ ] Tests: frame size matches; pointer lands within 1 px at 100% and 150% and on a second monitor; `quiet` returns fast on a still screen and waits out an animation.
- [ ] Implement, pass, commit.

### Task 7: Guard and control lifecycle
Produces: `guard.Guard.check()`, `.sleep(s)`, `.ready_to_act()`, `.looked()`; `desktop.Desktop.control()`.
- [ ] Tests: pause aborts a long type within 0.3 s and leaves no key down; next act waits for quiet, then demands a fresh look; stop refuses every tool but `status`; idle release after the timeout; no extension means input refused, screenshot still works.
- [ ] Implement, pass, commit.

### Task 8: Reading the UI
Produces: `a11y.A11y.tree(window, visible_only)`, `.search(window, query)`, `.focused(window)`, `.busy(window)`; `elements.Elements.describe(...)`, `.get(ref)`.
- [ ] Tests on `form.html`, `tricky.html`, `big.html` and the GTK app: every field has a name, role, state and a point inside it; offscreen button found by query; table rows on one line; GTK menu items have names; same element keeps its ref; removed element refuses; two same-title windows read the front one; 1,500 rows visible read under 1 s.
- [ ] Implement, pass, commit.

### Task 9: Acting
Produces: `Desktop.click`, `.hover`, `.drag`, `.scroll`, `.type_text`, `.press_key`, each returning a report.
- [ ] Tests: click by ref and by coordinate; covered button refuses and names the cover; offscreen ref scrolls first; double, right and modifier clicks; drag a slider and a draggable; typing exact for ASCII, accents, emoji and multi-line; field focused late still gets all text; report names window, element and new dialogs.
- [ ] Implement, pass, commit.

### Task 10: Forms and files
Produces: `Desktop.fill_form(fields)`, `Desktop.choose_file(path)`.
- [ ] Tests: the whole `form.html` in one call reads back exactly (text, email, select, checkbox, radio, date, time, range, textarea, file with spaces and accents); wrong option lists the valid ones; save dialog.
- [ ] Implement, pass, commit.

### Task 11: Apps, windows, clipboard, waiting, batches, status
Produces: the remaining tools in `tools.py`, plus the action log.
- [ ] Tests: through the real server process, one test per tool; `do_steps` stops at the first failure; passwords are dots in the log; log file mode 0600.
- [ ] Implement, pass, commit.

### Task 12: Install, uninstall, README
- [ ] Tests in an isolated HOME: install registers the server, copies and enables the extension next to the existing ones, switches accessibility on, adds the permission rule; running it twice changes nothing; uninstall restores every one of those.
- [ ] Implement, pass, commit.

### Task 13: Prove it with the real Claude, then iterate
- [ ] `claude -p` on the invisible desktop fills a form, uploads a file, reads a dashboard, survives a cookie banner.
- [ ] Review, break, fix, repeat until a full round finds nothing.
