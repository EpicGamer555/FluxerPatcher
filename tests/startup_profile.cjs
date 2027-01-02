// Run the shipped startup fragment with an isolated Electron command line.
const assert = require('node:assert/strict');
const os = require('node:os');
const vm = require('node:vm');
const patches = require('../patches/manifest.json').patches;
const profile = patches.find(p => p.id === 'startup-profile');
const rep = patches.find(p => p.id === 'main-startup-profile').replacements[0];
assert(rep.new.startsWith(rep.old));
assert.equal(patches.filter(p => p.output?.endsWith('.bat')).length, 0);
const fragment = rep.new.slice(rep.old.length);
// The Electron module handle is a minified variable; read its name from the injected text.
const cmdVar = fragment.match(/([A-Za-z_$][\w$]*)\.commandLine\b/)[1];
const STARTUP_JSON = 'C:\\Test Folder\\Fluxer-Startup.json';
const HDR_MARKER = 'C:\\Test Folder\\hdr-stream-fix.enabled';

function run(args, markerEnabled) {
  const switches = new Map([['enable-features', 'Existing']]);
  const proc = { platform: 'win32', execPath: 'C:/Test Folder/Fluxer.exe', env: {} };
  let priority;
  const logged = [];
  const modules = {
    'node:path': require('node:path').win32,
    'node:fs': {
      readFileSync(file) {
        assert.equal(file, STARTUP_JSON);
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
    console: { warn: assert.fail, log: (...parts) => logged.push(parts.join(' ')) },
    [cmdVar]: line
  });
  return { switches, proc, priority, logged };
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

  // Opt-in: hdr-stream-fix.enabled next to Fluxer.exe adds --force-color-profile=srgb.
  const on = run(args, true);
  assert.equal(on.switches.get('force-color-profile'), 'srgb');
  assert(on.logged.some(line => line.includes('hdr-stream-fix enabled: force-color-profile=srgb')));
  assert.deepEqual([...on.switches].filter(([k]) => k !== 'force-color-profile'), [...off.switches]);
}
console.log('Startup profile: both GPUs, codecs, filtering, priority and opt-in HDR flag passed');
