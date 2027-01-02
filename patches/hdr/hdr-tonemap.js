/* FluxerPatchBridge · hdr-stream-fix · renderer HDR->SDR tone-map for screen share.
 *
 * Wraps the screen-share VideoTrack (published LocalVideoTrack) with an
 * HDR-to-SDR tone-map pipeline:
 *    MediaStreamTrackProcessor -> WebGL2 shader (sRGB->linear, exposure gain, soft
 *    highlight shoulder, gamma trim, linear->sRGB) -> VideoTrackGenerator track.
 * The processed track is installed through LocalVideoTrack.setProcessor(), so Fluxer
 * swaps it into the preview, the sender (replaceTrack) and mute handling itself and
 * restores the raw track on stop.
 *
 * Opt-in gate: only runs when window.electron.hdrStreamFix.enabled === true (written by the
 * preload bridge from main, which reads the marker file hdr-stream-fix.enabled next to
 * Fluxer.exe). Publish raw first; on processing failure, request the original track back.
 * Trims are user adjustable in the floating panel (persisted in localStorage).
 *
 * Debug API: window.__fluxerHdrTm { attach, info, configure, toneMapRGB, pipelines }
 */
(function () {
  "use strict";
  var W = typeof window !== "undefined" ? window : globalThis;
  if (W.__fluxerHdrTm) return;

  var VERSION = 1;
  var STORE_KEY = "fluxer.hdr-stream-fix";
  var DEFAULTS = { exposure: 0, gamma: 1, knee: 0.75 };
  var RANGE = { exposure: [-3, 3], gamma: [0.4, 2.5], knee: [0.4, 1] };
  var STALL_MS = 2500;

  function log() {
    try {
      var a = ["[FluxerHdrTm]"].concat(Array.prototype.slice.call(arguments));
      console.info.apply(console, a);
    } catch (e) {}
  }
  function warn() {
    try {
      var a = ["[FluxerHdrTm]"].concat(Array.prototype.slice.call(arguments));
      console.warn.apply(console, a);
    } catch (e) {}
  }
  function clamp(v, a, b) { return v < a ? a : v > b ? b : v; }
  function num(v, d, lo, hi) { v = +v; return isFinite(v) ? clamp(v, lo, hi) : d; }

  function sanitize(s) {
    s = s && typeof s === "object" ? s : {};
    return {
      exposure: Math.round(num(s.exposure, DEFAULTS.exposure, RANGE.exposure[0], RANGE.exposure[1]) * 20) / 20,
      gamma: Math.round(num(s.gamma, DEFAULTS.gamma, RANGE.gamma[0], RANGE.gamma[1]) * 100) / 100,
      knee: Math.round(num(s.knee, DEFAULTS.knee, RANGE.knee[0], RANGE.knee[1]) * 100) / 100
    };
  }
  function loadSettings() {
    try {
      var raw = W.localStorage && W.localStorage.getItem(STORE_KEY);
      if (raw) return sanitize(JSON.parse(raw));
    } catch (e) {}
    return sanitize(null);
  }
  var settings = loadSettings();
  var saveTimer = 0;
  function saveSettings() {
    try { if (saveTimer) clearTimeout(saveTimer); } catch (e) {}
    saveTimer = setTimeout(function () {
      saveTimer = 0;
      try { W.localStorage && W.localStorage.setItem(STORE_KEY, JSON.stringify(settings)); } catch (e) {}
    }, 250);
  }

  /* ---------- reference math (same formula as the shader; used by tests/tools) ---------- */
  function srgbToLinear(c) { return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4); }
  function linearToSrgb(c) { return c <= 0.0031308 ? c * 12.92 : 1.055 * Math.pow(c, 1 / 2.4) - 0.055; }

  /* r,g,b: encoded sRGB in [0,1] -> encoded sRGB in [0,1] */
  function toneMapRGB(r, g, b, s) {
    s = sanitize(s || settings);
    var gain = Math.pow(2, s.exposure), invg = 1 / s.gamma;
    var lin = [srgbToLinear(clamp(r, 0, 1)) * gain, srgbToLinear(clamp(g, 0, 1)) * gain, srgbToLinear(clamp(b, 0, 1)) * gain];
    var L = Math.max(lin[0], Math.max(lin[1], lin[2]));
    if (L > s.knee && s.knee < 0.999) {
      var t = (L - s.knee) / (1 - s.knee);
      var k = (s.knee + (1 - s.knee) * (t / (1 + t))) / L;
      lin[0] *= k; lin[1] *= k; lin[2] *= k;
    }
    var out = [0, 0, 0];
    for (var i = 0; i < 3; i++) out[i] = clamp(linearToSrgb(Math.pow(clamp(lin[i], 0, 1), invg)), 0, 1);
    return out;
  }

  /* ---------- WebGL2 tone-map pipeline ---------- */
  var VERT_SRC = [
    "attribute vec2 aPos;",
    "varying vec2 vUv;",
    "void main(){vUv=aPos*0.5+0.5;gl_Position=vec4(aPos,0.0,1.0);}"
  ].join("\n");

  var FRAG_SRC = [
    "precision highp float;",
    "varying vec2 vUv;",
    "uniform sampler2D uTex;",
    "uniform float uGain;",
    "uniform float uKnee;",
    "uniform float uInvGamma;",
    "vec3 s2l(vec3 c){vec3 lo=c/12.92;vec3 hi=pow((c+0.055)/1.055,vec3(2.4));return mix(lo,hi,step(vec3(0.04045),c));}",
    "vec3 l2s(vec3 c){vec3 lo=c*12.92;vec3 hi=1.055*pow(max(c,vec3(0.0)),vec3(1.0/2.4))-0.055;return mix(lo,hi,step(vec3(0.0031308),c));}",
    "void main(){",
    "vec3 c=texture2D(uTex,vec2(vUv.x,1.0-vUv.y)).rgb;",
    "vec3 lin=s2l(clamp(c,0.0,1.0))*uGain;",
    "float L=max(lin.r,max(lin.g,lin.b));",
    "if(L>uKnee&&uKnee<0.999){float t=(L-uKnee)/(1.0-uKnee);float m=uKnee+(1.0-uKnee)*(t/(1.0+t));lin*=m/L;}",
    "lin=pow(clamp(lin,0.0,1.0),vec3(uInvGamma));",
    "gl_FragColor=vec4(l2s(lin),1.0);",
    "}"
  ].join("\n");

  function compile(gl, type, src) {
    var sh = gl.createShader(type);
    if (!sh) return null;
    gl.shaderSource(sh, src);
    gl.compileShader(sh);
    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
      var info = "";
      try { info = gl.getShaderInfoLog(sh) || ""; } catch (e) {}
      warn("shader compile failed:", info);
      try { gl.deleteShader(sh); } catch (e) {}
      return null;
    }
    return sh;
  }

  function releasePipeline(gl, track) {
    try { if (track && track.readyState !== "ended") track.stop(); } catch (e) {}
    try { gl?.getExtension("WEBGL_lose_context")?.loseContext(); } catch (e) {}
  }

  function buildPipeline() {
    var Proc = W.MediaStreamTrackProcessor;
    var Gen = W.MediaStreamTrackGenerator || W.VideoTrackGenerator;
    if (typeof Proc !== "function" || typeof Gen !== "function" || typeof W.OffscreenCanvas !== "function") return null;
    var gen = null, outTrack = null;
    try {
      if (W.MediaStreamTrackGenerator) {
        gen = new W.MediaStreamTrackGenerator({ kind: "video" });
        outTrack = gen;
      } else {
        gen = new W.VideoTrackGenerator();
        outTrack = gen.track;
      }
    } catch (e) { warn("generator unavailable:", e && e.message || e); return null; }
    var ready = false;
    try {
      if (!gen || !gen.writable || !outTrack) return null;

      var canvas = null, gl = null;
      try {
        canvas = new W.OffscreenCanvas(2, 2);
        gl = canvas.getContext("webgl2", {
          alpha: false, antialias: false, depth: false, stencil: false,
          premultipliedAlpha: false, preserveDrawingBuffer: true, powerPreference: "high-performance"
        });
      } catch (e) { gl = null; }
      if (!gl) { warn("webgl2 unavailable"); return null; }

      var vs = compile(gl, gl.VERTEX_SHADER, VERT_SRC), fs = compile(gl, gl.FRAGMENT_SHADER, FRAG_SRC);
      if (!vs || !fs) return null;
      var prog = gl.createProgram();
      if (!prog) return null;
      gl.attachShader(prog, vs); gl.attachShader(prog, fs);
      gl.bindAttribLocation(prog, 0, "aPos");
      gl.linkProgram(prog);
      try { gl.deleteShader(vs); gl.deleteShader(fs); } catch (e) {}
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
        try { warn("program link failed:", gl.getProgramInfoLog(prog)); } catch (e) {}
        try { gl.deleteProgram(prog); } catch (e) {}
        return null;
      }
      var buf = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, buf);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
      var tex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, tex);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
      gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
      gl.useProgram(prog);
      gl.uniform1i(gl.getUniformLocation(prog, "uTex"), 0);
      if (!tex || !buf || gl.getError() !== gl.NO_ERROR) return null;
      var result = {
        gen: gen, outTrack: outTrack, canvas: canvas, gl: gl, prog: prog, tex: tex, buf: buf,
        uGain: gl.getUniformLocation(prog, "uGain"),
        uKnee: gl.getUniformLocation(prog, "uKnee"),
        uInvGamma: gl.getUniformLocation(prog, "uInvGamma"),
        width: 0, height: 0
      };
      ready = true;
      return result;
    } finally {
      if (!ready) releasePipeline(gl, outTrack);
    }
  }

  function applyUniforms(p, s) {
    var gl = p.gl;
    gl.useProgram(p.prog);
    gl.uniform1f(p.uGain, Math.pow(2, s.exposure));
    gl.uniform1f(p.uKnee, s.knee);
    gl.uniform1f(p.uInvGamma, 1 / s.gamma);
  }

  function renderFrame(p, frame) {
    var gl = p.gl;
    var w = frame.displayWidth || frame.codedWidth || 0, h = frame.displayHeight || frame.codedHeight || 0;
    if (!w || !h) return null;
    if (p.width !== w || p.height !== h) {
      p.width = w; p.height = h;
      p.canvas.width = w; p.canvas.height = h;
    }
    gl.viewport(0, 0, w, h);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, p.tex);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, frame);
    applyUniforms(p, settings);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    if (gl.isContextLost() || gl.getError() !== gl.NO_ERROR) throw new Error("WebGL draw failed");
    var init = { timestamp: frame.timestamp, alpha: "discard" };
    if (typeof frame.duration === "number") init.duration = frame.duration;
    if (frame.rotation) init.rotation = frame.rotation;
    try {
      return new W.VideoFrame(p.canvas, init);
    } catch (e) {
      try { return new W.VideoFrame(p.canvas, { timestamp: frame.timestamp }); } catch (e2) { return null; }
    }
  }

  /* ---------- track processor (Fluxer TrackProcessor interface) ---------- */
  var pipelines = [];

  function ToneMapProcessor(rawTrack) {
    this.name = "hdr-stream-tonemap";
    this.processedTrack = undefined;
    this._raw = rawTrack;
    this._st = null;
    this._destroyed = false;
  }

  ToneMapProcessor.prototype.init = function (ctx) {
    var self = this;
    var raw = (ctx && ctx.track) || self._raw;
    if (!raw || raw.readyState === "ended") return Promise.reject(new Error("hdr-tonemap: no source track"));
    var p = buildPipeline();
    if (!p) return Promise.reject(new Error("hdr-tonemap: pipeline unavailable"));
    var st = {
      proc: self, p: p, raw: raw, localTrack: ctx && ctx.localTrack,
      reader: null, writer: null, framesIn: 0, framesOut: 0, errors: 0,
      fps: 0, lastFpsAt: 0, lastFpsCount: 0, startedAt: Date.now(),
      stallTimer: 0, closed: false, lastError: ""
    };
    self._st = st;
    self.processedTrack = p.outTrack;
    try {
      p.outTrack.contentHint = raw.contentHint || "detail";
      p.outTrack.enabled = raw.enabled !== false;
    } catch (e) {}

    var proc, reader, writer;
    try {
      proc = new W.MediaStreamTrackProcessor({ track: raw });
      st.reader = reader = proc.readable.getReader();
      st.writer = writer = p.gen.writable.getWriter();
    } catch (e) {
      self._finish();
      return Promise.reject(new Error("hdr-tonemap: processor setup failed: " + (e && e.message || e)));
    }
    function watchWrite() {
      st.stallTimer = setTimeout(function () {
        if (!st.closed) self._fail("output stalled for " + STALL_MS + " ms");
      }, STALL_MS);
    }
    st.onEnd = function () { if (!st.closed) self._fail("capture ended"); };
    st.onLost = function () { if (!st.closed) self._fail("WebGL context lost"); };
    raw.addEventListener("ended", st.onEnd);
    p.canvas.addEventListener("webglcontextlost", st.onLost);
    watchWrite();
    // A static desktop can go silent. Time out the first frame and blocked writes,
    // not the wait for the next input frame. Close frames even on rejection.
    async function pump() {
      try {
        while (!st.closed && !st.failing) {
          var res = await reader.read();
          if (res.done) { if (!st.closed) st.onEnd(); return; }
          var frame = res.value, out;
          try {
            if (st.closed || st.failing) return;
            st.framesIn++;
            out = renderFrame(p, frame);
          } finally { frame.close(); }
          if (!out) throw new Error("could not create video frame");
          try {
            if (!st.stallTimer) watchWrite();
            await writer.write(out);
            st.framesOut++;
          } finally {
            clearTimeout(st.stallTimer);
            st.stallTimer = 0;
            out.close();
          }
        }
      } catch (e) {
        if (!st.closed) { st.errors++; self._fail(String(e && e.message || e)); }
      }
    }
    pump();
    pipelines.push(st);
    log("tone-map active", p.canvas.width + "x" + p.canvas.height, JSON.stringify(settings));
    themePanel.show(st);
    return Promise.resolve();
  };

  ToneMapProcessor.prototype._finish = function () {
    var st = this._st;
    if (!st || st.closed) return;
    st.closed = true;
    try { st.raw.removeEventListener("ended", st.onEnd); } catch (e) {}
    try { st.p.canvas.removeEventListener("webglcontextlost", st.onLost); } catch (e) {}
    if (st.stallTimer) { clearTimeout(st.stallTimer); st.stallTimer = 0; }
    try {
      var wc = st.writer && st.writer.abort();
      if (wc && typeof wc.catch === "function") wc.catch(function () {});
    } catch (e) {}
    try {
      var rc = st.reader && st.reader.cancel();
      if (rc && typeof rc.catch === "function") rc.catch(function () {});
    } catch (e) {}
    releasePipeline(st.p.gl, st.p.outTrack);
    dropPipeline(st);
  };

  ToneMapProcessor.prototype._fail = async function (reason) {
    var st = this._st;
    if (!st || st.closed || st.failing) return;
    st.failing = true;
    st.lastError = reason;
    warn("falling back to raw capture:", reason);
    try {
      // The pinned SDK's second argument means KEEP the processor element.
      // Match by identity: a late failure must not detach a newer processor.
      await st.localTrack.stopProcessorIfCurrent(this, false);
    } catch (e) { warn("raw restore failed:", e && e.message || e); }
    finally { if (this._st === st) this._finish(); }
  };

  ToneMapProcessor.prototype.restart = function (ctx) {
    this._finish();
    this.processedTrack = undefined;
    return this.init(ctx);
  };

  ToneMapProcessor.prototype.destroy = function () {
    this._destroyed = true;
    this._finish();
    this.processedTrack = undefined;
    try { themePanel.hideSt(this); } catch (e) {}
    return Promise.resolve();
  };

  function dropPipeline(st) {
    var i = pipelines.indexOf(st);
    if (i >= 0) pipelines.splice(i, 1);
    try { themePanel.hideSt(st); } catch (e) {}
  }

  /* ---------- floating trim panel (shadow DOM, app-window only) ---------- */
  var PANEL_CSS = [
    ":host{all:initial}",
    ".card{position:fixed;right:16px;bottom:88px;width:264px;padding:10px 12px 9px;border-radius:10px;",
    "background:rgba(16,17,22,.94);color:#e9eaf0;font:12px/1.4 system-ui,'Segoe UI',sans-serif;",
    "box-shadow:0 8px 28px rgba(0,0,0,.5);border:1px solid rgba(255,255,255,.10);user-select:none;pointer-events:auto}",
    ".hd{display:flex;align-items:center;gap:6px;margin-bottom:6px;cursor:move}",
    ".dot{width:7px;height:7px;border-radius:50%;background:#3ddc84;box-shadow:0 0 6px #3ddc84;flex:none}",
    ".ttl{font-weight:600;font-size:12px;flex:1}",
    "button{all:unset;cursor:pointer;color:#aeb3c2;font-size:14px;line-height:1;padding:2px 4px;border-radius:4px}",
    "button:hover{background:rgba(255,255,255,.1);color:#fff}",
    ".row{display:grid;grid-template-columns:74px 1fr 38px;align-items:center;gap:6px;margin:5px 0}",
    ".lbl{color:#aeb3c2;font-size:11px}",
    ".val{text-align:right;font-variant-numeric:tabular-nums;color:#dfe2ea;font-size:11px}",
    "input[type=range]{all:unset;width:100%;height:14px;position:relative;cursor:pointer}",
    "input[type=range]::-webkit-slider-runnable-track{height:3px;background:#3a3f4d;border-radius:2px}",
    "input[type=range]::-webkit-slider-thumb{-webkit-appearance:none;width:12px;height:12px;margin-top:-4.5px;border-radius:50%;background:#7c9cff}",
    ".ft{display:flex;justify-content:space-between;align-items:center;margin-top:6px;color:#868c9e;font-size:10.5px}",
    ".chip{position:fixed;right:16px;bottom:88px;padding:5px 9px;border-radius:14px;background:rgba(16,17,22,.92);",
    "color:#e9eaf0;font:11px system-ui,'Segoe UI',sans-serif;border:1px solid rgba(255,255,255,.12);cursor:pointer;",
    "display:flex;align-items:center;gap:5px;pointer-events:auto}",
    ".off{color:#ffb4a8}"
  ].join("");

  var themePanel = (function () {
    var host = null, root = null, card = null, chip = null, els = null, stat = null, tick = 0;
    var bound = "";

    function mk(tag, cls, text) {
      var e = W.document.createElement(tag);
      if (cls) e.className = cls;
      if (text != null) e.textContent = text;
      return e;
    }
    function fmt(k, v) {
      if (k === "exposure") return (v > 0 ? "+" : "") + v.toFixed(2) + " EV";
      return v.toFixed(2);
    }
    function slider(key, label) {
      var row = mk("div", "row");
      row.appendChild(mk("span", "lbl", label));
      var inp = W.document.createElement("input");
      inp.type = "range"; inp.min = RANGE[key][0]; inp.max = RANGE[key][1]; inp.step = key === "exposure" ? 0.05 : 0.01;
      inp.value = settings[key];
      row.appendChild(inp);
      var val = mk("span", "val", fmt(key, settings[key]));
      row.appendChild(val);
      inp.addEventListener("input", function () {
        settings[key] = +inp.value;
        sanitize(settings);
        val.textContent = fmt(key, settings[key]);
        for (var i = 0; i < pipelines.length; i++) { try { applyUniforms(pipelines[i].p, settings); } catch (e) {} }
        saveSettings();
      });
      els[key] = { inp: inp, val: val };
      return row;
    }

    function build() {
      if (host) return;
      if (!W.document || !W.document.documentElement) return;
      host = W.document.createElement("div");
      host.setAttribute("data-fluxer-hdr-tm", "");
      host.style.cssText = "position:fixed;inset:0;pointer-events:none;z-index:2147483000;";
      root = host.attachShadow ? host.attachShadow({ mode: "open" }) : host;
      var style = W.document.createElement("style");
      style.textContent = PANEL_CSS;
      root.appendChild(style);

      card = mk("div", "card");
      var hd = mk("div", "hd");
      hd.appendChild(mk("span", "dot"));
      hd.appendChild(mk("span", "ttl", "HDR → SDR tone map"));
      var close = mk("button", "", "×"); close.title = "Collapse";
      hd.appendChild(close);
      card.appendChild(hd);

      els = {};
      card.appendChild(slider("exposure", "Exposure"));
      card.appendChild(slider("gamma", "Gamma"));
      card.appendChild(slider("knee", "Highlight knee"));

      var ft = mk("div", "ft");
      stat = mk("span", "", "starting…");
      ft.appendChild(stat);
      var raw = mk("button", "", "Use raw"); raw.title = "Stop the tone map for this share";
      raw.addEventListener("click", function () {
        for (var i = pipelines.length - 1; i >= 0; i--) { try { pipelines[i].proc._fail("disabled by user"); } catch (e) {} }
      });
      ft.appendChild(raw);
      card.appendChild(ft);

      chip = mk("div", "chip");
      chip.appendChild(mk("span", "dot"));
      chip.appendChild(mk("span", "", "HDR→SDR"));
      chip.style.display = "none";
      chip.addEventListener("click", function () { collapsed(false); });

      close.addEventListener("click", function () { collapsed(true); });
      hd.addEventListener("pointerdown", function (ev) {
        if (ev.target === close) return;
        try { hd.setPointerCapture(ev.pointerId); } catch (e) {}
        var r = card.getBoundingClientRect(), ox = ev.clientX - r.left, oy = ev.clientY - r.top;
        var mv = function (e2) {
          card.style.left = clamp(e2.clientX - ox, 0, (W.innerWidth || 1280) - 40) + "px";
          card.style.top = clamp(e2.clientY - oy, 0, (W.innerHeight || 800) - 30) + "px";
          card.style.right = "auto"; card.style.bottom = "auto";
        };
        var up = function () { try { hd.removeEventListener("pointermove", mv); } catch (e) {} try { hd.removeEventListener("pointerup", up); } catch (e) {} };
        hd.addEventListener("pointermove", mv);
        hd.addEventListener("pointerup", up);
      });
      root.appendChild(card);
      root.appendChild(chip);
      W.document.documentElement.appendChild(host);


    }

    function collapsed(on) {
      if (!card) return;
      card.style.display = on ? "none" : "block";
      chip.style.display = on ? "flex" : "none";
    }
    function refresh() {
      if (!stat) return;
      var st = pipelines[pipelines.length - 1];
      if (!st) { stat.textContent = "track released"; return; }
      var now = Date.now();
      if (now - st.lastFpsAt >= 1000) {
        var d = st.framesOut - st.lastFpsCount;
        if (st.lastFpsAt) st.fps = Math.round(d * 1000 / (now - st.lastFpsAt));
        st.lastFpsAt = now; st.lastFpsCount = st.framesOut;
      }
      stat.textContent = (st.p.width || 0) + "×" + (st.p.height || 0) + " · " + (st.fps || 0) + " fps · " + st.framesOut + " frames" + (st.errors ? " · err " + st.errors : "");
    }
    return {
      show: function (st) {
        try {
          build();
          if (card && !tick) tick = setInterval(refresh, 500);
          var sig = JSON.stringify(settings);
          if (els && sig !== bound) {
            bound = sig;
            for (var k in els) { try { els[k].inp.value = settings[k]; els[k].val.textContent = fmt(k, settings[k]); } catch (e) {} }
          }
          if (card) { card.style.display = "block"; chip.style.display = "none"; }
        } catch (e) {}
      },
      hideSt: function (st) {
        try { if (!pipelines.length) { if (tick) { clearInterval(tick); tick = 0; } if (card) { card.style.display = "none"; chip.style.display = "none"; } } } catch (e) {}
      },
      destroy: function () {
        try { if (tick) clearInterval(tick); tick = 0; if (host && host.remove) host.remove(); } catch (e) {}
        host = null; root = null; card = null; chip = null; els = null; stat = null;
      }
    };
  })();

  /* ---------- hook entry point ---------- */
  function attach(localTrack, rawTrack) {
    try {
      var gate = W.electron?.hdrStreamFix;
      if (!gate || gate.enabled !== true) return false;
      if (!localTrack || typeof localTrack.setProcessor !== "function") return false;
      if (typeof localTrack.stopProcessorIfCurrent !== "function" || localTrack.getProcessor?.()) return false;
      if (!rawTrack) rawTrack = localTrack.rawTrack;
      if (!rawTrack || rawTrack.kind === "audio" || rawTrack.readyState === "ended") return false;
      var proc = new ToneMapProcessor(rawTrack);
      return (async function () {
        try {
          await localTrack.setProcessor(proc);
          return true;
        } catch (e) {
          // replaceTrack can reject AFTER the SDK assigned the processor.
          warn("processor rejected, restoring raw capture:", e && e.message || e);
          try { await localTrack.stopProcessorIfCurrent(proc, false); } catch (err) { warn("raw restore failed:", err); }
          await proc.destroy();
          return false;
        }
      })();
    } catch (e) {
      warn("attach failed:", e && e.message || e);
      return false;
    }
  }

  function info() {
    var gate = W.electron?.hdrStreamFix || null;
    var hdr = null;
    try { hdr = !!(W.matchMedia && W.matchMedia("(dynamic-range: high)").matches); } catch (e) {}
    return {
      version: VERSION,
      gate: gate,
      hdrDisplay: hdr,
      supported: !!(W.MediaStreamTrackProcessor && (W.MediaStreamTrackGenerator || W.VideoTrackGenerator) && typeof W.OffscreenCanvas === "function"),
      settings: sanitize(settings),
      active: pipelines.map(function (st) {
        return {
          width: st.p.width, height: st.p.height, fps: st.fps, framesIn: st.framesIn, framesOut: st.framesOut,
          errors: st.errors, lastError: st.lastError, label: st.raw.label || "", startedAt: st.startedAt
        };
      }),
      ua: (W.navigator && W.navigator.userAgent) || ""
    };
  }

  function configure(patch) {
    settings = sanitize(Object.assign({}, settings, patch || {}));
    saveSettings();
    try { if (pipelines.length) themePanel.show(); } catch (e) {}
    for (var i = 0; i < pipelines.length; i++) { try { applyUniforms(pipelines[i].p, settings); } catch (e) {} }
    return sanitize(settings);
  }

  W.__fluxerHdrTm = {
    version: VERSION,
    attach: attach,
    info: info,
    configure: configure,
    toneMapRGB: toneMapRGB,
    sanitize: sanitize,
    get settings() { return sanitize(settings); },
    get pipelines() { return pipelines; }
  };
  if (W.electron?.hdrStreamFix && W.electron?.hdrStreamFix.enabled === true) log("module ready (gate on)", "supported=" + info().supported);
})();