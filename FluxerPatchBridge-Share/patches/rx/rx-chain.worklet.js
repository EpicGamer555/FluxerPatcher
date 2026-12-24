// rx-chain.worklet.js — 128-sample quantum processor for the receive-side neural denoise chain.
// Batches input quanta into blocks for the inference worker and plays back the delayed, denoised stream.
// Wiring: the main thread creates a MessageChannel (one end -> worker via {t:'attach', id, port}) and
// transfers the other end here with node.port.postMessage({t:'wire', port}, [port]). Results then
// travel worklet <-> worker directly without touching the main thread.
// Data protocol: {t:'in', q:<first quantum index of block>, buf:Float32Array(B*128)} out;
//                {t:'out', q, buf, ms} in; {t:'error', message} in (forwarded to the main thread);
//                {t:'kill', id} out on destroy.
// Stats (posted on this.port every ~200 quanta): {t:'stats', q, underruns, late, received, accepted, msAvg, msMax,
// lagAvg, lagMax, errors, ...}; lag = this.q - block start quantum at result arrival (quanta, deadline = D).
// Output for input quantum q plays at quantum q+D (fixed delay, so the dry path can be delayed to match).
// Ring slots are tagged with the block start quantum they hold: if a block is dropped as late the gap
// uses time-aligned incoming audio instead of muting the speaker.
// Activity gate (busy calls): the main thread decides which tracks may send blocks to the inference
// workers ({t:'send', on}). A track whose admission is closed keeps its delayed dry signal, softened by a
// mild downward expander so steady background noise is pushed down but speech always passes at full level.
// Quanta that were never sent (before admission opened or after it closed) are NOT underruns: only a
// missing result inside an admitted window counts, so gating never trips the slow-chain watchdog.
class RxChainProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const o = (options && options.processorOptions) || {};
    this.D = Math.max(2, o.delayQuanta | 0 || 8); // output delay in quanta
    this.B = Math.max(1, o.blockQuanta | 0 || 3); // quanta per block sent to the worker
    this.nb = Math.ceil((this.D + this.B + 4) / this.B); // ring slots (blocks)
    this.cap = this.nb * this.B;                          // ring length in quanta
    this.dry = new Float32Array(this.cap * 128);
    this.ring = new Float32Array(this.cap * 128);
    this.qtag = new Float64Array(this.nb).fill(-1);       // block start quantum held by each slot
    this.inBuf = new Float32Array(this.B * 128);
    this.inFill = 0;
    this.q = 0;          // index of the quantum being processed
    this.underruns = 0;  // quanta played unfiltered after warm-up
    this.late = 0;       // results dropped (stale, duplicate, or malformed)
    this.lateBad = 0;    // malformed results
    this.lateStale = 0;  // play-out quantum already passed
    this.lateSlot = 0;   // newer block already holds the slot
    this.pending = 0; this.tailBlocks = 0;
    this.received = 0;   // 'out' messages seen
    this.errors = 0;     // worker error messages forwarded to the main thread
    this.accepted = 0;   // results stored into the ring (played on time)
    this.lagAvg = 0;     // EWMA of arrival lag in quanta (this.q - block start quantum)
    this.lagMax = 0;     // worst arrival lag in the current stats window (quanta)
    this.msAvg = 0;      // EWMA of worker inference time per block (ms)
    this.msMax = 0;      // worst block in the current stats window (ms)
    this.uFirst = -1;    // quantum index of the first underrun
    this.uLast = -1;     // quantum index of the last underrun
    this.since = 0;
    this.wired = false;  // true once the direct worklet <-> worker port is installed
    this.dead = false;   // true once the owning track was dropped
    this.id = o.id == null ? null : o.id; // worker-side chain id (for kill on destroy)
    // >100% suppression: post-chain downward expander (extra attenuation of residual noise below speech)
    this.boost = 0;      // 0..1 = (strength-100)/100
    this.env = 0;        // fast envelope follower
    this.floor = -1;     // noise floor: <0 = unseeded; seeded from env on first boosted sample,
                         // then min-statistics (instant drop, ~2 s rise — never lets the expander go dead)
    this.gain = 1;       // smoothed expander gain
    // Admission gate (set by the main thread's scheduler).
    this.send = true;         // false = do not send blocks to the worker, play gated dry instead
    this.neuralFrom = 0;      // quantum index from which playback expects worker results
    this.neuralTo = Infinity; // quantum index at which the last admitted window ended
    this.gatedQ = 0;          // quanta played through the idle (non-neural) path
    this.gatedBlocks = 0;     // blocks not sent because admission was closed
    // Activity detector: block RMS against a min-statistics noise floor (instant drop, ~5 s rise).
    this.rms = 0;             // last block RMS
    this.actFloor = 3e-4;     // noise floor estimate (linear RMS)
    this.act = 0;             // 1 while speech-like energy is present (with hold)
    this.holdBlocks = Math.max(1, o.actHold | 0 || 40); // activity hold after the last loud block (quanta-blocks, 3 per 8 ms)
    this.lastActB = -10000;   // block index of the last active block
    this.blockIdx = 0;
    // Idle-path expander state (kept apart from the >100% boost expander so switching never clicks).
    this.IDLE = 0.85;         // idle amount: noise below the gate stays ~-16.5 dB down, speech passes at unity
    this.idleTarget = 1;      // per-block gate target set from block RMS vs the noise floor
    this.idleGain = 1;
    this.floorInit = false;
    this.data = null;
    this._onData = (ev) => {
      const d = ev && ev.data;
      if (d && d.t === 'error') { this.errors++; this.pending = Math.max(0,this.pending-1); this.port.postMessage({ t: 'error', message: d.message, id: d.id }); return; }
      this.pending = Math.max(0,this.pending-1);
      this.received++;
      if (!d || d.t !== 'out' || !(d.buf instanceof Float32Array) || d.buf.length !== this.B * 128) { this.late++; this.lateBad++; return; }
      for (let bi = 0; bi < d.buf.length; bi++) if (!isFinite(d.buf[bi])) d.buf[bi] = 0; // never let a non-finite sample silence the stream
      if (typeof d.ms === 'number' && d.ms >= 0) { this.msAvg = this.msAvg ? this.msAvg * 0.9 + d.ms * 0.1 : d.ms; if (d.ms > this.msMax) this.msMax = d.ms; }
      const q0 = d.q | 0;
      if (q0 < 0 || q0 % this.B !== 0) { this.late++; this.lateBad++; return; }
      const lag = this.q - q0;  // quanta since the block started; it must arrive before q0 + D
      if (lag > this.lagMax) this.lagMax = lag;
      this.lagAvg = this.lagAvg ? this.lagAvg * 0.9 + lag * 0.1 : lag;
      if (q0 + this.D < this.q) { this.late++; this.lateStale++; return; }  // its play-out quantum already passed
      const slot = (q0 % this.cap) / this.B;
      if (this.qtag[slot] > q0) { this.late++; this.lateSlot++; return; }  // a newer block already owns the slot
      this.ring.set(d.buf, slot * this.B * 128);
      this.qtag[slot] = q0;
      this.accepted++;
    };
    // Messages from the main thread (node.port). Once wired, worker results never come through here;
    // anything that is not wire/destroy is treated as a result for the legacy main-routed path.
    this.port.onmessage = (ev) => {
      const d = ev && ev.data;
      if (d && d.t === 'wire' && d.port) {
        this.data = d.port;
        this.data.onmessage = this._onData;
        this.wired = true;
        return;
      }
      if (d && d.t === 'boost') {
        const a = +d.amt || 0;
        this.boost = a > 1 ? 1 : (a < 0 ? 0 : a);
        if (!this.boost) { this.env = 0; this.floor = -1; this.gain = 1; }
        return;
      }
      if (d && d.t === 'send') {
        const on = !!d.on;
        if (on !== this.send) {
          this.send = on;
          if (on) { this.neuralFrom = this.q; this.neuralTo = Infinity; }
          else { this.neuralTo = this.q; }
        }
        return;
      }
      if (d && d.t === 'destroy') {
        if (!this.dead) {
          this.dead = true;
          try { if (this.data) this.data.postMessage({ t: 'kill', id: this.id }); } catch (e) {}
        }
        return;
      }
      this._onData(ev);
    };
  }
  process(inputs, outputs) {
    const out = outputs[0] && outputs[0][0];
    const inp = inputs[0] && inputs[0][0];
    if (this.dead) { if (out) out.fill(0); return false; }
    if (!this.wired) { if (out) out.fill(0); return true; }  // silence until the worker port is wired
    const q = this.q;
    if (inp && inp.length === 128) this.inBuf.set(inp, this.inFill);
    else this.inBuf.fill(0, this.inFill, this.inFill + 128);
    const at = (q % this.cap) * 128;
    if (inp && inp.length === 128) this.dry.set(inp, at);
    else this.dry.fill(0, at, at+128);
    this.inFill += 128;
    if (this.inFill === this.inBuf.length) {
        const block = this.inBuf;
        this.inFill = 0;
        const start = q - this.B + 1;
      // Activity detector (runs even while admission is closed, so the main thread can open it).
      let e = 0;
      for (let i = 0; i < block.length; i++) e += block[i] * block[i];
      const rms = Math.sqrt(e / block.length);
      this.rms = rms;
      if (!this.floorInit) { this.floorInit = true; this.actFloor = rms; } // seed from the first block so idle noise is gated at once
      if (rms < this.actFloor) this.actFloor = rms;
      else this.actFloor += (rms - this.actFloor) * 0.0015;
      const thr = Math.max(this.actFloor * 3, 4e-4);
      // Idle gate: below 2.5x the noise floor the track is treated as noise (softened); speech-like level passes at unity.
      this.idleTarget = rms < Math.max(this.actFloor * 2.5, 3e-4) ? (1 - this.IDLE) : 1;
      this.blockIdx++;
      if (rms > thr) this.lastActB = this.blockIdx;
      const act = (this.blockIdx - this.lastActB) < this.holdBlocks ? 1 : 0;
      if (act !== this.act) {
        this.act = act;
        this.port.postMessage({ t: 'act', a: act, rms: Math.round(rms * 1e5) / 1e5 });
      }
      // Drain model tails before parking bit-exact silence. Never gate quiet speech.
      let silent = true;
      for (let i=0;i<block.length;i++) if (block[i] !== 0) { silent=false; break; }
      if (!silent) this.tailBlocks = 40;
      if (!this.send) {
        this.gatedBlocks++;   // admission closed: play the delayed dry signal through the idle expander
      } else if (silent && !this.tailBlocks) {
        this.ring.fill(0,(start%this.cap)*128,(start%this.cap)*128+block.length);
        this.qtag[(start%this.cap)/this.B] = start;
      } else if (this.pending < Math.ceil(this.D/this.B)) {
        if (silent) this.tailBlocks--;
        this.pending++;
        // No transfer: postMessage clones synchronously, so inBuf can be reused for the next
        // block instead of being detached and replaced with a fresh Float32Array per block.
        this.data.postMessage({ t:'in', id:this.id, q:start, buf:block, rate:sampleRate });
      }
    }
    const src = q - this.D;
    let gated = false;
    if (out) {
      if (src < 0) {
        out.fill(0); // pipeline priming: no worker result can exist yet
      } else {
        const base = src - (src % this.B);
        const slot = (base % this.cap) / this.B;
        if (this.qtag[slot] === base) {
          const s = (src % this.cap) * 128;
          out.set(this.ring.subarray(s, s + 128));
        } else {
          const pos = (src % this.cap)*128;
          out.set(this.dry.subarray(pos,pos+128));
          if (src >= this.neuralFrom && src < this.neuralTo) {
            if (this.uFirst < 0) this.uFirst = src;
            this.uLast = src;
            this.underruns++;
          } else {
            gated = true;   // never sent: idle path, soften residual noise (speech stays at full level)
            this.gatedQ++;
          }
        }
      }
    }
    if (out && gated) {
      // Idle path: gain follows the per-block gate target (fast open 0.25/sample ~1 ms, slow close 0.0012 ~17 ms).
      let g = this.idleGain;
      const t = this.idleTarget;
      for (let i = 0; i < out.length; i++) {
        g += (t - g) * (t > g ? 0.25 : 0.0012);
        out[i] *= g;
      }
      this.idleGain = g;
    }
    if (out && this.boost > 0 && !gated) {
      const b = this.boost;
      let env = this.env, fl = this.floor, g = this.gain;
      const rise = 1 - Math.exp(-1 / (2 * sampleRate)); // ~2 s floor rise; the old 1.5e-6 (~14 s) kept thr below env for the whole session, so >100% never attenuated
      for (let i = 0; i < out.length; i++) {
        const x = out[i], ax = x < 0 ? -x : x;
        env += (ax - env) * (ax > env ? 0.35 : 0.0008);
        if (fl < 0) fl = env; // unseeded floor: seed from the current envelope
        if (env < fl) fl = env; else fl += (env - fl) * rise;
        const thr = fl * 4;
        let target = 1;
        if (thr > 1e-6) {
          let k = (thr - env) / thr;
          if (k > 0) { if (k > 1) k = 1; target = 1 - b * 0.94 * k; }
        }
        g += (target - g) * (target > g ? 0.5 : 0.0012);
        out[i] = x * g;
      }
      this.env = env; this.floor = fl; this.gain = g;
    }
    this.q = q + 1;
    if (++this.since >= 200) {
      this.since = 0;
      this.port.postMessage({ t: 'stats', q: this.q, underruns: this.underruns, late: this.late, received: this.received, accepted: this.accepted, uFirst: this.uFirst, uLast: this.uLast, lateBad: this.lateBad, lateStale: this.lateStale, lateSlot: this.lateSlot, msAvg: Math.round(this.msAvg * 100) / 100, msMax: Math.round(this.msMax * 100) / 100, lagAvg: Math.round(this.lagAvg * 100) / 100, lagMax: this.lagMax, errors: this.errors, act: this.act, rms: Math.round(this.rms * 1e5) / 1e5, gated: this.gatedQ, gatedBlocks: this.gatedBlocks, send: this.send ? 1 : 0 });
      this.msMax = 0;
      this.lagMax = 0;
    }
    return true;
  }
}
registerProcessor('fluxer-rx-chain', RxChainProcessor);
