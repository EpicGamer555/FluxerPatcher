// Run the shipped startup fragment with an isolated Electron command line.
const assert = require('node:assert/strict');
const os = require('node:os');
const vm = require('node:vm');
const patches = require('../patches/manifest.json').patches;
const profile = patches.find(p => p.id === 'startup-profile');
const rep = patches.find(p => p.id === 'main-startup-profile').replacements[0];
assert(rep.new.startsWith(rep.old));
assert.equal(patches.filter(p => p.output?.endsWith('.bat')).length, 0);
const hdr = patches.find(p => p.id === 'main-hdr-stream-fix-ipc').replacements[0];
assert.equal(hdr.old, rep.new.slice(rep.old.length));
const fragment = hdr.new;
// The Electron module handle is a minified variable; read its name from the injected text.
const cmdVar = fragment.match(/([A-Za-z_$][\w$]*)\.commandLine\b/)[1];
const STARTUP_JSON = 'C:\\Test Folder\\Fluxer-Startup.json';
const HDR_MARKER = 'C:\\Test Folder\\hdr-stream-fix.enabled';

function run(args, markerEnabled) {
  const switches = new Map([['enable-features', 'Existing']]);
  const proc = { platform: 'win32', execPath: 'C:/Test Folder/Fluxer.exe', env: {}, versions: { electron: '44', chrome: '152' } };
  let priority;
  const logged = [];
  let handler;
  const modules = {
    electron: { ipcMain: { on(channel, fn) {
      assert.equal(channel, 'fluxer-hdr-stream-fix:get');
      handler = fn;
    } } },
    'node:path': require('node:path').win32,
    'node:fs': {
      readFileSync(file) {
        assert.equal(file, STARTUP_JSON);
        if (args === null) throw new Error('missing profile');
        if (typeof args === 'string') return args;
        return JSON.stringify([...args, '--unknown-switch']);
      },
      existsSync(file) {
        assert.equal(file, HDR_MARKER);
        return markerEnabled;
      }
    },
    'node:os': { constants: os.constants, setPriority(pid, value) { priority = value; } }
  };
  const line = {
    commandLine: {
      hasSwitch: k => switches.has(k),
      getSwitchValue: k => switches.get(k),
      appendSwitch: (k, v) => switches.set(k, v)
    }
  };
  vm.runInNewContext(fragment, {
    require: key => modules[key],
    process: proc,
    console: { warn: Array.isArray(args) ? assert.fail : () => {}, log: (...parts) => logged.push(parts.join(' ')) },
    [cmdVar]: line
  });
  const event = {};
  handler(event);
  assert.deepEqual({ ...event.returnValue }, { enabled: markerEnabled, electron: '44', chromium: '152' });
  return { switches, proc, priority, logged, reply: event.returnValue };
}

for (const gpu of ['force_low_power_gpu', 'force_high_performance_gpu']) {
  const args = [...profile.arguments, '--' + gpu, '--enable-features=AcceleratedVideoEncoder', '--enable-accelerated-video-decode'];

  // Default: no marker file, so no colour-profile switch is added.
  const off = run(args, false);
  for (const flag of args) {
    const [k, v] = flag.slice(2).split('=');
    assert(off.switches.has(k), k);
    assert.equal(off.switches.get(k), k === 'enable-features' ? 'Existing,' + v : v);
  }
  assert(!off.switches.has('unknown-switch'));
  assert(!off.switches.has('force-color-profile'));
  assert.equal(off.proc.env.FLUXER_STREAMING_GPU_SCHEDULING_PRIORITY, 'off');
  assert.equal(off.priority, os.constants.priority.PRIORITY_BELOW_NORMAL);

  // Opt-in: hdr-stream-fix.enabled next to Fluxer.exe adds --force-color-profile=srgb and
  // --disable-direct-composition-video-overlays (renderer tone-map needs SDR compositing).
  const on = run(args, true);
  assert.equal(on.switches.get('force-color-profile'), 'srgb');
  assert(on.switches.has('disable-direct-composition-video-overlays'));
  assert(on.logged.some(line => line.includes('hdr-stream-fix enabled: force-color-profile=srgb')));
  assert(on.logged.some(line => line.includes('renderer tone-map')));
  const added = new Set(['force-color-profile', 'disable-direct-composition-video-overlays']);
  assert.deepEqual([...on.switches].filter(([k]) => !added.has(k)), [...off.switches]);
}
console.log('Startup profile: both GPUs, codecs, filtering, priority and opt-in HDR flags passed');
for (const broken of [null, '{', '{}', 'null']) {
  for (const enabled of [true, false]) {
    const { switches } = run(broken, enabled);
    assert.equal(switches.has('force-color-profile'), enabled);
    assert.equal(switches.has('disable-direct-composition-video-overlays'), enabled);
  }
}
module.exports = run;
