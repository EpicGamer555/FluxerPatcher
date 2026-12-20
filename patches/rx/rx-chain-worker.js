'use strict';
// rx-chain-worker.js — runs the neural receive-side denoise chain off the main thread.
// One worker serves every participant track: ORT sessions are shared, each track id owns one StreamChain.
// Protocol:
//   main -> worker : {t:'init', urls:{ort, core, mjs, wasm, dfn, dfnStates, gtcrn, dtln1, dtln2}}
//                    {t:'stages', stages:{dfn,gtcrn,dtln}}   (booleans; takes effect on the next block)
//                    {t:'attach', id, port:<MessagePort>}   (worklet <-> worker direct channel, no main-thread hop)
//                    {t:'in', id, q, buf:Float32Array|ArrayBuffer(B*128 float32)}   {t:'kill', id}
//   worker -> main : {t:'ready', initMs}   {t:'error', id, message}
//   data channel   : in  {t:'in', id, q, buf}   {t:'kill', id}
//                    out {t:'out', id, q, buf:Float32Array(B*128)}   {t:'error', id, message}
var urls = null, ort = null, C = null, sessions = null, dfnInit = null, ready = false;
var chains = new Map(); // id -> { ch: StreamChain }
var stages = { dfn: true, gtcrn: true, dtln: true }; // which neural stages run (shared by every track)
var queue = Promise.resolve();

function enqueue(fn, replyPort, id) {
  queue = queue.then(fn);
  queue = queue.catch(function (err) {
    var msg = String((err && err.stack) || err);
    if (replyPort) replyPort.postMessage({ t: 'error', id: id, message: msg });
    else self.postMessage({ t: 'error', id: id, message: msg });
  });
}

self.onmessage = function (ev) {
  var d = (ev && ev.data) || {};
  var id = d.id == null ? null : d.id;
  if (d.t === 'stages') { stages = { dfn: !d.stages || d.stages.dfn !== false, gtcrn: !d.stages || d.stages.gtcrn !== false, dtln: !d.stages || d.stages.dtln !== false }; return; }
  if (d.t === 'init') enqueue(function () { if (d.stages) stages = { dfn: d.stages.dfn !== false, gtcrn: d.stages.gtcrn !== false, dtln: d.stages.dtln !== false }; return init(d); }, null, null);
  else if (d.t === 'in') enqueue(function () { return runBlock(d, null); }, null, id);
  else if (d.t === 'kill') enqueue(function () { chains.delete(d.id); return null; }, null, id);
  else if (d.t === 'attach') {
    var port = d.port;
    if (!port) return;
    port.onmessage = function (e2) {
      var m = (e2 && e2.data) || {};
      if (m.t === 'in') enqueue(function () { return runBlock(m, port); }, port, m.id);
      else if (m.t === 'kill') enqueue(function () { chains.delete(m.id); return null; }, port, m.id);
    };
    if (port.start) port.start();
  }
};

async function fetchBuf(u) {
  var r = await fetch(u.replace(/\.z$/, ''), { credentials: 'same-origin' });
  if (!r.ok) throw new Error('fetch ' + u + ' -> HTTP ' + r.status);
  return r.arrayBuffer();
}

// Payload assets ship as zlib-compressed bytes ("*.z"): inflate with DecompressionStream('deflate').
async function payload(u) {
  var raw = await fetchBuf(u);
  if (!/\.z$/.test(u)) return raw;
  if (typeof DecompressionStream === 'undefined') throw new Error('DecompressionStream is unavailable');
  var stream = new Blob([raw]).stream().pipeThrough(new DecompressionStream('deflate'));
  return await new Response(stream).arrayBuffer();
}

async function init(d) {
  var t0 = performance.now();
  urls = d.urls;
  importScripts(urls.ort);       // defines `ort` (onnxruntime-web 1.19.2, wasm-only build) on the worker global
  ort = self.ort;
  ort.env.wasm.numThreads = 1;   // no cross-origin isolation: wasm threads unavailable
  ort.env.wasm.proxy = false;
  ort.env.logLevel = 'error';
  ort.env.wasm.wasmBinary = await payload(urls.wasm);
  ort.env.wasm.wasmPaths = { mjs: urls.mjs };
  importScripts(urls.core);      // defines RxChainCore
  C = self.RxChainCore;
  if (!C) throw new Error('rx-chain-core.js did not define RxChainCore');
  var load = async function (u) {
    var bytes = new Uint8Array(await payload(u));
    return ort.InferenceSession.create(bytes, { executionProviders: ['wasm'] });
  };
  var s = {};
  s.dfn = await load(urls.dfn);
  s.gtcrn = await load(urls.gtcrn);
  s.dtln1 = await load(urls.dtln1);
  s.dtln2 = await load(urls.dtln2);
  var stBytes = await payload(urls.dfnStates);
  var st = new Float32Array(stBytes, 0, Math.floor(stBytes.byteLength / 4));
  var initState = {}, off = 0;
  for (var i = 0; i < C.DFN_STATES.length; i++) {
    var name = C.DFN_STATES[i][0], shape = C.DFN_STATES[i][1];
    var cnt = shape.reduce(function (a, b) { return a * b; }, 1);
    if (off + cnt > st.length) throw new Error('dfn state blob too small at ' + name);
    initState[name] = st.slice(off, off + cnt);
    off += cnt;
  }
  if (off !== st.length) throw new Error('dfn state blob size mismatch: used ' + off + ' of ' + st.length);
  sessions = s; dfnInit = initState; ready = true;
  // Warm every model once (3 zero blocks = 1152 samples @48k: 2 DFN frames, 1 GTCRN frame, 2 DTLN blocks)
  // so the first real block never pays the wasm JIT/warm-up cost and causes start-up underruns.
  var warm = new C.StreamChain(ort, { dfn: s.dfn, gtcrn: s.gtcrn, dtln1: s.dtln1, dtln2: s.dtln2, dfnStates: initState });
  var zb = new Float32Array(384);
  for (var k = 0; k < 3; k++) await warm.push(zb);
  warm = null;
  self.postMessage({ t: 'ready', initMs: Math.round(performance.now() - t0) });
}

async function runBlock(d, port) {
  if (!ready) throw new Error('worker not ready');
  var ent = chains.get(d.id);
  if (!ent) {
    ent = { ch: new C.StreamChain(ort, { dfn: sessions.dfn, gtcrn: sessions.gtcrn, dtln1: sessions.dtln1, dtln2: sessions.dtln2, dfnStates: dfnInit }) };
    chains.set(d.id, ent);
  }
  ent.ch.setStages(stages);
  var x = new Float32Array(d.buf);
  var y = await ent.ch.push(x);
  var out = { t: 'out', id: d.id, q: d.q, buf: y };
  if (port) port.postMessage(out, [y.buffer]);
  else self.postMessage(out, [y.buffer]);
}
