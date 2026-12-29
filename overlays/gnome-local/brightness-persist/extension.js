// SPDX-License-Identifier: MIT
// GNOME Shell 51 BrightnessManager calls monitor.get_vendor()/get_product()/get_serial(),
// which return null for EDID-less internal DSI panels (Xiaomi Pad 6 Pro), causing
// GLib.Variant('a(sssssd)', ...) in _setState() to throw and preventing persistence.
// Wrapping _setState/_getSavedBrightnesses at runtime avoids fragile G_RESOURCE_OVERLAYS
// shadowing across GNOME Shell 51.x minor updates.
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

export function sanitizeMonitorId(id) {
    if (!id || typeof id !== 'object')
        return id;
    if (id._vendor == null)
        id._vendor = 'unknown';
    if (id._product == null)
        id._product = 'unknown';
    if (id._serial == null)
        id._serial = 'unknown';
    if (id._colorMode == null)
        id._colorMode = 'unknown';
    if (id._connector == null)
        id._connector = 'unknown';
    return id;
}

export function patchBrightnessManager(bm) {
    if (!bm || bm._liuqinOrigSetState)
        return null;

    const origSetState = bm._setState;
    const origGetSaved = bm._getSavedBrightnesses;
    if (typeof origSetState !== 'function' || typeof origGetSaved !== 'function')
        return null;

    bm._liuqinOrigSetState = origSetState;
    bm._liuqinOrigGetSaved = origGetSaved;

    bm._setState = function (values) {
        const normalized = [...values].map(entry => {
            if (entry && entry.id)
                sanitizeMonitorId(entry.id);
            return entry;
        });
        return origSetState.call(this, normalized);
    };

    bm._getSavedBrightnesses = function (monitors) {
        const map = new Map();
        const saved = typeof this._getState === 'function' ? this._getState() : [];

        for (const logicalMonitor of monitors) {
            const mon = logicalMonitor.get_monitors?.()[0];
            const vendor = mon?.get_vendor?.() ?? 'unknown';
            const product = mon?.get_product?.() ?? 'unknown';
            const serial = mon?.get_serial?.() ?? 'unknown';
            const colorMode = mon?.get_color_mode_string?.() ?? 'unknown';
            const connector = mon?.get_connector?.() ?? 'unknown';

            const exact = saved.find(s =>
                s?.id &&
                (s.id._vendor ?? 'unknown') === vendor &&
                (s.id._product ?? 'unknown') === product &&
                (s.id._serial ?? 'unknown') === serial &&
                (s.id._colorMode ?? 'unknown') === colorMode &&
                (s.id._connector ?? 'unknown') === connector);
            const relaxed = exact ?? saved.find(s =>
                s?.id &&
                (s.id._vendor ?? 'unknown') === vendor &&
                (s.id._product ?? 'unknown') === product &&
                (s.id._serial ?? 'unknown') === serial &&
                (s.id._colorMode ?? 'unknown') === colorMode);

            map.set(logicalMonitor, relaxed ? relaxed.brightness : -1.0);
        }

        return map;
    };

    // Restore any already-saved brightness now that EDID-less lookup works.
    if (bm._monitorScales && typeof bm._getSavedBrightnesses === 'function') {
        const monitors = [...bm._monitorScales.values()].map(s => s.monitor);
        const restored = bm._getSavedBrightnesses(monitors);
        for (const scale of bm._monitorScales.values()) {
            const val = restored.get(scale.monitor);
            if (typeof val === 'number' && val >= 0)
                scale.value = val;
        }
    }

    return () => {
        if (bm._liuqinOrigSetState) {
            bm._setState = bm._liuqinOrigSetState;
            delete bm._liuqinOrigSetState;
        }
        if (bm._liuqinOrigGetSaved) {
            bm._getSavedBrightnesses = bm._liuqinOrigGetSaved;
            delete bm._liuqinOrigGetSaved;
        }
    };
}

export default class LiuqinBrightnessPersistExtension extends Extension {
    enable() {
        this._restore = patchBrightnessManager(Main.brightnessManager);
    }

    disable() {
        if (this._restore) {
            this._restore();
            this._restore = null;
        }
    }
}
