// Run the shipped startup fragment with an isolated Electron command line.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const patches = require('../patches/manifest.json').patches;
const profile = patches.find(p => p.id === 'startup-profile');
const rep = patches.find(p => p.id === 'main-startup-profile').replacements[0];
assert(rep.new.startsWith(rep.old));
assert.equal(patches.filter(p => p.output?.endsWith('.bat')).length, 0);
for (const gpu of ['force_low_power_gpu', 'force_high_performance_gpu']) {
  const switches = new Map([['enable-features', 'Existing']]);
  const args = [...profile.arguments, '--' + gpu, '--enable-features=AcceleratedVideoEncoder', '--enable-accelerated-video-decode'];
  const proc = {platform:'win32', execPath:'C:/Test Folder/Fluxer.exe', env:{}};
  let priority;
  const modules = {
    'node:path':require('node:path').win32,
    'node:fs':{readFileSync(file){
      assert.equal(file, 'C:\\Test Folder\\Fluxer-Startup.json');
      return JSON.stringify([...args, '--unknown-switch']);
    }},
    'node:os':{constants:require('node:os').constants, setPriority(pid, value){priority=value;}}
  };
  vm.runInNewContext(rep.new.slice(rep.old.length), {
    require:key=>modules[key], process:proc, console:{warn:assert.fail},
    xt:{commandLine:{hasSwitch:k=>switches.has(k),getSwitchValue:k=>switches.get(k),appendSwitch:(k,v)=>switches.set(k,v)}}
  });
  for(const flag of args){
    const [k,v]=flag.slice(2).split('=');
    assert(switches.has(k),k);
    assert.equal(switches.get(k),k==='enable-features'?'Existing,'+v:v);
  }
  assert(!switches.has('unknown-switch'));
  assert.equal(proc.env.FLUXER_STREAMING_GPU_SCHEDULING_PRIORITY,'off');
  assert.equal(priority,require('node:os').constants.priority.PRIORITY_BELOW_NORMAL);
}
console.log('Startup profile: both GPUs, codecs, filtering and priority passed');
