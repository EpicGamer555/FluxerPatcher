// hdr-stream-fix: tone-map math, opt-in gate, preload bridge and manifest wiring (node vm).
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const patches = require('../patches/manifest.json').patches;
const src = fs.readFileSync(path.join(__dirname, '..', 'patches', 'hdr', 'hdr-tonemap.js'), 'utf8').replace(/\r\n/g, '\n');

// ---- manifest wiring ---------------------------------------------------------------------
const tm = patches.find(p => p.id === 'renderer-hdr-stream-tonemap');
assert(tm && tm.kind === 'replace');
assert(tm.target.endsWith('/assets/8aff0f9dc39ac171.js'));
assert.equal(tm.replacements.length, 2);
assert.equal(tm.replacements[0].old_count, 1);
assert.equal(tm.replacements[1].old_count, 1);
assert.equal(tm.replacements[0].old, 'bH:async function(e={}){let t,n,i;if(void 0===navigator.mediaDevices.getDisplayMedia)');
assert(tm.replacements[0].new.startsWith('bH:async function(e={}){let t,n,i;'));
assert(tm.replacements[0].new.includes(src), 'renderer patch must embed patches/hdr/hdr-tonemap.js verbatim');
assert.equal(tm.replacements[1].old, '(0,a.bH)({...t}).then(e=>this.publishAll(e,n,i))');
assert(tm.signature && tm.signature.length >= 4);

const pre = patches.find(p => p.id === 'preload-hdr-stream-fix-bridge');
assert(pre && pre.kind === 'asar-replace' && pre.inner === 'dist/preload/index.cjs');
assert.equal(pre.target, 'resources/app.asar');
const preRep = pre.replacements[0];
assert.equal(preRep.old_count, 1);
assert(preRep.new.endsWith(preRep.old), 'the preload replacement must keep the original expose call');
const preFrag = preRep.new.slice(0, preRep.new.length - preRep.old.length);
assert(preFrag.includes('fluxer-hdr-stream-fix:get'));
// the asar chain must have the preload patch last (it re-uses the archive built before it)
const asarIds = patches.filter(p => p.kind === 'asar-replace').map(p => p.id);
assert.equal(asarIds[asarIds.length - 1], 'preload-hdr-stream-fix-bridge');

const sp = patches.find(p => p.id === 'main-hdr-stream-fix-ipc').replacements[0].new;
assert(sp.includes("hdrIpc.on('fluxer-hdr-stream-fix:get'"), 'main must answer the preload channel');
assert(sp.includes("appendSwitch('disable-direct-composition-video-overlays')"));
assert(sp.includes("hdr-stream-fix.enabled"));

// ---- preload fragment: gate values from the main process --------------------------------
const bridgeVar = preFrag.match(/([A-Za-z_$][\w$]*)\.hdrStreamFix=/)[1];
const elecVar = preFrag.match(/([A-Za-z_$][\w$]*)\.ipcRenderer\.sendSync/)[1];
const startup = require('./startup_profile.cjs');
function runPreload(answer, world = {}) {
  const exposed = [];
  const bridge = {};
  const sandbox = {};
  sandbox[bridgeVar] = bridge;
  sandbox[elecVar] = {
    contextBridge: { exposeInMainWorld(name, obj) { world[name] = obj; exposed.push({ name, obj }); } },
    ipcRenderer: {
      sendSync(ch) {
        assert.equal(ch, 'fluxer-hdr-stream-fix:get');
        if (answer instanceof Error) throw answer;
        return answer;
      }
    }
  };
  vm.runInNewContext(preFrag + preRep.old, sandbox);
  assert.equal(exposed.length, 1);
  assert.equal(exposed[0].name, 'electron');
  assert.equal(exposed[0].obj, bridge);
  return bridge.hdrStreamFix;
}
assert.deepEqual({ ...runPreload({ enabled: true, electron: '44.10.0', chromium: '152.0.0' }) },
  { enabled: true, electron: '44.10.0', chromium: '152.0.0' });
assert.deepEqual({ ...runPreload(undefined) }, { enabled: false, electron: '', chromium: '' });
assert.deepEqual({ ...runPreload(new Error('no handler')) }, { enabled: false, electron: '', chromium: '' });
assert.equal(runPreload({ enabled: 'true' }).enabled, false, 'only a strict boolean arms the bridge');

// ---- tone-map module in a stub window ----------------------------------------------------
function loadModule(enabled, extras) {
  const warns = [];
  const W = Object.assign({
    console: { info() {}, warn: (...a) => warns.push(a.join(' ')) },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    setTimeout, clearTimeout, setInterval, clearInterval, Date, Math,

  }, extras || {});
  runPreload(startup(null, enabled).reply, W);
  W.window = W;
  const ctx = vm.createContext(W);
  vm.runInContext(src, ctx, { filename: 'hdr-tonemap.js' });
  return { W, warns, api: W.__fluxerHdrTm };
}
// re-run on the same window object (second context keeps the same globals)
function runTwice() {
  const W = { console: { info() {}, warn() {} }, setTimeout, clearTimeout, localStorage: {} };
  W.window = W;
  const ctx = vm.createContext(W);
  vm.runInContext(src, ctx);
  const first = W.__fluxerHdrTm;
  vm.runInContext(src, ctx);
  return first === W.__fluxerHdrTm;
}
assert(runTwice(), 'module install must be idempotent');

