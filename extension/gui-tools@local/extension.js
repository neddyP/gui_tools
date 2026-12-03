// Claude GUI tools: the part that has to live inside GNOME.
//
// It answers messages on the user's private session bus. Everything clever happens in the
// Python server outside. This stays small because a bug in here could disturb the desktop.

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import St from 'gi://St';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import {PACKAGE_VERSION} from 'resource:///org/gnome/shell/misc/config.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

import {Brakes} from './brakes.js';
import {Indicator} from './indicator.js';
import * as Windows from './windows.js';

const VERSION = 1;
const NAME = 'local.GuiTools';
const PATH = '/local/GuiTools';
const CLIPBOARD = St.ClipboardType.CLIPBOARD;
const CLIPBOARD_LIMIT_MS = 3000;

// method: [types it takes, types it returns]
const METHODS = {
    State: ['', 's'],
    Windows: ['', 's'],
    WindowOp: ['tss', ''],
    Begin: ['s', ''],
    Armed: ['', ''],
    Learn: ['b', ''],
    End: ['', ''],
    Stop: ['s', ''],  // anyone may stop Claude. Nobody can un-stop it by message
    CommitText: ['s', 'b'],
    ClipboardTypes: ['', 'as'],
    ClipboardGet: ['s', 'ay'],
    ClipboardSet: ['say', ''],
    Apps: ['s', 's'],
    Launch: ['s', ''],
};
const SIGNALS = ['Stopped', 'Cleared', 'Human'];

const splitTypes = types => types.match(/a?[a-z]/g) ?? [];
const INTERFACE = `<node><interface name="local.GuiTools1">
${Object.entries(METHODS).map(([name, [takes, returns]]) => `<method name="${name}">
${splitTypes(takes).map(type => `<arg type="${type}" direction="in"/>`).join('')}
${splitTypes(returns).map(type => `<arg type="${type}" direction="out"/>`).join('')}</method>`).join('')}
${SIGNALS.map(name => `<signal name="${name}"><arg type="s"/></signal>`).join('')}
</interface></node>`;

export default class GuiToolsExtension extends Extension {
    enable() {
        this._indicator = new Indicator(() => this._pillClicked());
        this._brakes = new Brakes(
            (signal, text) => this._service?.emit_signal(signal, new GLib.Variant('(s)', [text])),
            () => this._indicator?.update(this._brakes));
        this._brakes.enable();
        this._indicator.update(this._brakes);

        const handlers = this._handlers();
        const answers = {};
        for (const [name, [, returns]] of Object.entries(METHODS)) {
            answers[`${name}Async`] = (args, invocation) =>
                this._answer(handlers[name], args, returns, invocation);
        }
        this._service = Gio.DBusExportedObject.wrapJSObject(INTERFACE, answers);
        this._service.export(Gio.DBus.session, PATH);
        this._owner = Gio.bus_own_name_on_connection(Gio.DBus.session, NAME, Gio.BusNameOwnerFlags.NONE, null, null);
    }

    // Also runs when the screen locks, which is exactly when control must end.
    disable() {
        this._brakes.disable();
        Gio.bus_unown_name(this._owner);
        this._service.unexport();
        this._service = null;
        this._indicator.destroy();
        this._indicator = null;
        this._brakes = null;
    }

    _pillClicked() {
        if (this._brakes.stopped)
            this._brakes.clear();
        else
            this._brakes.stop('the pill in the top bar');
    }

    async _answer(handler, args, returns, invocation) {
        try {
            const result = await handler(args, invocation.get_sender());
            invocation.return_value(returns ? new GLib.Variant(`(${returns})`, [result]) : null);
        } catch (error) {
            invocation.return_dbus_error('local.GuiTools1.Error', error.message ?? String(error));
        }
    }

    _handlers() {
        const brakes = this._brakes;
        const clipboard = St.Clipboard.get_default();
        return {
            State: () => JSON.stringify({
                version: VERSION,
                shell: PACKAGE_VERSION,
                stopped: brakes.stopped,
                active: brakes.active,
                paused: brakes.paused,
                controller: brakes.label,
                hands: brakes.hands,
                human_idle_ms: brakes.humanIdle,
                pill: this._indicator.rect,
                pointer: global.get_pointer(),
                focus: global.display.get_focus_window()?.get_id() ?? null,
                im_focus: !!Main.inputMethod.currentFocus,
                overview: Main.overview.visible,
                modal: Main.modalCount > 0,
                workspace: global.workspace_manager.get_active_workspace_index(),
                workspaces: global.workspace_manager.get_n_workspaces(),
            }),
            Windows: () => JSON.stringify(Windows.list()),
            WindowOp: ([id, operation, args]) => Windows.operate(id, operation, JSON.parse(args)),

            Begin: ([label], sender) => brakes.begin(sender, label),
            Armed: (_, sender) => brakes.armed(sender),
            Learn: ([on], sender) => brakes.learn(sender, on),
            End: (_, sender) => brakes.end(sender),
            Stop: ([reason]) => brakes.stop(reason),

            // The route GNOME's on-screen keyboard uses. Works for any character.
            CommitText: ([text]) => {
                if (!Main.inputMethod.currentFocus)
                    return false;
                Main.inputMethod.commit(text);
                return true;
            },

            ClipboardTypes: () => clipboard.get_mimetypes(CLIPBOARD),
            ClipboardGet: ([type]) => readClipboard(clipboard, type),
            ClipboardSet: ([type, data]) => clipboard.set_content(CLIPBOARD, type, new GLib.Bytes(data)),

            Apps: ([query]) => {
                const words = query.toLowerCase().split(/\s+/).filter(Boolean);
                const system = Shell.AppSystem.get_default();
                const running = new Set(system.get_running().map(app => app.get_id()));
                return JSON.stringify(system.get_installed()
                    .filter(info => info.should_show())
                    .map(info => ({id: info.get_id(), name: info.get_display_name(), running: running.has(info.get_id())}))
                    .filter(app => words.every(word => `${app.name} ${app.id}`.toLowerCase().includes(word))));
            },
            Launch: ([json]) => {
                const {app: id, uri, new_window: fresh} = JSON.parse(json);
                const context = global.create_app_launch_context(0, -1);
                const app = id ? Shell.AppSystem.get_default().lookup_app(id) : null;
                if (id && !app)
                    throw new Error(`there is no app ${id}`);
                Main.overview.hide();
                if (!app)
                    Gio.AppInfo.launch_default_for_uri(uri, context);
                else if (uri)
                    app.get_app_info().launch_uris([uri], context);
                else if (fresh && app.can_open_new_window())
                    app.open_new_window(-1);
                else
                    app.activate();
            },
        };
    }
}

function readClipboard(clipboard, type) {
    if (!clipboard.get_mimetypes(CLIPBOARD).includes(type))
        throw new Error(`the clipboard holds no ${type}`);
    return new Promise((resolve, reject) => {
        const timer = GLib.timeout_add_once(GLib.PRIORITY_DEFAULT, CLIPBOARD_LIMIT_MS,
            () => reject(new Error('the app that owns the clipboard did not answer')));
        clipboard.get_content(CLIPBOARD, type, (_clipboard, bytes) => {
            GLib.source_remove(timer);
            resolve(bytes?.toArray() ?? new Uint8Array());
        });
    });
}
