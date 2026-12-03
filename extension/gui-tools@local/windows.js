// Listing and arranging windows, which GNOME does not let outside programs do.

import Meta from 'gi://Meta';
import Shell from 'gi://Shell';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const KINDS = {
    [Meta.WindowType.NORMAL]: 'window',
    [Meta.WindowType.DIALOG]: 'dialog',
    [Meta.WindowType.MODAL_DIALOG]: 'dialog',
    [Meta.WindowType.UTILITY]: 'window',
};
const DESKTOP_ICONS = 'com.rastersoft.ding';  // Ubuntu draws the desktop icons as a window

const box = r => [r.x, r.y, r.width, r.height];

// A window is listed a moment before it has anything to show. Its size is 0 until then.
const isReal = window => KINDS[window.get_window_type()] && !window.is_override_redirect() &&
    window.get_compositor_private() && window.get_frame_rect().width > 0 &&
    window.get_wm_class() !== DESKTOP_ICONS;

// Front window first.
export function list() {
    const tracker = Shell.WindowTracker.get_default();
    const windows = global.display.list_all_windows().filter(isReal);
    return global.display.sort_windows_by_stacking(windows).reverse().map(window => {
        const app = tracker.get_window_app(window);
        return {
            id: window.get_id(),
            title: window.get_title() ?? '',
            app: app?.get_name() ?? window.get_wm_class() ?? '',
            app_id: app?.get_id() ?? '',
            wm_class: window.get_wm_class() ?? '',
            pid: window.get_pid(),
            kind: KINDS[window.get_window_type()],
            parent: window.get_transient_for()?.get_id() ?? null,
            frame: box(window.get_frame_rect()),
            buffer: box(window.get_buffer_rect()),
            monitor: window.get_monitor(),
            workspace: window.is_on_all_workspaces() ? -1 : window.get_workspace()?.index() ?? -1,
            focused: window.has_focus(),
            minimized: window.minimized,
            maximized: window.is_maximized(),
            fullscreen: window.is_fullscreen(),
            x11: window.get_client_type() === Meta.WindowClientType.X11,
            a11y: [window.a11y_dbus_name ?? '', window.a11y_object_path ?? ''],
        };
    });
}

export function operate(id, operation, args) {
    const window = global.display.list_all_windows().find(w => w.get_id() === id);
    if (!window)
        throw new Error(`there is no window ${id}`);
    const actions = {
        focus() {
            if (window.minimized)
                window.unminimize();
            Main.activateWindow(window, global.get_current_time());
        },
        close: () => window.delete(global.get_current_time()),
        minimize: () => window.minimize(),
        maximize() {
            if (window.minimized)
                window.unminimize();
            window.maximize();
        },
        fullscreen: () => window.make_fullscreen(),
        restore() {
            if (window.minimized)
                window.unminimize();
            else if (window.is_fullscreen())
                window.unmake_fullscreen();
            else
                window.unmaximize();
        },
        move_resize() {
            if (window.is_fullscreen())
                window.unmake_fullscreen();
            if (window.get_maximize_flags())
                window.unmaximize();
            window.move_resize_frame(true, args.x, args.y, args.w, args.h);
        },
        workspace: () => window.change_workspace_by_index(args.index, true),
        monitor: () => window.move_to_monitor(args.index),
    };
    if (!actions[operation])
        throw new Error(`unknown operation ${operation}`);
    actions[operation]();
}
