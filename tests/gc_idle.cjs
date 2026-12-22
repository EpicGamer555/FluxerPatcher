// Run with node tests/gc_idle.cjs from the repository root.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const patch = require('../patches/manifest.json').patches.find(p => p.id === 'index-gc-idle-budget');
const script = patch.replacements[0].new.match(/<script[^>]*>([\s\S]*?)<\/script>/)[1];
let idle, count = 0, now = 100000, measures = 1001;
const timers = new Map(), data = new Map();
const window = {
  localStorage: {getItem: k => data.get(k), setItem: (k,v) => data.set(k,v)},
  gc() { count++; },
  requestIdleCallback(fn, opts) { assert.equal(opts.timeout, 5000); idle = fn; return 1; }
};
const document = {hidden:false};
vm.runInNewContext(script, {window, document, Date: class extends Date {static now(){return now;}},
  setInterval(fn,ms){ timers.set(ms,fn); return ms; }, clearInterval(ms){timers.delete(ms);},
  performance: {now:()=>now, memory:{usedJSHeapSize:800*1048576,jsHeapSizeLimit:2048*1048576},
    getEntriesByType:()=>({length:measures}), clearMeasures(){measures=0;}}});
delete window.localStorage;
const gc = window.__fluxerGC, tick = timers.get(300000);
tick(); assert.equal(count,0); idle({didTimeout:false});
assert.equal(gc.log()[0].schedule,'idle'); assert.equal(measures,0);
assert.ok(data.has('fluxer:gc-log'));
tick(); assert.equal(count,1);
now+=61000; tick(); gc.state.baselineMB=200; timers.get(30000)(); idle({});
assert.equal(count,2); assert.equal(gc.log()[1].reason,'high-water');
now+=61000; tick(); gc.stop(); idle({}); assert.equal(count,2); assert.equal(timers.size,0);
gc.arm(); document.hidden=true; measures=1000; tick(); assert.equal(count,3); assert.equal(measures,1000);
now+=61000; document.hidden=false; tick(); idle({didTimeout:true}); assert.equal(gc.log()[3].schedule,'timeout');
now+=61000; delete window.requestIdleCallback; tick(); assert.equal(count,5);
console.log('Idle GC scheduling, cancellation, timing cleanup, persistence and fallback passed');
