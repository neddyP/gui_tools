// What the user sees: a pill in the top bar and a coloured frame around every screen.

import Clutter from 'gi://Clutter';
import GObject from 'gi://GObject';
import St from 'gi://St';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';

const Pill = GObject.registerClass(
class GuiToolsPill extends PanelMenu.Button {
    _init(onClick) {
        super._init(0.5, 'Claude', true);
        this.label = new St.Label({y_align: Clutter.ActorAlign.CENTER, style_class: 'gui-tools-pill'});
        this.add_child(this.label);
        const click = new Clutter.ClickGesture();
        click.set_recognize_on_press(true);
        click.connect('recognize', onClick);
        this.add_action(click);
    }
});

export class Indicator {
    constructor(onClick) {
        this._pill = new Pill(onClick);
        this._pill.hide();
        Main.panel.addToStatusArea('gui-tools', this._pill, 0, 'right');
        this._frames = [];
        Main.layoutManager.connectObject('monitors-changed', () => this._placeFrames(), this);
        this._placeFrames();
    }

    destroy() {
        Main.layoutManager.disconnectObject(this);
        this._frames.forEach(frame => frame.destroy());
        this._pill.destroy();
    }

    update({active, paused, stopped}) {
        const look = stopped
            ? ['stopped', '■ Claude is stopped · click to allow']
            : paused
                ? ['paused', '❚❚ Claude is paused · you are driving']
                : ['active', '● Claude is in control · Ctrl+Esc to stop'];
        this._pill.label.text = look[1];
        this._pill.label.style_class = `gui-tools-pill gui-tools-${look[0]}`;
        this._pill.accessible_name = look[1];
        this._pill.visible = active || !!stopped;
        this._frames.forEach(frame => (frame.visible = active && !paused && !stopped));
    }

    // Where the pill is on screen, or null while it is hidden.
    get rect() {
        if (!this._pill.mapped)
            return null;
        const [x, y] = this._pill.get_transformed_position();
        const [w, h] = this._pill.get_transformed_size();
        return [x, y, w, h].map(Math.round);
    }

    _placeFrames() {
        const visible = this._frames[0]?.visible ?? false;
        this._frames.forEach(frame => frame.destroy());
        this._frames = Main.layoutManager.monitors.map(({x, y, width, height}) => {
            // Not reactive: the mouse goes straight through it.
            const frame = new St.Widget({style_class: 'gui-tools-frame', reactive: false, x, y, width, height, visible});
            Main.uiGroup.add_child(frame);
            return frame;
        });
    }
}
