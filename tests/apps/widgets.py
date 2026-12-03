"""A normal GTK 4 window with the usual widgets. It writes down what actually changed."""

import json
import sys

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, Gtk  # noqa: E402

record = open(sys.argv[1], "a", buffering=1)
options = dict(arg.split("=", 1) for arg in sys.argv[2:])


def log(kind, **data):
    record.write(json.dumps({"kind": kind, **data}) + "\n")


def labelled(text, widget):
    box = Gtk.Box(spacing=8)
    label = Gtk.Label(label=text, mnemonic_widget=widget)
    widget.update_relation([Gtk.AccessibleRelation.LABELLED_BY], [Gtk.AccessibleList.new_from_list([label])])
    box.append(label)
    widget.set_hexpand(True)
    box.append(widget)
    return box


def activate(app):
    window = Gtk.ApplicationWindow(application=app, title=options.get("title", "Widgets"))
    window.set_default_size(520, 620)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)

    name = Gtk.Entry()
    name.connect("changed", lambda w: log("name", value=w.get_text()))
    box.append(labelled("Name", name))

    secret = Gtk.PasswordEntry()
    secret.connect("changed", lambda w: log("secret", value=w.get_text()))
    box.append(labelled("Secret", secret))

    button = Gtk.Button(label="Press me")
    button.connect("clicked", lambda w: log("pressed"))
    box.append(button)

    agree = Gtk.CheckButton(label="Agree")
    agree.connect("toggled", lambda w: log("agree", value=w.get_active()))
    box.append(agree)

    colour = Gtk.DropDown.new_from_strings(["Red", "Green", "Blue"])
    colour.connect("notify::selected", lambda w, _: log("colour", value=w.get_selected()))
    box.append(labelled("Colour", colour))

    level = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
    level.connect("value-changed", lambda w: log("level", value=w.get_value()))
    box.append(labelled("Level", level))

    menu = Gio.Menu()
    for text in ("First choice", "Second choice"):
        action = Gio.SimpleAction.new(text.split()[0].lower(), None)
        action.connect("activate", lambda a, _: log("menu", value=a.get_name()))
        app.add_action(action)
        menu.append(text, f"app.{action.get_name()}")
    box.append(Gtk.MenuButton(label="Options", menu_model=menu))

    notes = Gtk.TextView(vexpand=True)
    notes.update_property([Gtk.AccessibleProperty.LABEL], ["Notes"])
    notes.get_buffer().connect("changed", lambda b: log("notes", value=b.get_text(b.get_start_iter(), b.get_end_iter(), False)))
    box.append(Gtk.ScrolledWindow(child=notes, has_frame=True))

    off = Gtk.Button(label="Not now", sensitive=False)
    box.append(off)

    window.set_child(box)
    window.connect("map", lambda w: log("ready"))
    window.present()


app = Gtk.Application(application_id=options.get("id", "local.test.Widgets"), flags=0)
app.connect("activate", activate)
app.run([])
