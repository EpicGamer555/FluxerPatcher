/* rx-chain-core.js — streaming receive-side denoise chain: DeepFilterNet3 (48k) -> GTCRN (16k) -> DTLN (16k).
 * Pure streaming core, shared verbatim between the Fluxer renderer worker asset and the Node verification harness.
 * No Node dependencies; ORT is injected (onnxruntime-web in the browser, onnxruntime-node/ort-web in tests).
 * The embedded FFT is fft.js v4.0.4 (MIT, (c) Fedor Indutny) at the top of this file.
 */
(function () {
  'use strict';
  
function FFT(size) {
  this.size = size | 0;
  if (this.size <= 1 || (this.size & (this.size - 1)) !== 0)
    throw new Error('FFT size must be a power of two and bigger than 1');

  this._csize = size << 1;

  // NOTE: Use of `var` is intentional for old V8 versions
  var table = new Array(this.size * 2);
  for (var i = 0; i < table.length; i += 2) {
    const angle = Math.PI * i / this.size;
    table[i] = Math.cos(angle);
    table[i + 1] = -Math.sin(angle);
  }
  this.table = table;

  // Find size's power of two
  var power = 0;
  for (var t = 1; this.size > t; t <<= 1)
    power++;

  // Calculate initial step's width:
  //   * If we are full radix-4 - it is 2x smaller to give inital len=8
  //   * Otherwise it is the same as `power` to give len=4
  this._width = power % 2 === 0 ? power - 1 : power;

  // Pre-compute bit-reversal patterns
  this._bitrev = new Array(1 << this._width);
  for (var j = 0; j < this._bitrev.length; j++) {
    this._bitrev[j] = 0;
    for (var shift = 0; shift < this._width; shift += 2) {
      var revShift = this._width - shift - 2;
      this._bitrev[j] |= ((j >>> shift) & 3) << revShift;
    }
  }

  this._out = null;
  this._data = null;
  this._inv = 0;
}

FFT.prototype.fromComplexArray = function fromComplexArray(complex, storage) {
  var res = storage || new Array(complex.length >>> 1);
  for (var i = 0; i < complex.length; i += 2)
    res[i >>> 1] = complex[i];
  return res;
};

FFT.prototype.createComplexArray = function createComplexArray() {
  const res = new Array(this._csize);
  for (var i = 0; i < res.length; i++)
    res[i] = 0;
  return res;
};

FFT.prototype.toComplexArray = function toComplexArray(input, storage) {
  var res = storage || this.createComplexArray();
  for (var i = 0; i < res.length; i += 2) {
    res[i] = input[i >>> 1];
    res[i + 1] = 0;
  }
  return res;
};

FFT.prototype.completeSpectrum = function completeSpectrum(spectrum) {
  var size = this._csize;
  var half = size >>> 1;
  for (var i = 2; i < half; i += 2) {
    spectrum[size - i] = spectrum[i];
    spectrum[size - i + 1] = -spectrum[i + 1];
  }
};

FFT.prototype.transform = function transform(out, data) {
  if (out === data)
    throw new Error('Input and output buffers must be different');

  this._out = out;
  this._data = data;
  this._inv = 0;
  this._transform4();
  this._out = null;
  this._data = null;
};

FFT.prototype.realTransform = function realTransform(out, data) {
  if (out === data)
    throw new Error('Input and output buffers must be different');

  this._out = out;
  this._data = data;
  this._inv = 0;
  this._realTransform4();
  this._out = null;
  this._data = null;
};

FFT.prototype.inverseTransform = function inverseTransform(out, data) {
  if (out === data)
    throw new Error('Input and output buffers must be different');

  this._out = out;
  this._data = data;
  this._inv = 1;
  this._transform4();
  for (var i = 0; i < out.length; i++)
    out[i] /= this.size;
  this._out = null;
  this._data = null;
};

// radix-4 implementation
//
// NOTE: Uses of `var` are intentional for older V8 version that do not
// support both `let compound assignments` and `const phi`
FFT.prototype._transform4 = function _transform4() {
  var out = this._out;
  var size = this._csize;

  // Initial step (permute and transform)
  var width = this._width;
  var step = 1 << width;
  var len = (size / step) << 1;

  var outOff;
  var t;
  var bitrev = this._bitrev;
  if (len === 4) {
    for (outOff = 0, t = 0; outOff < size; outOff += len, t++) {
      const off = bitrev[t];
      this._singleTransform2(outOff, off, step);
    }
  } else {
    // len === 8
    for (outOff = 0, t = 0; outOff < size; outOff += len, t++) {
      const off = bitrev[t];
      this._singleTransform4(outOff, off, step);
    }
  }

  // Loop through steps in decreasing order
  var inv = this._inv ? -1 : 1;
  var table = this.table;
  for (step >>= 2; step >= 2; step >>= 2) {
    len = (size / step) << 1;
    var quarterLen = len >>> 2;

    // Loop through offsets in the data
    for (outOff = 0; outOff < size; outOff += len) {
      // Full case
      var limit = outOff + quarterLen;
      for (var i = outOff, k = 0; i < limit; i += 2, k += step) {
        const A = i;
        const B = A + quarterLen;
        const C = B + quarterLen;
        const D = C + quarterLen;

        // Original values
        const Ar = out[A];
        const Ai = out[A + 1];
        const Br = out[B];
        const Bi = out[B + 1];
        const Cr = out[C];
        const Ci = out[C + 1];
        const Dr = out[D];
        const Di = out[D + 1];

        // Middle values
        const MAr = Ar;
        const MAi = Ai;

        const tableBr = table[k];
        const tableBi = inv * table[k + 1];
        const MBr = Br * tableBr - Bi * tableBi;
        const MBi = Br * tableBi + Bi * tableBr;

        const tableCr = table[2 * k];
        const tableCi = inv * table[2 * k + 1];
        const MCr = Cr * tableCr - Ci * tableCi;
        const MCi = Cr * tableCi + Ci * tableCr;

        const tableDr = table[3 * k];
        const tableDi = inv * table[3 * k + 1];
        const MDr = Dr * tableDr - Di * tableDi;
        const MDi = Dr * tableDi + Di * tableDr;

        // Pre-Final values
        const T0r = MAr + MCr;
        const T0i = MAi + MCi;
        const T1r = MAr - MCr;
        const T1i = MAi - MCi;
        const T2r = MBr + MDr;
        const T2i = MBi + MDi;
        const T3r = inv * (MBr - MDr);
        const T3i = inv * (MBi - MDi);

        // Final values
        const FAr = T0r + T2r;
        const FAi = T0i + T2i;

        const FCr = T0r - T2r;
        const FCi = T0i - T2i;

        const FBr = T1r + T3i;
        const FBi = T1i - T3r;

        const FDr = T1r - T3i;
        const FDi = T1i + T3r;

        out[A] = FAr;
        out[A + 1] = FAi;
        out[B] = FBr;
        out[B + 1] = FBi;
        out[C] = FCr;
        out[C + 1] = FCi;
        out[D] = FDr;
        out[D + 1] = FDi;
      }
    }
  }
};

// radix-2 implementation
//
// NOTE: Only called for len=4
FFT.prototype._singleTransform2 = function _singleTransform2(outOff, off,
                                                             step) {
  const out = this._out;
  const data = this._data;

  const evenR = data[off];
  const evenI = data[off + 1];
  const oddR = data[off + step];
  const oddI = data[off + step + 1];

  const leftR = evenR + oddR;
  const leftI = evenI + oddI;
  const rightR = evenR - oddR;
  const rightI = evenI - oddI;

  out[outOff] = leftR;
  out[outOff + 1] = leftI;
  out[outOff + 2] = rightR;
  out[outOff + 3] = rightI;
};

// radix-4
//
// NOTE: Only called for len=8
FFT.prototype._singleTransform4 = function _singleTransform4(outOff, off,
                                                             step) {
  const out = this._out;
  const data = this._data;
  const inv = this._inv ? -1 : 1;
  const step2 = step * 2;
  const step3 = step * 3;

  // Original values
  const Ar = data[off];
  const Ai = data[off + 1];
  const Br = data[off + step];
  const Bi = data[off + step + 1];
  const Cr = data[off + step2];
  const Ci = data[off + step2 + 1];
  const Dr = data[off + step3];
  const Di = data[off + step3 + 1];

  // Pre-Final values
  const T0r = Ar + Cr;
  const T0i = Ai + Ci;
  const T1r = Ar - Cr;
  const T1i = Ai - Ci;
  const T2r = Br + Dr;
  const T2i = Bi + Di;
  const T3r = inv * (Br - Dr);
  const T3i = inv * (Bi - Di);

  // Final values
  const FAr = T0r + T2r;
  const FAi = T0i + T2i;

  const FBr = T1r + T3i;
  const FBi = T1i - T3r;

  const FCr = T0r - T2r;
  const FCi = T0i - T2i;

  const FDr = T1r - T3i;
  const FDi = T1i + T3r;

  out[outOff] = FAr;
  out[outOff + 1] = FAi;
  out[outOff + 2] = FBr;
  out[outOff + 3] = FBi;
  out[outOff + 4] = FCr;
  out[outOff + 5] = FCi;
  out[outOff + 6] = FDr;
  out[outOff + 7] = FDi;
};

// Real input radix-4 implementation
FFT.prototype._realTransform4 = function _realTransform4() {
  var out = this._out;
  var size = this._csize;

  // Initial step (permute and transform)
  var width = this._width;
  var step = 1 << width;
  var len = (size / step) << 1;

  var outOff;
  var t;
  var bitrev = this._bitrev;
  if (len === 4) {
    for (outOff = 0, t = 0; outOff < size; outOff += len, t++) {
      const off = bitrev[t];
      this._singleRealTransform2(outOff, off >>> 1, step >>> 1);
    }
  } else {
    // len === 8
    for (outOff = 0, t = 0; outOff < size; outOff += len, t++) {
      const off = bitrev[t];
      this._singleRealTransform4(outOff, off >>> 1, step >>> 1);
    }
  }

  // Loop through steps in decreasing order
  var inv = this._inv ? -1 : 1;
  var table = this.table;
  for (step >>= 2; step >= 2; step >>= 2) {
    len = (size / step) << 1;
    var halfLen = len >>> 1;
    var quarterLen = halfLen >>> 1;
    var hquarterLen = quarterLen >>> 1;

    // Loop through offsets in the data
    for (outOff = 0; outOff < size; outOff += len) {
      for (var i = 0, k = 0; i <= hquarterLen; i += 2, k += step) {
        var A = outOff + i;
        var B = A + quarterLen;
        var C = B + quarterLen;
        var D = C + quarterLen;

        // Original values
        var Ar = out[A];
        var Ai = out[A + 1];
        var Br = out[B];
        var Bi = out[B + 1];
        var Cr = out[C];
        var Ci = out[C + 1];
        var Dr = out[D];
        var Di = out[D + 1];

        // Middle values
        var MAr = Ar;
        var MAi = Ai;

        var tableBr = table[k];
        var tableBi = inv * table[k + 1];
        var MBr = Br * tableBr - Bi * tableBi;
        var MBi = Br * tableBi + Bi * tableBr;

        var tableCr = table[2 * k];
        var tableCi = inv * table[2 * k + 1];
        var MCr = Cr * tableCr - Ci * tableCi;
        var MCi = Cr * tableCi + Ci * tableCr;

        var tableDr = table[3 * k];
        var tableDi = inv * table[3 * k + 1];
        var MDr = Dr * tableDr - Di * tableDi;
        var MDi = Dr * tableDi + Di * tableDr;

        // Pre-Final values
        var T0r = MAr + MCr;
        var T0i = MAi + MCi;
        var T1r = MAr - MCr;
        var T1i = MAi - MCi;
        var T2r = MBr + MDr;
        var T2i = MBi + MDi;
        var T3r = inv * (MBr - MDr);
        var T3i = inv * (MBi - MDi);

        // Final values
        var FAr = T0r + T2r;
        var FAi = T0i + T2i;

        var FBr = T1r + T3i;
        var FBi = T1i - T3r;

        out[A] = FAr;
        out[A + 1] = FAi;
        out[B] = FBr;
        out[B + 1] = FBi;

        // Output final middle point
        if (i === 0) {
          var FCr = T0r - T2r;
          var FCi = T0i - T2i;
          out[C] = FCr;
          out[C + 1] = FCi;
          continue;
        }

        // Do not overwrite ourselves
        if (i === hquarterLen)
          continue;

        // In the flipped case:
        // MAi = -MAi
        // MBr=-MBi, MBi=-MBr
        // MCr=-MCr
        // MDr=MDi, MDi=MDr
        var ST0r = T1r;
        var ST0i = -T1i;
        var ST1r = T0r;
        var ST1i = -T0i;
        var ST2r = -inv * T3i;
        var ST2i = -inv * T3r;
        var ST3r = -inv * T2i;
        var ST3i = -inv * T2r;

        var SFAr = ST0r + ST2r;
        var SFAi = ST0i + ST2i;

        var SFBr = ST1r + ST3i;
        var SFBi = ST1i - ST3r;

        var SA = outOff + quarterLen - i;
        var SB = outOff + halfLen - i;

        out[SA] = SFAr;
        out[SA + 1] = SFAi;
        out[SB] = SFBr;
        out[SB + 1] = SFBi;
      }
    }
  }
};

// radix-2 implementation
//
// NOTE: Only called for len=4
FFT.prototype._singleRealTransform2 = function _singleRealTransform2(outOff,
                                                                     off,
                                                                     step) {
  const out = this._out;
  const data = this._data;

  const evenR = data[off];
  const oddR = data[off + step];

  const leftR = evenR + oddR;
  const rightR = evenR - oddR;

  out[outOff] = leftR;
  out[outOff + 1] = 0;
  out[outOff + 2] = rightR;
  out[outOff + 3] = 0;
};

// radix-4
//
// NOTE: Only called for len=8
FFT.prototype._singleRealTransform4 = function _singleRealTransform4(outOff,
                                                                     off,
                                                                     step) {
  const out = this._out;
  const data = this._data;
  const inv = this._inv ? -1 : 1;
  const step2 = step * 2;
  const step3 = step * 3;

  // Original values
  const Ar = data[off];
  const Br = data[off + step];
  const Cr = data[off + step2];
  const Dr = data[off + step3];

  // Pre-Final values
  const T0r = Ar + Cr;
  const T1r = Ar - Cr;
  const T2r = Br + Dr;
  const T3r = inv * (Br - Dr);

  // Final values
  const FAr = T0r + T2r;

  const FBr = T1r;
  const FBi = -T3r;

  const FCr = T0r - T2r;

  const FDr = T1r;
  const FDi = T3r;

  out[outOff] = FAr;
  out[outOff + 1] = 0;
  out[outOff + 2] = FBr;
  out[outOff + 3] = FBi;
  out[outOff + 4] = FCr;
  out[outOff + 5] = 0;
  out[outOff + 6] = FDr;
  out[outOff + 7] = FDi;
};

  var HALF = 257, NFFT = 512, HOP_G = 256, HOP_D = 128, RES_HALF = 48;

  var SQRTHANN = new Float32Array(NFFT);
  for (var i = 0; i < NFFT; i++) SQRTHANN[i] = Math.sqrt(0.5 - 0.5 * Math.cos(2 * Math.PI * i / NFFT));
  var RESWIN = new Float32Array(2 * RES_HALF + 1);
  for (var j = 0; j < RESWIN.length; j++) RESWIN[j] = 0.54 - 0.46 * Math.cos(2 * Math.PI * j / (RESWIN.length - 1));

  var fft512 = new FFT(512);
  var F_IN = new Float64Array(1024), F_OUT = new Float64Array(1024);
  function fft(re, im, inverse) {
    for (var i = 0; i < 512; i++) { F_IN[2 * i] = re[i]; F_IN[2 * i + 1] = im[i]; }
    if (inverse) fft512.inverseTransform(F_OUT, F_IN); else fft512.transform(F_OUT, F_IN);
    for (var k = 0; k < 512; k++) { re[k] = F_OUT[2 * k]; im[k] = F_OUT[2 * k + 1]; }
  }

  function zero(n) { var a = new Float32Array(n); return a; }
  function copyF32(v) { return Float32Array.from(v && v.data ? v.data : v); }
  function concatInto(dst, src) { if (!dst) return src; var r = new Float32Array(dst.length + src.length); r.set(dst); r.set(src, dst.length); return r; }

  // -------- 48k -> 16k decimator (streaming form of resample3(x, false)) --------
  function Down3() { this.ring = new Float32Array(1024); this.nin = 0; this.next = 0; }
  Down3.prototype.push = function (x) {
    var out = [];
    for (var i = 0; i < x.length; i++) {
      this.ring[this.nin & 1023] = x[i];
      this.nin++;
      while (3 * this.next + RES_HALF <= this.nin - 1) {
        var n = this.next, center = n * 3, acc = 0, wsum = 0;
        for (var k = -RES_HALF; k <= RES_HALF; k++) {
          var idx = center + k;
          if (idx < 0) continue;
          var t = idx - center, u = (0.95 / 3) * t;
          var sinc = Math.abs(u) < 1e-8 ? 1 : Math.sin(Math.PI * u) / (Math.PI * u);
          var w = RESWIN[k + RES_HALF] * (0.95 / 3) * sinc;
          acc += this.ring[idx & 1023] * w; wsum += w;
        }
        out.push(wsum !== 0 ? acc / wsum : 0);
        this.next++;
      }
    }
    return Float32Array.from(out);
  };

  // -------- 16k -> 48k interpolator (streaming form of resample3(x, true)) --------
  function Up3() { this.ring = new Float32Array(1024); this.nin = 0; this.next = 0; }
  Up3.prototype.push = function (x) {
    var out = [];
    for (var i = 0; i < x.length; i++) {
      this.ring[this.nin & 1023] = x[i];
      this.nin++;
      while (Math.floor(this.next / 3) + RES_HALF <= this.nin - 1) {
        var n = this.next, center = n / 3, base = Math.floor(center), frac = center - base, acc = 0, wsum = 0;
        for (var k = -RES_HALF; k <= RES_HALF; k++) {
          var idx = base + k;
          if (idx < 0) continue;
          var t = idx - center, u = 0.95 * t;
          var sinc = Math.abs(u) < 1e-8 ? 1 : Math.sin(Math.PI * u) / (Math.PI * u);
          var w = RESWIN[k + RES_HALF] * 0.95 * sinc;
          acc += this.ring[idx & 1023] * w; wsum += w;
        }
        out.push(wsum !== 0 ? acc / wsum : 0);
        this.next++;
      }
    }
    return Float32Array.from(out);
  };

  // -------- DFN model wrapper (DeepFilterNet3, 48k, 512-sample frames) --------
  var DFN_STATES = [
    ['erb_norm_state', [32]],
    ['band_unit_norm_state', [1, 96, 1]],
    ['analysis_mem', [512]],
    ['synthesis_mem', [512]],
    ['rolling_erb_buf', [1, 1, 3, 32]],
    ['rolling_feat_spec_buf', [1, 2, 3, 96]],
    ['rolling_c0_buf', [1, 64, 5, 96]],
    ['rolling_spec_buf_x', [5, 513, 2]],
    ['rolling_spec_buf_y', [7, 513, 2]],
    ['enc_hidden', [1, 1, 256]],
    ['erb_dec_hidden', [2, 1, 256]],
    ['df_dec_hidden', [2, 1, 256]]
  ];

  function DfnModel(ort, session, states) {
    this.ort = ort; this.s = session; this.states = {};
    for (var i = 0; i < DFN_STATES.length; i++) {
      var name = DFN_STATES[i][0], shape = DFN_STATES[i][1];
      var cnt = shape.reduce(function (a, b) { return a * b; }, 1);
      var init = states && states[name];
      this.states[name] = init && init.length === cnt ? Float32Array.from(init) : new Float32Array(cnt);
    }
  }
  DfnModel.prototype.process = async function (frame) {
    var feeds = { input_frame: new this.ort.Tensor('float32', Float32Array.from(frame), [512]) };
    for (var i = 0; i < DFN_STATES.length; i++) {
      feeds[DFN_STATES[i][0]] = new this.ort.Tensor('float32', this.states[DFN_STATES[i][0]], DFN_STATES[i][1]);
    }
    var out = await this.s.run(feeds);
    var enhanced = copyF32(out.enhanced_audio_frame);
    for (var k = 0; k < DFN_STATES.length; k++) {
      var n = DFN_STATES[k][0];
      this.states[n] = copyF32(out['new_' + n]);
    }
    return enhanced;
  };

  // -------- GTCRN streaming STFT (causal framing: frame t = last 512 samples, hop 256) --------
  function GtcrnStream(ort, session) {
    this.ort = ort; this.s = session;
    this.slide = new Float32Array(NFFT);
    this.fill = 0;
    this.ola = new Float32Array(NFFT);
    this.conv = zero(2 * 1 * 16 * 16 * 33);
    this.tra = zero(2 * 3 * 1 * 1 * 16);
    this.inter = zero(2 * 1 * 33 * 16);
  }
  GtcrnStream.prototype.push = async function (x16) {
    var out = null;
    for (var i = 0; i < x16.length; i++) {
      this.slide.copyWithin(0, 1);
      this.slide[NFFT - 1] = x16[i];
      this.fill++;
      if (this.fill === HOP_G) {
        this.fill = 0;
        var e = await this.frame();
        out = concatInto(out, e);
      }
    }
    return out;
  };
  GtcrnStream.prototype.frame = async function () {
    var re = new Float32Array(NFFT), im = new Float32Array(NFFT);
    for (var i = 0; i < NFFT; i++) re[i] = this.slide[i] * SQRTHANN[i];
    fft(re, im, false);
    var mix = new Float32Array(514);
    for (var k = 0; k < HALF; k++) { mix[2 * k] = re[k]; mix[2 * k + 1] = im[k]; }
    var out = await this.s.run({
      mix: new this.ort.Tensor('float32', mix, [1, 257, 1, 2]),
      conv_cache: new this.ort.Tensor('float32', this.conv, [2, 1, 16, 16, 33]),
      tra_cache: new this.ort.Tensor('float32', this.tra, [2, 3, 1, 1, 16]),
      inter_cache: new this.ort.Tensor('float32', this.inter, [2, 1, 33, 16])
    });
    this.conv = copyF32(out.conv_cache_out);
    this.tra = copyF32(out.tra_cache_out);
    this.inter = copyF32(out.inter_cache_out);
    var enh = out.enh.data;
    var bre = new Float32Array(NFFT), bim = new Float32Array(NFFT);
    for (var m = 0; m < HALF; m++) { bre[m] = enh[2 * m]; bim[m] = enh[2 * m + 1]; }
    for (var n2 = HALF; n2 < NFFT; n2++) { bre[n2] = bre[NFFT - n2]; bim[n2] = -bim[NFFT - n2]; }
    fft(bre, bim, true);
    for (var p = 0; p < NFFT; p++) this.ola[p] += bre[p] * SQRTHANN[p];
    var emit = this.ola.slice(0, HOP_G);
    this.ola.copyWithin(0, HOP_G);
    this.ola.fill(0, NFFT - HOP_G);
    return emit;
  };

  // -------- DTLN streaming (512-sample block, hop 128, shift-buffer sum OLA) --------
  function DtlnStream(ort, s1, s2) {
    this.ort = ort; this.s1 = s1; this.s2 = s2;
    this.inBuf = new Float32Array(NFFT);
    this.outBuf = new Float32Array(NFFT);
    this.acc = new Float32Array(HOP_D);
    this.accFill = 0;
    this.st1 = zero(1 * 2 * 128 * 2);
    this.st2 = zero(1 * 2 * 128 * 2);
  }
  DtlnStream.prototype.push = async function (x16) {
    var out = null;
    for (var i = 0; i < x16.length; i++) {
      this.acc[this.accFill++] = x16[i];
      if (this.accFill === HOP_D) {
        this.accFill = 0;
        this.inBuf.copyWithin(0, HOP_D);
        this.inBuf.set(this.acc, NFFT - HOP_D);
        var ob = await this.block(this.inBuf);
        this.outBuf.copyWithin(0, HOP_D);
        this.outBuf.fill(0, NFFT - HOP_D);
        for (var k = 0; k < NFFT; k++) this.outBuf[k] += ob[k];
        out = concatInto(out, this.outBuf.slice(0, HOP_D));
      }
    }
    return out;
  };
  DtlnStream.prototype.block = async function (block) {
    var r = Float32Array.from(block), im = new Float32Array(NFFT);
    fft(r, im, false);
    var mag = new Float32Array(HALF);
    for (var k = 0; k < HALF; k++) mag[k] = Math.hypot(r[k], im[k]);
    var o1 = await this.s1.run({
      input_2: new this.ort.Tensor('float32', mag, [1, 1, 257]),
      input_3: new this.ort.Tensor('float32', this.st1, [1, 2, 128, 2])
    });
    var mask = o1.activation_2.data; // dtln_1 ends in Sigmoid: mask in (0,1)
    this.st1 = copyF32(o1.tf_op_layer_stack_2);
    var eRe = new Float32Array(NFFT), eIm = new Float32Array(NFFT);
    for (var j = 0; j < HALF; j++) {
      var em = mag[j] * mask[j];
      var ph = Math.atan2(im[j], r[j]);
      eRe[j] = em * Math.cos(ph); eIm[j] = em * Math.sin(ph);
    }
    for (var m = HALF; m < NFFT; m++) { eRe[m] = eRe[NFFT - m]; eIm[m] = -eIm[NFFT - m]; }
    fft(eRe, eIm, true);
    var o2 = await this.s2.run({
      input_4: new this.ort.Tensor('float32', eRe, [1, 1, 512]),
      input_5: new this.ort.Tensor('float32', this.st2, [1, 2, 128, 2])
    });
    this.st2 = copyF32(o2.tf_op_layer_stack_5);
    return copyF32(o2.conv1d_3);
  };

  // -------- Echo cancel / dereverb: WPE (weighted prediction error) on 16 kHz STFT --------
  // Single-channel late-reverb / echo-tail suppressor for the incoming (far-end) audio.
  // Per frequency bin it predicts the current spectrum from delayed frames (DRV_D frames back,
  // DRV_N taps) with a recursive covariance and subtracts it: d_t = y_t - w^H z_t. Causal,
  // no model, no look-ahead; works on echo tails from the talker's mic/speakers and room reverb.
  var DRV_N = 10;       // filter taps (16 kHz frames of 16 ms -> covers 48..192 ms of tail)
  var DRV_D = 3;        // prediction delay in frames (48 ms; keeps the direct speech untouched)
  var DRV_L = 0.99;     // covariance forgetting factor (~1.6 s at 16 kHz hop 256)
  var DRV_REG = 1e-9;
  function DerevStream() {
    this.slide = new Float32Array(NFFT);
    this.fill = 0;
    this.ola = new Float32Array(NFFT);
    var HL = DRV_D + DRV_N, h;
    this.histRe = []; this.histIm = [];
    for (h = 0; h < HL; h++) { this.histRe.push(new Float64Array(HALF)); this.histIm.push(new Float64Array(HALF)); }
    this.histPos = 0;
    this.Rre = new Float64Array(HALF * DRV_N * DRV_N);
    this.Rim = new Float64Array(HALF * DRV_N * DRV_N);
    this.rre = new Float64Array(HALF * DRV_N);
    this.rim = new Float64Array(HALF * DRV_N);
    this.wre = new Float64Array(HALF * DRV_N);
    this.wim = new Float64Array(HALF * DRV_N);
    var k, i;
    for (k = 0; k < HALF; k++) for (i = 0; i < DRV_N; i++) this.Rre[(k * DRV_N + i) * DRV_N + i] = 1e-4;
    this.zr = new Float64Array(DRV_N); this.zi = new Float64Array(DRV_N);
    this.Lr = new Float64Array(DRV_N * DRV_N); this.Li = new Float64Array(DRV_N * DRV_N);
    this.yr = new Float64Array(DRV_N); this.yi = new Float64Array(DRV_N);
    this.curRe = new Float64Array(HALF); this.curIm = new Float64Array(HALF);
    this.outRe = new Float64Array(NFFT); this.outIm = new Float64Array(NFFT);
    this.fRe = new Float32Array(NFFT); this.fIm = new Float32Array(NFFT);
    this.slot = new Int32Array(DRV_N);
    this.emitBuf = new Float32Array(HOP_G);
  }
  DerevStream.prototype.push = function (x16) {
    var out = null;
    for (var i = 0; i < x16.length; i++) {
      this.slide.copyWithin(0, 1);
      this.slide[NFFT - 1] = x16[i];
      this.fill++;
      if (this.fill === HOP_G) {
        this.fill = 0;
        out = concatInto(out, this.frameStep());
      }
    }
    return out;
  };
  DerevStream.prototype.frameStep = function () {
    var N = DRV_N, D = DRV_D, HL = D + N, k, i, j, m;
    var re = this.fRe, im = this.fIm;
    im.fill(0);
    for (i = 0; i < NFFT; i++) re[i] = this.slide[i] * SQRTHANN[i];
    fft(re, im, false);
    var pos = this.histPos;
    var slot = this.slot;
    for (i = 0; i < N; i++) { var s = pos - D - i; while (s < 0) s += HL; slot[i] = s % HL; }
    var Rre = this.Rre, Rim = this.Rim, rre = this.rre, rim = this.rim, wre = this.wre, wim = this.wim;
    var zr = this.zr, zi = this.zi, Lr = this.Lr, Li = this.Li, yr = this.yr, yi = this.yi;
    var outRe = this.outRe, outIm = this.outIm;
    for (k = 0; k < HALF; k++) {
      var yre = re[k], yim = im[k];
      for (i = 0; i < N; i++) { var hs = slot[i]; zr[i] = this.histRe[hs][k]; zi[i] = this.histIm[hs][k]; }
      // d = y - sum_i conj(w_i) * z_i
      var dre = yre, dim = yim;
      var wb = k * N;
      for (i = 0; i < N; i++) {
        var wr = wre[wb + i], wi = wim[wb + i], xr = zr[i], xi = zi[i];
        dre -= wr * xr + wi * xi;
        dim -= wr * xi - wi * xr;
      }
      outRe[k] = dre; outIm[k] = dim;
      // covariance update with weight 1/|d|^2
      var den = dre * dre + dim * dim + 1e-9, phi = 1 / den;
      var Rb = k * N * N, rb = k * N;
      for (i = 0; i < N; i++) {
        for (j = 0; j < N; j++) {
          var idx = Rb + i * N + j;
          var zri = zr[i], zii = zi[i], zrj = zr[j], zij = zi[j];
          Rre[idx] = DRV_L * Rre[idx] + phi * (zri * zrj + zii * zij);
          Rim[idx] = DRV_L * Rim[idx] + phi * (zii * zrj - zri * zij);
        }
        var zri2 = zr[i], zii2 = zi[i];
        rre[rb + i] = DRV_L * rre[rb + i] + phi * (zri2 * yre + zii2 * yim);
        rim[rb + i] = DRV_L * rim[rb + i] + phi * (zii2 * yre - zri2 * yim);
      }
      // complex Cholesky of R + reg*I (Hermitian lower L: R = L L^H)
      for (i = 0; i < N; i++) {
        for (j = 0; j <= i; j++) {
          var idx2 = Rb + i * N + j;
          var sr = Rre[idx2], si = Rim[idx2];
          for (m = 0; m < j; m++) {
            var amr = Lr[i * N + m], ami = Li[i * N + m], bcr = Lr[j * N + m], bci = Li[j * N + m];
            // L[i,m] * conj(L[j,m])
            sr -= amr * bcr + ami * bci;
            si -= ami * bcr - amr * bci;
          }
          if (i === j) {
            Lr[i * N + i] = Math.sqrt(Math.max(sr + DRV_REG, 1e-12));
            Li[i * N + i] = 0;
          } else {
            var dd = Lr[j * N + j];
            Lr[i * N + j] = sr / dd;
            Li[i * N + j] = si / dd;
          }
        }
      }
      // forward solve L y = r
      for (i = 0; i < N; i++) {
        var fr = rre[rb + i], fi = rim[rb + i];
        for (m = 0; m < i; m++) {
          var lmr = Lr[i * N + m], lmi = Li[i * N + m];
          fr -= lmr * yr[m] - lmi * yi[m];
          fi -= lmr * yi[m] + lmi * yr[m];
        }
        var fd = Lr[i * N + i];
        yr[i] = fr / fd; yi[i] = fi / fd;
      }
      // back solve L^H w = y (L^H[i,m] = conj(L[m,i]))
      for (i = N - 1; i >= 0; i--) {
        var br = yr[i], bi = yi[i];
        for (m = i + 1; m < N; m++) {
          var hmr = Lr[m * N + i], hmi = -Li[m * N + i];
          br -= hmr * wre[wb + m] - hmi * wim[wb + m];
          bi -= hmr * wim[wb + m] + hmi * wre[wb + m];
        }
        var bd = Lr[i * N + i];
        wre[wb + i] = br / bd; wim[wb + i] = bi / bd;
      }
    }
    for (k = HALF; k < NFFT; k++) { outRe[k] = outRe[NFFT - k]; outIm[k] = -outIm[NFFT - k]; }
    fft(outRe, outIm, true);
    for (i = 0; i < NFFT; i++) this.ola[i] += outRe[i] * SQRTHANN[i];
    var emit = new Float32Array(HOP_G);
    emit.set(this.ola.subarray(0, HOP_G));
    this.ola.copyWithin(0, HOP_G);
    this.ola.fill(0, NFFT - HOP_G);
    // store current spectrum for future frames
    for (k = 0; k < HALF; k++) { this.histRe[pos][k] = re[k]; this.histIm[pos][k] = im[k]; }
    this.histPos = (pos + 1) % HL;
    return emit;
  };

  // -------- full streaming chain --------
  // sessions: { dfn, gtcrn, dtln1, dtln2, dfnStates? }
  // opts.stages = { dfn, gtcrn, dtln, derev } booleans (dfn/gtcrn/dtln default on, derev opt-in). A disabled stage is
  // bypassed with rate-aware routing: DFN3 is 48k, GTCRN/DTLN/Derev are 16k, output is 48k.
  // Disabling GTCRN keeps the 16k hop (down -> [derev] -> [DTLN] -> up); disabling all 16k
  // stages passes 48k straight through (no resamplers run). Re-enabling a stage restarts it
  // from a clean state and the resamplers are reset because the rate path may have changed.
  function StreamChain(ort, sessions, opts) {
    this.ort = ort; this.sessions = sessions;
    this.stages = { dfn: true, gtcrn: true, dtln: true, derev: false };
    this.dfn = new DfnModel(ort, sessions.dfn, sessions.dfnStates || null);
    this.gtc = new GtcrnStream(ort, sessions.gtcrn);
    this.dtln = new DtlnStream(ort, sessions.dtln1, sessions.dtln2);
    this.derev = new DerevStream();
    if (opts && opts.stages) this.setStages(opts.stages);
    this.down = new Down3();
    this.up = new Up3();
    this.dfnBuf = new Float32Array(NFFT);
    this.dfnFill = 0;
    this.outq = new Float32Array(0);
    this.outHead = 0;
    this.stats = { underruns: 0, produced: 0, returned: 0 };
  }
  StreamChain.prototype.setStages = function (st) {
    if (!st) return;
    var s = this.sessions, cur = this.stages;
    var nd = st.dfn !== false, ng = st.gtcrn !== false, nt = st.dtln !== false, ne = st.derev === true;
    var changed = nd !== cur.dfn || ng !== cur.gtcrn || nt !== cur.dtln || ne !== cur.derev;
    if (nd && !cur.dfn) this.dfn = new DfnModel(this.ort, s.dfn, s.dfnStates || null);
    if (ng && !cur.gtcrn) this.gtc = new GtcrnStream(this.ort, s.gtcrn);
    if (nt && !cur.dtln) this.dtln = new DtlnStream(this.ort, s.dtln1, s.dtln2);
    if (ne && !cur.derev) this.derev = new DerevStream();
    cur.dfn = nd; cur.gtcrn = ng; cur.dtln = nt; cur.derev = ne;
    if (changed) { this.down = new Down3(); this.up = new Up3(); }
  };
  StreamChain.prototype._emit = function (a) {
    if (!a || !a.length) return;
    var tail = this.outq.length - this.outHead;
    var q = new Float32Array(tail + a.length);
    q.set(this.outq.subarray(this.outHead), 0);
    q.set(a, tail);
    this.outq = q; this.outHead = 0;
    this.stats.produced += a.length;
  };
  StreamChain.prototype._dfnFrame = async function () {
    var st = this.stages;
    var frame = st.dfn ? await this.dfn.process(this.dfnBuf) : Float32Array.from(this.dfnBuf);
    this.dfnFill = 0;
    if (!st.gtcrn && !st.dtln && !st.derev) { this._emit(frame); return; }  // 48k passthrough, no resamplers
    var d = this.down.push(frame);
    if (!d.length) return;
    var g = st.gtcrn ? await this.gtc.push(d) : d;
    if (!g || !g.length) return;
    var e = st.derev ? this.derev.push(g) : g;
    if (!e || !e.length) return;
    var t = st.dtln ? await this.dtln.push(e) : e;
    if (!t || !t.length) return;
    var u = this.up.push(t);
    this._emit(u);
  };
  // Feed 48 kHz samples; returns exactly block48.length output samples (zeros while warming up).
  StreamChain.prototype.push = async function (block48) {
    var n = block48.length;
    for (var i = 0; i < n; i++) {
      this.dfnBuf[this.dfnFill++] = block48[i];
      if (this.dfnFill === NFFT) await this._dfnFrame();
    }
    var avail = this.outq.length - this.outHead;
    var take = Math.min(n, avail);
    var out = new Float32Array(n);
    if (take > 0) {
      out.set(this.outq.subarray(this.outHead, this.outHead + take), 0);
      this.outHead += take;
    }
    if (take < n) this.stats.underruns++;   // pipeline still warming (expected only at start)
    if (this.outHead > 8192) { this.outq = this.outq.slice(this.outHead); this.outHead = 0; }
    this.stats.returned += n;
    return out;
  };
  StreamChain.prototype.backlog = function () { return this.outq.length - this.outHead; };

  globalThis.RxChainCore = {
    StreamChain: StreamChain,
    DerevStream: DerevStream,
    DEREV: { taps: DRV_N, delay: DRV_D, lambda: DRV_L },
    DFN_STATES: DFN_STATES,
    NFFT: NFFT, HOP_G: HOP_G, HOP_D: HOP_D, HALF: HALF,
    resampleDown: function (x) { return new Down3().push(x); },
    resampleUp: function (x) { return new Up3().push(x); }
  };
})();
