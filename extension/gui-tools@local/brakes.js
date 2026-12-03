// The brakes: who is in control, whose hand is on the mouse, and how to stop.
//
// "Controller" is the one program (our server) that asked to drive the desktop.
// "Handle" is GNOME's own object for a remote-control session. Stopping a handle cuts
// the connection inside GNOME, so a stop works even if the server hangs or misbehaves.

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const STOP_KEY = '<Control>Escape';
const COLLECT_LIMIT_MS = 5000;
const CRASH_GRACE_MS = 300;

// Why Claude is stopped, or null. Kept outside the class because the lock screen
// switches extensions off and on again, and a stop has to survive that.
let stopReason = null;

const now = () => GLib.get_monotonic_time() / 1000;

export class Brakes {
    // emit(signalName, text) tells the server, changed() redraws the indicator.
    constructor(emit, changed) {
        this._emit = emit;
        this._changed = changed;
        this._controller = null;
        this._humanHasMouse = true;
        this._lastHuman = now();
        this._timers = new Set();
    }

    enable() {
        this._stopKey = global.display.grab_accelerator(STOP_KEY,
            Meta.KeyBindingFlags.NON_MASKABLE | Meta.KeyBindingFlags.IGNORE_AUTOREPEAT);
        this._stopKeyName = Meta.external_binding_name_for_action(this._stopKey);
        Main.wm.allowKeybinding(this._stopKeyName, Shell.ActionMode.ALL);
        global.display.connectObject('accelerator-activated', (_display, action) => {
            if (action === this._stopKey)
                this.stop('Ctrl+Esc');
        }, this);
        global.backend.connectObject('last-device-changed',
            (_backend, device) => this._deviceUsed(device), this);
        global.backend.get_remote_access_controller()?.connectObject('new-handle',
            (_controller, handle) => this._handleOpened(handle), this);
    }

    disable() {
        this._release();
        for (const id of this._timers)
            GLib.source_remove(id);
        this._timers.clear();
        global.display.disconnectObject(this);
        global.backend.disconnectObject(this);
        global.backend.get_remote_access_controller()?.disconnectObject(this);
        global.display.ungrab_accelerator(this._stopKey);
        Main.wm.allowKeybinding(this._stopKeyName, Shell.ActionMode.NONE);
    }

    get stopped() {
        return stopReason;
    }

    get active() {
        return this._controller !== null;
    }

    get paused() {
        return this._controller?.paused ?? false;
    }

    // How many devices are known to be Claude's own. Mouse and keyboard make two.
    get hands() {
        return this._controller?.devices.size ?? 0;
    }

    get label() {
        return this._controller?.label ?? null;
    }

    // Milliseconds since the user last touched the mouse or keyboard. Claude's own input does not count.
    get humanIdle() {
        if (this._humanHasMouse)
            this._lastHuman = now() - global.backend.get_core_idle_monitor().get_idletime();
        return Math.max(0, Math.round(now() - this._lastHuman));
    }

    // ---- taking and giving back control ----

    begin(sender, label) {
        if (stopReason)
            throw new Error(`stopped by the user (${stopReason})`);
        if (this._controller && this._controller.sender !== sender)
            throw new Error(`busy: ${this._controller.label} is in control`);
        this._release();
        this.humanIdle;  // read GNOME's idle clock now, because Claude's own input is about to reset it
        const controller = this._controller = {
            sender, label,
            handles: new Set(),
            devices: new Set(),
            collecting: true,
            learning: false,
            paused: false,
        };
        controller.watch = Gio.bus_watch_name_on_connection(Gio.DBus.session, sender,
            Gio.BusNameWatcherFlags.NONE, null, () => {
                if (this._controller === controller)
                    this._release();
            });
        this._later(COLLECT_LIMIT_MS, () => (controller.collecting = false));
        this._changed();
    }

    // The controller's remote session is open: from here on, new sessions are someone else's.
    armed(sender) {
        this._mustControl(sender).collecting = false;
    }

    // While learning, every virtual device that moves is taken to be the controller's own hand.
    learn(sender, on) {
        this._mustControl(sender).learning = on;
    }

    end(sender) {
        this._mustControl(sender);
        this._release();
    }

    stop(reason) {
        const first = !stopReason;
        stopReason ??= reason;
        this._release();
        if (first)
            this._emit('Stopped', stopReason);
        this._changed();
    }

    // Only the pill calls this. There is deliberately no message for it.
    clear() {
        if (!stopReason)
            return;
        stopReason = null;
        this._emit('Cleared', '');
        this._changed();
    }

    _mustControl(sender) {
        if (this._controller?.sender !== sender)
            throw new Error(stopReason ? `stopped by the user (${stopReason})` : 'you are not in control');
        return this._controller;
    }

    _release() {
        const controller = this._controller;
        if (!controller)
            return;
        this._controller = null;
        Gio.bus_unwatch_name(controller.watch);
        for (const handle of controller.handles)
            handle.stop();
        this._changed();
    }

    // ---- noticing things ----

    _handleOpened(handle) {
        const controller = this._controller;
        if (!controller?.collecting)
            return;
        controller.handles.add(handle);
        handle.connect('stopped', () => {
            controller.handles.delete(handle);
            if (this._controller !== controller)
                return;
            // Nobody called end(). Either the server just died, or the user clicked GNOME's
            // orange sharing button. Wait a moment to see whether the server is still there.
            this._later(CRASH_GRACE_MS, () => {
                if (this._controller === controller)
                    this.stop('the sharing button in the top bar');
            });
        });
    }

    _deviceUsed(device) {
        const controller = this._controller;
        if (controller?.learning && !device.get_device_node())
            controller.devices.add(device);

        if (controller?.devices.has(device)) {
            this._humanHasMouse = false;
            if (controller.paused) {
                controller.paused = false;
                this._changed();
            }
            return;
        }

        this._humanHasMouse = true;
        this._lastHuman = now();
        if (controller && !controller.paused) {
            controller.paused = true;
            this._emit('Human', device.get_device_name() ?? 'input device');
            this._changed();
        }
    }

    _later(ms, action) {
        const id = GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
            this._timers.delete(id);
            action();
            return GLib.SOURCE_REMOVE;
        });
        this._timers.add(id);
    }
}
