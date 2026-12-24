'use strict';
// Shared ORT sessions; one StreamChain per track id.
// Protocol:
//   main -> worker : {t:'init', stages:{dfn,gtcrn,dtln}, urls:{ort, core, mjs, wasm, dfn, dfnStates, gtcrn, dtln1, dtln2}}
//                    {t:'stages', stages:{dfn,gtcrn,dtln}, ack:true, ackId}   (takes effect on the next block;
//                      missing models load lazily and the worker answers {t:'ack', ackId, ok, message} when ready)
//                    {t:'stages', id, stages:{dfn,gtcrn,dtln}}   per-track subset inside the loaded selection
//                      (a global {t:'stages'} without id clears every override)
//                    {t:'attach', id, port:<MessagePort>}   (worklet <-> worker direct channel, no main-thread hop)
//                    {t:'in', id, q, buf:Float32Array|ArrayBuffer(B*128 float32)}   {t:'kill', id}
//   worker -> main : {t:'ready', initMs, models:[...]}   {t:'log', line}   {t:'error', id, message}
//                    {t:'ack', ackId, ok, message}
//   data channel   : in  {t:'in', id, q, buf}   {t:'kill', id}
//                    out {t:'out', id, q, buf:Float32Array(B*128), ms}   {t:'error', id, message}
var urls = null, ort = null, C = null, ready = false, dfnInit = null;
var sessions = {}; // dfn, gtcrn, dtln1, dtln2 — loaded on demand
var stages = { dfn: true, gtcrn: false, dtln: false }; // which neural stages run
var chains = new Map(); // id -> { ch: StreamChain }
var perStages = new Map(); // track id -> stage subset this track runs (always inside `stages`)
var queue = Promise.resolve();
var loadP = Promise.resolve();
var loadingNow = false;
var warmedSig = '';
var pendingInitStages = null;
var pendingAcks = [];

function say(line) { try { self.postMessage({ t: 'log', line: String(line) }); } catch (e) {} }

function enqueue(fn, replyPort, id) {
  queue = queue.then(fn);
  queue = queue.catch(function (err) {
    var msg = String((err && err.stack) || err);
    if (replyPort) replyPort.postMessage({ t: 'error', id: id, message: msg });
    else self.postMessage({ t: 'error', id: id, message: msg });
  });
}

function normStages(s) { return { dfn: !s || s.dfn !== false, gtcrn: !s || s.gtcrn !== false, dtln: !s || s.dtln !== false }; }
function sig(st) { return (st.dfn ? 'D' : '') + (st.gtcrn ? 'G' : '') + (st.dtln ? 'T' : ''); }
function modelsReady(st) {
  if (st.dfn && (!sessions.dfn || !dfnInit)) return false;
  if (st.gtcrn && !sessions.gtcrn) return false;
  if (st.dtln && (!sessions.dtln1 || !sessions.dtln2)) return false;
  return true;
}
function loadedModels() { var a = []; if (sessions.dfn) a.push('dfn'); if (sessions.gtcrn) a.push('gtcrn'); if (sessions.dtln1) a.push('dtln'); return a; }

