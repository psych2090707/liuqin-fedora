// SPDX-License-Identifier: MIT
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const extSrc = fs.readFileSync(
    path.join(root, 'overlays/gnome-local/brightness-persist/extension.js'), 'utf8');

// Extract pure helper functions without GNOME Shell resource imports.
const body = extSrc
    .replace(/^import .*$/gm, '')
    .replace(/^export default class[\s\S]*$/m, '')
    .replace(/^export function /gm, 'function ') +
    '\nreturn {sanitizeMonitorId, patchBrightnessManager};\n';
const {sanitizeMonitorId, patchBrightnessManager} = new Function(body)();

// 1. Null metadata sanitized to 'unknown'
const id = {_vendor: null, _product: null, _serial: null, _colorMode: 'default', _connector: 'DSI-1'};
sanitizeMonitorId(id);
assert.deepEqual(id, {
    _vendor: 'unknown',
    _product: 'unknown',
    _serial: 'unknown',
    _colorMode: 'default',
    _connector: 'DSI-1',
});

// 2. Round-trip save & restore on EDID-less DSI monitor
let persisted = [];
const fakeLogicalMonitor = {
    get_monitors: () => [{
        get_vendor: () => null,
        get_product: () => null,
        get_serial: () => null,
        get_color_mode_string: () => 'default',
        get_connector: () => 'DSI-1',
    }],
};
const fakeScale = {monitor: fakeLogicalMonitor, value: 0.85};
const bm = {
    _monitorScales: new Map([[fakeLogicalMonitor, fakeScale]]),
    _getState() {
        return persisted.map(([v, p, s, cm, c, b]) => ({
            id: {_vendor: v, _product: p, _serial: s, _colorMode: cm, _connector: c},
            brightness: b,
        }));
    },
    _setState(values) {
        for (const {id: mid, brightness} of values) {
            for (const f of [mid._vendor, mid._product, mid._serial, mid._colorMode, mid._connector])
                assert.equal(typeof f, 'string', 'GVariant a(sssssd) requires non-null strings');
            persisted = [[mid._vendor, mid._product, mid._serial, mid._colorMode, mid._connector, brightness]];
        }
    },
    _getSavedBrightnesses() {
        return new Map([[fakeLogicalMonitor, -1.0]]);
    },
};

const unpatch = patchBrightnessManager(bm);
assert.ok(unpatch);
// Save with null vendor/product/serial
bm._setState([{
    id: {_vendor: null, _product: null, _serial: null, _colorMode: 'default', _connector: 'DSI-1'},
    brightness: 0.42,
}]);
assert.deepEqual(persisted, [['unknown', 'unknown', 'unknown', 'default', 'DSI-1', 0.42]]);

// Lookup restores 0.42
const map = bm._getSavedBrightnesses([fakeLogicalMonitor]);
assert.equal(map.get(fakeLogicalMonitor), 0.42);

// Re-patching after fresh start applies saved value to scale
unpatch();
fakeScale.value = 1.0;
const unpatch2 = patchBrightnessManager(bm);
assert.equal(fakeScale.value, 0.42);
unpatch2();

console.log('brightness-persist unit tests passed');
