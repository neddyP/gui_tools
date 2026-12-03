"""A plain window that writes down every mouse and key event it receives. It is the referee for input tests."""

import json
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk  # noqa: E402

record = open(sys.argv[1], "a", buffering=1)
options = dict(arg.split("=", 1) for arg in sys.argv[2:])
T = Gdk.EventType


def log(kind, **data):
    record.write(json.dumps({"kind": kind, **data}) + "\n")


def on_event(controller, _):
    event = controller.get_current_event()  # PyGObject hands the signal an empty event
    kind = event.get_event_type()
    mods = int(event.get_modifier_state())
    if kind in (T.MOTION_NOTIFY, T.BUTTON_PRESS, T.BUTTON_RELEASE):
        _, x, y = event.get_position()
        if kind == T.MOTION_NOTIFY:
            log("motion", x=x, y=y, mods=mods)
        else:
            log("press" if kind == T.BUTTON_PRESS else "release", button=event.get_button(), x=x, y=y, mods=mods, time=event.get_time())
    elif kind in (T.KEY_PRESS, T.KEY_RELEASE):
        name = Gdk.keyval_name(event.get_keyval())
        log("key" if kind == T.KEY_PRESS else "keyup", name=name, mods=mods, time=event.get_time())
    elif kind == T.SCROLL:
        dx, dy = event.get_deltas()
        log("scroll", dx=dx, dy=dy, mods=mods, direction=event.get_direction().value_nick)
    return False


def activate(app):
    window = Gtk.ApplicationWindow(application=app, title=options.get("title", "Recorder"), decorated=False)
    window.set_default_size(*map(int, options.get("size", "640x480").split("x")))
    controller = Gtk.EventControllerLegacy()
    controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    controller.connect("event", on_event)
    window.add_controller(controller)
    label = Gtk.Label(label=options.get("title", "Recorder"))
    window.set_child(label)

    def move(widget, clock, start=[None]):  # redraw on every frame for a fixed time, then stand still
        start[0] = start[0] or clock.get_frame_time()
        passed = (clock.get_frame_time() - start[0]) / 1e6
        widget.set_label(f"moving {passed:.3f}")
        if passed > float(options["animate"]):
            log("still")
            return False
        return True

    if "animate" in options:
        label.add_tick_callback(move)
    window.connect("notify::is-active", lambda w, _: log("active", on=w.is_active()))
    if options.get("fullscreen") == "1":
        window.fullscreen()
    window.connect("map", lambda w: log("ready"))
    window.present()


app = Gtk.Application(application_id=options.get("id", "local.test.Recorder"), flags=0)
app.connect("activate", activate)
app.run([])