self.onmessage = function (ev) {
  var d = (ev && ev.data) || {};
  var id = d.id == null ? null : d.id;
  if (d.t === 'stages') {
    if (id != null) { perStages.set(id, normStages(d.stages)); return; } // per-track subset (cheaper stages for one chain)
    stages = normStages(d.stages);
    perStages.clear(); // a new global selection restarts every track on the new set
    pendingInitStages = stages;
    if (d.ack) {
      var ackId = d.ackId;
      var want = sig(stages);
      var reply = function (ok, message) { try { self.postMessage({ t: 'ack', ackId: ackId, ok: !!ok, message: message ? String(message) : '' }); } catch (e) {} };
      var okNow = function () { return sig(stages) === want && modelsReady(stages) };
      if (!ready) pendingAcks.push([ackId, want]);
      else if (okNow()) reply(true);
      else startLoad().then(function () { reply(okNow(), okNow() ? '' : 'stage selection changed while loading models'); }, function (e) { reply(false, String((e && e.message) || e)); });
    } else if (ready && !modelsReady(stages)) startLoad();
    return;
  }
  if (d.t === 'init') { if (d.stages) pendingInitStages = normStages(d.stages); enqueue(function () { return init(d); }, null, null); }
  else if (d.t === 'in') enqueue(function () { return runBlock(d, null); }, null, id);
  else if (d.t === 'kill') enqueue(function () { chains.delete(d.id); perStages.delete(d.id); return null; }, null, id);
  else if (d.t === 'attach') {
    var port = d.port;
    if (!port) return;
    port.onmessage = function (e2) {
      var m = (e2 && e2.data) || {};
      if (m.t === 'in') enqueue(function () { return runBlock(m, port); }, port, m.id);
      else if (m.t === 'kill') {
        enqueue(function () { chains.delete(m.id); perStages.delete(m.id); return null; }, port, m.id);
        // The chain is gone: drop the port too so the worker stops holding this track's channel.
        try { port.onmessage = null; } catch (e) {}
        try { if (port.close) port.close(); } catch (e) {}
      }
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

async function loadModel(u) {
  var bytes = new Uint8Array(await payload(u));
  return ort.InferenceSession.create(bytes, { executionProviders: ['wasm'] });
}

async function loadStates() {
  if (dfnInit) return dfnInit;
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
  dfnInit = initState;
  return dfnInit;
}

// Load whatever the given stage selection needs, then warm a fresh StreamChain for it once
// (3 zero blocks = 1152 samples @48k: 2 DFN frames, 1 GTCRN frame, 2 DTLN blocks).
async function loadFor(st) {
  var added = [];
  var t0 = performance.now();
  if (st.dfn) {
    if (!sessions.dfn) { sessions.dfn = await loadModel(urls.dfn); added.push('dfn'); }
    if (!dfnInit) { await loadStates(); added.push('dfnStates'); }
  }
  if (st.gtcrn && !sessions.gtcrn) { sessions.gtcrn = await loadModel(urls.gtcrn); added.push('gtcrn'); }
  if (st.dtln) {
    if (!sessions.dtln1) { sessions.dtln1 = await loadModel(urls.dtln1); added.push('dtln1'); }
    if (!sessions.dtln2) { sessions.dtln2 = await loadModel(urls.dtln2); added.push('dtln2'); }
  }
  if (added.length) say('loaded ' + added.join('+') + ' in ' + Math.round(performance.now() - t0) + 'ms');
  var ws = sig(stages);
  if (added.length || warmedSig !== ws) {
    var w0 = performance.now();
    var warm = new C.StreamChain(ort, { dfn: sessions.dfn, gtcrn: sessions.gtcrn, dtln1: sessions.dtln1, dtln2: sessions.dtln2, dfnStates: dfnInit }, { stages: stages });
    var zb = new Float32Array(384);
    for (var k = 0; k < 3; k++) await warm.push(zb);
    warm = null;
    warmedSig = ws;
    say('warmed ' + ws + ' in ' + Math.round(performance.now() - w0) + 'ms');
  }
}

function startLoad() {
  if (loadingNow) return loadP;
  loadingNow = true;
  var st = stages;
  loadP = loadP.catch(function () {}).then(function () { return loadFor(st); });
  loadP = loadP.then(function () { loadingNow = false; }, function (e) { loadingNow = false; throw e; });
  loadP.catch(function (e) { say('model load failed: ' + String((e && e.message) || e)); });
  return loadP;
}

async function init(d) {
  var t0 = performance.now();
  urls = d.urls;
  if (pendingInitStages) { stages = pendingInitStages; pendingInitStages = null; }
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
  ready = true;
  await startLoad();
  if (pendingAcks.length) {
    var acks = pendingAcks; pendingAcks = [];
    for (var ai = 0; ai < acks.length; ai++) {
      var okAck = sig(stages) === acks[ai][1] && modelsReady(stages);
      try { self.postMessage({ t: 'ack', ackId: acks[ai][0], ok: okAck, message: okAck ? '' : 'stage selection changed during worker init' }); } catch (e) {}
    }
  }
  self.postMessage({ t: 'ready', initMs: Math.round(performance.now() - t0), models: loadedModels() });
}

async function runBlock(d, port) {
  if (!ready) throw new Error('worker not ready');
  var st = perStages.get(d.id) || stages;
  for (var guard = 0; guard < 4 && !modelsReady(st); guard++) {
    startLoad();
    await loadP;
  }
  if (!modelsReady(st)) throw new Error('models not loaded for stages ' + sig(st));
  var ent = chains.get(d.id);
  if (!ent) {
    ent = { ch: new C.StreamChain(ort, { dfn: sessions.dfn, gtcrn: sessions.gtcrn, dtln1: sessions.dtln1, dtln2: sessions.dtln2, dfnStates: dfnInit }, { stages: st }), bridge: null };
    chains.set(d.id, ent);
  }
  ent.ch.setStages(st);
    // The worklet transfers the input ArrayBuffer (zero-copy wrap) and may send a Float32Array on
    // the legacy path; only allocate when the message is not already a Float32Array.
    var x = d.buf instanceof Float32Array ? d.buf : new Float32Array(d.buf);
  // The worklet reports the rate of its audio context; anything other than 48 kHz is bridged
  // around the (48 kHz) chain so the filter keeps working on hardware-rate contexts (44.1 kHz).
  var rate = (d.rate | 0) || 48000;
  if (!ent.bridge || ent.bridge.rate !== rate) ent.bridge = new C.RateBridge(rate);
  var t0 = performance.now();
  var y;
  try {
    y = await ent.bridge.push(ent.ch, x);
  } catch (e) {
    // Do not keep a half-broken chain (and its buffers/state) alive for a track whose block threw.
    chains.delete(d.id);
    throw e;
  }
  var ms = performance.now() - t0;
  var out = { t: 'out', id: d.id, q: d.q, buf: y, ms: ms };
  if (port) port.postMessage(out, [y.buffer]);
  else self.postMessage(out, [y.buffer]);
}