const { api, W } = loadModule(false);
const DEF = { exposure: 0, gamma: 1, knee: 0.75 };
const ID = { exposure: 0, gamma: 1, knee: 1 };
const p8 = v => Math.round(v * 255);
const g128 = 128 / 255;

// identity at knee 1 (sRGB -> linear -> sRGB round trip)
for (const g of [0, 0.02, 0.25, 0.5, 0.75, 1]) {
  const out = api.toneMapRGB(g, g, g, ID);
  assert(Math.abs(out[0] - g) < 1e-6, `identity ${g} -> ${out[0]}`);
}
// numbers match the Electron 44.10.0 / Chromium 152 WebGL2 probe (scratch/tmprobe)
assert.equal(p8(api.toneMapRGB(1, 1, 1, DEF)[0]), 240, 'soft shoulder compresses 1.0 -> 0.875 linear');
assert.equal(p8(api.toneMapRGB(g128, g128, g128, { exposure: -1, gamma: 1, knee: 1 })[0]), 92);
assert.equal(p8(api.toneMapRGB(g128, g128, g128, { exposure: 0, gamma: 1.5, knee: 1 })[0]), 162);
// shoulder is monotonic and preserves hue (per-channel scale)
let prev = -1;
for (let i = 0; i <= 255; i++) {
  const v = p8(api.toneMapRGB(i / 255, i / 255, i / 255, DEF)[0]);
  assert(v >= prev, 'tone curve must be monotonic');
  prev = v;
}
const red = api.toneMapRGB(1, 0, 0, DEF);
assert.equal(p8(red[0]), 240);
assert.equal(red[1], 0);
assert.equal(red[2], 0);
// clamps
assert.deepEqual({ ...api.sanitize({ exposure: 99, gamma: 0, knee: 5 }) }, { exposure: 3, gamma: 0.4, knee: 1 });
assert.deepEqual({ ...api.sanitize(null) }, DEF);

// configure persists + clamps
const set = api.configure({ exposure: 1.25, gamma: 1.2 });
assert.deepEqual({ ...set }, { exposure: 1.25, gamma: 1.2, knee: 0.75 });
assert.equal(api.settings.exposure, 1.25);
assert.deepEqual({ ...api.configure({ exposure: -50, gamma: 7, knee: 0.1 }) }, { exposure: -3, gamma: 2.5, knee: 0.4 });

// gate off: attach refuses and never touches the track
let calls = 0;
const raw = { label: 'screen', readyState: 'live', addEventListener() {} };
const fakeLocal = {
  mediaStreamTrack: raw,
  setProcessor(p) { calls++; this.processor = p; return Promise.resolve(); }
};
assert.equal(api.attach(fakeLocal, raw), false);
assert.equal(calls, 0);
assert.equal(fakeLocal.processor, undefined);
// missing setProcessor / missing raw track
assert.equal(api.attach({}, raw), false);

// gate on: attach hands a processor to setProcessor; when the pipeline cannot start the
// rejection is swallowed and the raw track stays in use
const on = loadModule(true, { MediaStreamTrackProcessor: function () { throw new Error('x'); } });
assert.equal(on.api.info().supported, false);
let handed = null;
const fakeLocal2 = {
  mediaStreamTrack: raw,
  setProcessor(p) {
    handed = p;
    return p.init({ track: raw, localTrack: fakeLocal2 });
  },
  stopProcessorIfCurrent() { return Promise.resolve(true); }
};
(async () => {
  assert.equal(on.api.info().gate.enabled, true);
  assert.equal(on.api.info().gate.chromium, '152');
  assert.equal(await on.api.attach(fakeLocal2, raw), false);
  let removed = false;
  const rejected = {
    async setProcessor(proc) { this.current = proc; throw new Error('replaceTrack refused'); },
    async stopProcessorIfCurrent(proc, keep) {
      assert.equal(proc, this.current); assert.equal(keep, false);
      removed = true;
    }
  };
  assert.equal(await on.api.attach(rejected, raw), false);
  assert(removed);
  assert.equal(on.api.attach({ ...rejected, getProcessor: () => ({}) }, raw), false);

  // Execute the exact SDK call site. Publish audio and video once, before touching video.
  const video = { rawTrack: raw }, audio = {}, published = {}, calls = [];
  const scope = {
    a: { bH: async () => [video, audio] }, t: {}, n: {}, i: {},
    publishAll: async tracks => { calls.push(tracks); return published; },
    window: { __fluxerHdrTm: { attach: (...args) => calls.push(args) } }
  };
  assert.equal(await vm.runInNewContext(tm.replacements[1].new, scope), published);
  assert.deepEqual(calls, [[video, audio], [video, raw]]);
  scope.publishAll = async () => { throw new Error('raw publication failed'); };
  await assert.rejects(vm.runInNewContext(tm.replacements[1].new, scope), /raw publication failed/);
  assert.equal(calls.length, 2, 'no duplicate publication or processor on failure');
  await new Promise(r => setImmediate(r));
  assert(handed && handed.name === 'hdr-stream-tonemap');
  assert.equal(handed.processedTrack, undefined);
  assert(on.warns.some(w => w.includes('processor rejected')), 'rejection is warned and swallowed');
  assert.equal(on.api.info().active.length, 0);
  console.log('hdr-stream-fix: manifest wiring, tone-map math, gate and preload bridge passed');
})().catch(err => { console.error(err); process.exit(1); });