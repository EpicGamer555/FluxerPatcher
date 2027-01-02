# Fluxer Patch Bridge

`fluxer-patch-bridge` is a small, safety-first patch runner for integrating
Fluxer optimizations with patch sets inspired by OpenAsar and Vencord.

Fluxer and Discord do not share a stable runtime ABI, so Vencord/OpenAsar
patches must not be applied blindly. The bridge requires every patch to declare
its target, compatibility range, source hash, and a reversible unified diff.

## Easiest way on Windows

1. Double-click [Run-Fluxer-Bridge.bat](Run-Fluxer-Bridge.bat). If Python is
   missing, it offers to install Python 3.13 through Windows `winget` and add
   it to your user PATH.
2. Paste your Fluxer installation folder, or paste the full path to
   `Fluxer.exe` and the script will find its folder.
3. Choose `1` to check, `2` to preview, or `3` to apply.
4. Choose `4` to undo the last apply.

The launcher remembers the validated location per Windows user in
`%LOCALAPPDATA%\FluxerPatchBridge\config.txt` and lets you replace it later.

See [START-HERE.txt](START-HERE.txt) for plain-text instructions.

A full clickable tutorial is included: [README.bat](README.bat) — it walks through every menu, the safe order (check → dry run → apply), how check/apply validate patches against your build's content, slim build options (menus 5-7), backup cleanup (menu 8), the GPU/iGPU toggle (menu 9), and developer flags.

### Screen share looks too bright? (0.5.38, optional)

1. Fully quit Fluxer, including the tray icon. Run `Run-Fluxer-Bridge.bat`, check with **1**, then apply with **3** if the check passes. Do not install the slim ASAR (option 6) for this fix.
2. Create an empty file named `hdr-stream-fix.enabled` beside `Fluxer.exe` (no `.txt` extension). An existing marker from 0.5.35 also enables the new controls. Start Fluxer again.
3. Start sharing. In **HDR → SDR tone map**, lower **Exposure** if the viewer still sees a washed-out picture. **Gamma** adjusts midtones; **Highlight knee** controls when bright areas start to compress.

This processes video, not the share audio. It adds GPU work and cannot recover detail already clipped by capture. It does not change Windows HDR or monitor settings. Delete the marker and fully restart Fluxer to disable it.

### GPU selection and developer flags

Menu option `9` toggles between **Hardware GPU (discrete)** and **iGPU
(integrated)**. The choice is stored in `%LOCALAPPDATA%\FluxerPatchBridge\gpu.txt`
and written into the startup profile the next time you apply:

| Choice | Chromium switch added to normal startup |
|---|---|
| Hardware GPU (default) | `--force_high_performance_gpu` |
| iGPU (integrated) | `--force_low_power_gpu` |

The same flags work on the command line, before the action:

```text
Run-Fluxer-Bridge.bat --igpu apply "C:\Path\To\Fluxer"
Run-Fluxer-Bridge.bat --hardware-gpu apply "C:\Path\To\Fluxer"
```

`--encode` adds `--enable-features=AcceleratedVideoEncoder` and `--decode` adds
`--enable-accelerated-video-decode` to normal startup. Windows Chromium
already enables hardware video encode/decode by default, so these switches are
only needed on builds that gate them. On the CLI the same flags exist on
`check` and `apply` (`--igpu`, `--hardware-gpu`, `--encode`, `--decode`).

The manifest contains Fluxer-specific, hash-pinned optimizations. Vencord and
OpenAsar patch Discord, while Fluxer has a different runtime, so their patches
cannot be copied directly.

### Receive-side noise suppression (0.4: neural chain)

With the manifest applied, incoming voice (the participants you hear, not your
microphone) is cleaned inside the renderer by a chain of up to three neural
models that process every stream in sequence:

| Stage | Model | Rate | Frame |
|---|---|---|---|
| 1 | DeepFilterNet3 | 48 kHz | 512 samples, 512 hop |
| 2 | GTCRN | 16 kHz (resampled) | STFT 512 / hop 256 |
| 3 | DTLN stages 1 + 2 | 16 kHz (resampled) | 512 samples, hop 128, overlap-add |

- An AudioWorklet feeds 128-sample quanta over a `MessageChannel` to a Web
  Worker, which runs onnxruntime-web (wasm) so the main thread stays free.
  The worklet holds a look-ahead ring (48 quanta = 128 ms) so a late worker
  reply does not glitch the stream.
- The chain's algorithmic delay is 4,752 samples; the patch delays the dry
  signal by `4,752 + 48 * 128` samples at 48 kHz (about 227 ms total) so the
  processed and dry paths stay time-aligned when the node is switched off or
  bypassed.
- By default **DFN3** runs (about 5 ms of wasm work per 8 ms audio block);
  GTCRN (16 kHz) and DTLN stages 1+2 (16 kHz) stay available as gear-panel
  toggles. The Echo cancel (AEC) WPE stage added in 0.5.14 was removed again in
  0.5.15: on real streams its recursive covariance could turn unstable and
  amplify / comb-filter the incoming audio (heard as added echo) and produce
  non-finite samples that silenced a track, so the stage is gone.
- **Suppression strength is 0-200 %.** 0-100 % is the wet/dry mix as before
  (100 % = full clean output). Above 100 % the wet path stays fully engaged and
  the worklet applies an extra downward expander (up to -24 dB of additional
  attenuation when the signal falls below the tracked noise floor + 12 dB).
  The noise floor is seeded on the first boosted sample and rises with a ~2 s
  time constant (instant min-statistics drop, so speech onsets pass untouched);
  the previous ~14 s rise kept the threshold below the envelope for the whole
  session, so >100 % never audibly attenuated. The worklet also
  zeroes any non-finite sample from a bad block so a track can never be muted by
  one bad frame. Settings rev 4 resets saved stage selections to DFN3 (no AEC).
- Inference runs in a shared pool of up to 6 wasm workers (8 when DTLN is
  selected). Each track keeps its own stream state inside its assigned worker
  and only attaches after the worker has acknowledged that the selected stage
  models are loaded, so re-selecting stages (which re-arms every track at once)
  never queues audio blocks behind a model load. Demoting one track does not
  terminate its worker; only a stalled worker is retired.
- If the chain cannot start (old Chromium without `DecompressionStream`, load
  failure, init timeout) the overlay falls back to the RNNoise engine from 0.2
  for the whole chain. If a track cannot keep realtime only that track is
  demoted to RNNoise; other tracks keep their neural chain. The watchdog waits
  6 s after attach, needs 3 consecutive stats windows with more than 20 %
  missing quanta, and separates causes: a slow track is first trimmed to its
  cheapest enabled neural stage (DFN3 when enabled) and re-armed on the neural
  chain; only a single-stage track that is still slow uses RNNoise, with a 20 s
  retry back to the neural chain; results that are merely late while inference
  is fast are logged once and never demote. Quanta that were never sent because
  admission was closed are not underruns. A chain that stops reporting stats
  for 2.5 s is re-armed automatically.
- The same controls apply: Settings -> Voice and Video -> Voice channels ->
  Noise suppression, the in-call pill, and `Alt+Shift+N`. For checks,
  `window.__fluxerRxNS.version` is `16`, `window.__fluxerRxNS.engine()` reports
  `{name, chainBroken, chainSlow}`, `chainStats()` returns the last worklet
  statistics (`q, underruns, late, lateStale, received, accepted, lagAvg,
  lagMax, msAvg, msMax, errors, ...`) and `diagnostics()` /
  `diagnosticsText()` return the engine, per-track state, worker pool and recent
  `[ReceiveNS]` log lines. The panel's **Copy log** button copies that report to
  the clipboard; the lines are also kept in a 300-entry ring. Fluxer deletes
  `window.localStorage` during boot, so the overlay captures the Storage handle
  once at startup and falls back to an in-memory store when the page has none.
- Files: the `receive-noise-suppression-overlay-rx-chain*` patches rewrite the
  overlay script in `index.html`, and eleven `kind: "asset"` patches install
  `assets/rx-*.js|mjs|z` into the `fluxer_renderer` module (about 17 MB;
  the three models and the wasm runtime are zlib-compressed). The engine
  appends those files to the module's `module.json` (asset patches carry
  `"upsert": true` for that) and they are removed again on rollback.

### Periodic memory GC (0.5.18)

- `index-gc-memory-20min` adds a small script to `index.html` that runs a
  full V8 major GC every 20 minutes (`window.gc({type:'major'})`), clears the
  resource timing buffer and logs `[FluxerGC]` heap before/after to the
  console. `window.__fluxerGC` exposes `state`, `collect()`, `setIntervalMin()`
  (1-180 minutes, saved in `localStorage` when available) and `mem()`.
- `main-gc-expose-gc` (asar patch) appends `--js-flags=--expose-gc` at
  startup so `window.gc` exists in the renderer. Both patches are applied
  and rolled back with the rest of the manifest.
- Launcher menu 8 only prunes old patch backups (30+ days); it is labelled
  "backup cleanup" so it is not confused with the in-app GC.

### Busy calls and 30-player rooms (0.5.27)

- 0.5.38 adds adjustable tone mapping for outgoing screen shares. It uses the existing `hdr-stream-fix.enabled` opt-in.
- 0.5.37 developer tooling: `python -m fluxer_patch_bridge.dev` (inspect / anchors / repin / test / build / verify-zip / roundtrip), AGENTS.md + docs/ENGINE.md + docs/PATCHES.md, pyproject version synced with README.bat, stale node harnesses fixed. No manifest or runtime engine change.
- 0.5.36 fixes the neural voice chain ("chain unavailable" -> RNNoise fallback) on Fluxer 2026.1230.214704: when Fluxer serves the bundled renderer the engine skipped the plain `.onnx`/`.wasm` files the worker fetches after stripping `.z` (so `/assets/rx-ort-wasm.wasm` 404'd); apply now writes them, repairs an already-patched 0.5.35 install (6 files) and check names a missing companion.
- 0.5.35 compatibility for Fluxer build 2026.1230.214704: re-pins all 62 patches (bundled renderer + main app.asar chain, now on chunk-CUWPZS3Y.js), adds the HDR screen-share colour fix as an opt-in switch (create `hdr-stream-fix.enabled` next to Fluxer.exe to start Fluxer with its own `--force-color-profile=srgb`; nothing changes by default, delete the file to turn it off), and lets the manifest validator accept regex replacements.
- 0.5.34 fixes the 0.5.33 unclickable UI: the hide rule added by `quiet-ui-oled-notifications` used substring selectors (`[class*=modal]`, `[class*=popup]`, `[role=alert]`) that also matched the full-screen modal layer and every dropdown, so a click opened an invisible window, settings pane or error message and the app looked dead. `quiet-ui-oled-clickable-fix` narrows the rule to toasts and `[data-notification]` only; the pure-black OLED backgrounds and toast hiding stay, and settings, quick-switcher, menus and form errors are visible again.
- 0.5.33 OLED pure-black UI (`quiet-ui-oled-notifications`): pure black backgrounds on the shell, sidebar, channel list, messages and chat, no box shadows, hides toasts/notifications. Shipped broken (unclickable UI) — use 0.5.34.
- 0.5.32 fixes the receive-filter error and the memory growth after voice calls: the chain's circular jitter buffer no longer overruns when it wraps near the end of its array (that RangeError was the worklet error behind the red "filter error" status), audio contexts that are not 48 kHz (44.1 kHz hardware rate) are resampled around the 48 kHz chain instead of reporting "unsupported audio format", the dry-path delay is converted from 48 kHz samples correctly, a worker error no longer wedges a track's admission window, and inference workers retire after 20 s without a track so their wasm heaps and models are released when a call ends.
- 0.5.31 compatibility for Fluxer build 2026.1222.212035: re-pins the typing, history/cache and session chunks, refreshes the bundled rx-chain assets, no behaviour change.
- 0.5.30 Quiet UI: choose a chat or press Load current chat after startup. Disables typing, CSS motion and speculative history preloads. Filters foreground message events to the open chat/thread and joined VC. Inactive counters may go stale. Gateway, account sync, media, voice and server push still run. Roll back the entire update to restore defaults.
- 0.5.29 pauses hidden receive meters, keeps audio maintenance active and requests a 30 fps ceiling for high-rate display captures after two seconds hidden. Restores prior constraints when visible unless the app changed them. Session opt-out: `window.__fluxerDisplayBudget.setEnabled(false)`.
- 0.5.28 refines the stage cost model with the benchmark numbers (3.12 / 2.86 / 3.62 ms) and keeps DFN3 as the trim target whenever DFN3 is enabled; if DFN3 is off, the cheapest enabled stage (GTCRN) is kept.

- A 30-person call no longer walks every track back to RNNoise. Each worker gets an admission budget (`CHAIN_ADMIT_MS`, half of the 8 ms block): only tracks that are speaking right now and whose combined cost fits that budget send audio to the worker, loudest first, and a lone speaker is always admitted even when slow. Tracks that are not admitted keep their time-aligned dry signal through a soft idle gate (about -16.5 dB on anything below 2.5x the tracked noise floor, unity on speech), so speech onset is never delayed and quiet tracks cost no CPU.
- A track whose neural chain is still too slow (3 bad stats windows after the 6 s warm-up) is first trimmed to its cheapest enabled neural stage (DFN3 when enabled, otherwise the cheapest enabled stage - GTCRN before DTLN) and re-armed on the neural chain. Only a single-stage track that is still slow parks on RNNoise, and that is temporary: after 20 s the guard re-arms it on the neural chain. The pool is sized for 30 tracks (six workers, eight with DTLN) and tracks share workers; the scheduler opens at most one speaking track per worker on the default DFN3 setting.
- For Intel CPUs while gaming keep DFN3 alone (the default): benchmarked with onnxruntime-node on an i5-13500 (single wasm thread), DFN3 is 3.1 ms per 8 ms block, GTCRN 2.9 ms, DTLN 3.6 ms; any pair is 4.8-6.4 ms and DFN3 + GTCRN + DTLN together is 8.5 ms (earlier in-app runs put DFN3 at 2.2-2.8 ms on a quieter machine), so a full stack leaves no headroom. When all stages are selected, a busy worker trims a slow track back to DFN3 instead of falling to RNNoise. A track that is not admitted simply plays the gated dry path; it is not demoted.
- `diagnostics()` now reports `sched: {neural, admitted}` and per-track `trim`, `sending`, `active`, `cost`, `retryInMs`; `window.__fluxerRxNS.sched()` returns the summary. `window.__fluxerRxNS.version` is `16`.

### Startup repair (0.5.26)

Install Node.js 22 or newer (on PATH). Quit Fluxer completely and run [3] Apply again, even if the patches already show as applied. The final transaction checks packed main-process ES modules without executing them and repairs an exact legacy startup payload followed by a dangling comma. If validation fails, changes from this run are rolled back; an already broken installation may still need a clean reinstall. Check and dry-run alone do not perform this validation.

### Group call audio (0.5.25)

- A single slow block no longer forces RNNoise. After six seconds of warm-up, three consecutive high-miss windows trigger per-track fallback. A missed block plays time-aligned unfiltered audio instead of a gap.
- Replaces the single worker with a shared pool (up to six workers, eight with DTLN), trading additional memory for parallel processing. Each track keeps its own model state. Sustained digital silence skips inference.
- For busy rooms try GTCRN alone first. Combining models takes more CPU. Re-select your model after updating.

### Shared voice processing and memory cleanup (0.5.24)

- Incoming neural voice tracks share one ONNX worker with separate stream state. A block over 6 ms switches that track to RNNoise. A single timing spike can trigger fallback.
- Sets V8 old space to 512 MiB (not a total RAM limit). Clears the session HTTP cache after five continuous minutes minimized. Cached content may need to download again.
- Hidden-window garbage collection unloads eligible off-screen media and restores sources on return. Playing video is excluded.
- Message commits now enforce the existing 50-channel eviction policy. Retained channels are exempt.

Close Fluxer, extract the ZIP into a new folder, run `Run-Fluxer-Bridge.bat`, choose **[3] Apply patches**, then start Fluxer normally.

### Normal startup and per-person RNNoise (0.5.23)

Fully quit Fluxer including the tray. Extract the ZIP, open `Run-Fluxer-Bridge.bat`, check and select **[3] Apply patches**. Launch normally from your existing shortcut. No shortcut editing, extra launcher or background patcher. Reapply after a Fluxer update if it replaces patched files. Older BATs are not deleted; stop using them. Roll back the last apply with [4].

Open the gear by **Noise cancel (others)** and enable suppression. Under **People in call**, choose **RNNoise** (instead of the neural chain), **Off** (unfiltered, not muted), or **Default** (global settings). Only incoming Web Audio microphones are listed, by participant name or identity. Choices follow the participant object, not display names; rejoining can reset them. Master Off bypasses all. Strength still applies. No microphone uplink changes.

`Fluxer-Startup.json` replaces the three generated BATs. Bootstrap requests low-end mode, renderer limit 2, shader disk cache off, 1024 KB program cache instead of disabling it, back-forward cache off, HTTP cache off and minimal media/disk caches. Windows main process requests Below Normal priority and streaming GPU priority override off. No fixed CPU affinity: the old mask is hardware-specific. Caching and scrolling can suffer; no guaranteed memory savings. [9] then [3] updates GPU selection. `--igpu` requests `--force_low_power_gpu`, hardware default `--force_high_performance_gpu`; `--encode` adds AcceleratedVideoEncoder and `--decode` requests accelerated video decode. Windows graphics preferences can override GPU choice; Chromium can ignore codec switches on Windows.


### Idle-time garbage collection (0.5.21)

`index-gc-idle-budget` upgrades the 0.5.20 renderer timer. Visible windows request idle time for routine GC (5 second timeout); hidden windows and older runtimes collect directly. A collection within the last minute skips that interval tick. Manual and high-water GC stay immediate and cancel queued work. Startup no longer counts DOM nodes; use `__fluxerGC.report()` on demand.

Look for `[FluxerGC]` in `%APPDATA%\fluxer\logs\main.log`. `schedule` is idle, timeout or direct; `gcMs` times the GC call, not total UI pause. `before`/`after` are JS heap estimates, not Windows RAM. `measures` counts User Timing measures; above 1,000 the full measure history is cleared (`trimmed:true`), so export profiling data first. Marks, media, HTTP cache and voice workers are untouched. Settings and log writes retain access to storage when available at boot. No hard heap limit or guaranteed RAM savings.

Quit Fluxer fully, extract the ZIP, run Run-Fluxer-Bridge.bat, check then apply and restart. Roll back the last apply to revert.

### More frequent memory GC, high-water GC and logging (0.5.20)

- `index-gc-memory-5min-log` chains on `index-gc-memory-20min` and replaces
  the injected script with v2: the default interval drops from 20 to 5
  minutes, and a 30-second watchdog runs a major GC whenever
  `performance.memory.usedJSHeapSize` reaches 150% of the last post-GC
  baseline (60 s cooldown; override with
  `window.__fluxerGC.setHighPct(110..400)`). Every GC appends a JSON line
  (`t`, `reason`, `ok`, `before`, `after`, `count`) to the ring log in
  `localStorage['fluxer:gc-log']`, readable with `__fluxerGC.log()`; also
  `__fluxerGC.status()`, `report()` (heap, DOM node count, resource entries,
  uptime) and `setIntervalMin(1..180)` (saved as `fluxer:gc-interval-min`).
  If `window.gc({type:'major'})` throws it falls back to plain `gc()`.
- `main-gc-log-forward` (asar patch on `dist/main/Bootstrap.js`) registers
  an `app.on('web-contents-created')` hook that attaches a `console-message`
  listener to each webContents and writes every renderer console line that
  starts with `[FluxerGC]` to electron-log, i.e.
  `%APPDATA%/fluxer/logs/main.log`. The renderer console is otherwise not
  captured, so this is what makes the before/after heap numbers observable.
- Reading the log: `Select-String -Path
  "$env:APPDATA\fluxer\logs\main.log" -Pattern '\[FluxerGC\]'` (or grep).
  An immediate GC from DevTools: `__fluxerGC.collect('manual')`.

### Lighter screen sharing (0.5.19)

Three patches cut the CPU cost of screen sharing without touching audio or
user-selectable quality settings:

- `main-webrtc-zero-copy-capture` (asar patch) adds `ZeroCopyDesktopCapture`
  and `WebRtcAllowWgcUsingTexture` to the main process `enable-features` set
  on Windows, so a captured frame is not copied an extra time before the
  encoder sees it. `WebRtcAV1HWEncode` and the win32 guard are kept as-is.
- `renderer-screenshare-encode-budget` changes the built-in `screenshare`
  preset from `high` (1920x1080) to `medium` (1280x720) at the same 30 fps.
  One preset object feeds both the capture constraints and the published
  `screenShareEncoding`, so capture and publish stay at 30/30; Custom mode
  still uses the resolution and frame rate you pick.
- `renderer-screenshare-degrade-by-resolution` makes the built-in
  `screenshare` target use WebRTC's `maintain-framerate` degradation
  preference, so the quality scaler may drop resolution when the encoder is
  CPU-constrained instead of holding 1080p and stalling. The track
  `contentHint`, bitrate and any explicit `degradationPreference` override
  are untouched; a custom choice can still restore `maintain-resolution`.

Not measured in-app: verify with Task Manager (Fluxer renderer + GPU process)
or `chrome://webrtc-internals` (`outbound-rtp` `totalEncodeTime`/`framesEncoded`,
`qualityLimitationReason`) during a 1080p30 share before/after enabling the
patches.

## Command-line usage

```text
python -m fluxer_patch_bridge.cli check --root ./path/to/fluxer --manifest patches/manifest.json
python -m fluxer_patch_bridge.cli apply --root ./path/to/fluxer --manifest patches/manifest.json --dry-run
python -m fluxer_patch_bridge.cli apply --root ./path/to/fluxer --manifest patches/manifest.json
python -m fluxer_patch_bridge.cli rollback --root ./path/to/fluxer
python -m fluxer_patch_bridge.cli openasar --root ./path/to/fluxer --dry-run
python -m fluxer_patch_bridge.cli openasar --root ./path/to/fluxer
python -m fluxer_patch_bridge.cli openasar --root ./path/to/fluxer --restore
```

`check` reports compatibility without changing files. Patches are validated
against the content they edit: hash pins are advisory, so a new Fluxer build
still validates and only genuinely changed code is reported. `apply` refuses
the whole manifest if any patch fails the check, writes a timestamped backup,
and records the transaction in `.fluxer-patch-bridge/state.json`. `rollback`
restores the most recent transaction.

The included manifest contains Fluxer specific optimizations:
it lowers the priority of five font preload hints in the unpacked renderer so
the initial JavaScript boot can start first, and installs the startup profile described above. These switches limit Chromium caches;
they do not disable Windows pagefile swapping or Fluxer's account and update
storage. The changes are reversible and are validated by their replacement text, so
they keep working across Fluxer builds while the edited code is unchanged.

## OpenAsar-style slim build (`openasar`)

OpenAsar's idea applied to Fluxer's own `resources/app.asar` without any npm
tooling: a pure-Python asar reader/writer (`fluxer_patch_bridge/asar.py`) rebuilds
the archive from scratch and re-hashes every packed file.

What `openasar` does to a Fluxer `resources/app.asar`
(`openasar/source-lock.json` records the last reviewed build's archive SHA-256
and version; a newer archive is planned from its own content and the stale
lock is printed as a `note:`):

- **Stripped NPM dependencies.** Only packages that Fluxer's shipped
  `dist/main`, `dist/preload` and `dist/engine` code actually loads are kept
  (static imports, `require`, and the `createRequire(import.meta.url)` native
  loaders, including indirect `const name = "@fluxer/x"; load(name)` calls).
  Everything else the bundler left behind is deleted: `zod` (5.8 MB),
  `undici` (2.1 MB), `@bufbuild/protobuf` (1.1 MB), `validator`, franc-min,
  `@simplewebauthn/server`, `nanoid`, `tslib`, `emscripten-wasm-loader`,
  unused `@fluxer/*` type packages and `@fluxer/voice_engine_v2` fixtures.
- **Hand-written vanilla replacements** live in `openasar/shims/` and are
  packed in place of the npm originals:
  - `electron-log` (72 KB, imported 24 times) -> ~4.6 KB logger keeping the
    same API fluxer uses (`debug/info/warn/error`, `transports.file.level`,
    `.sync`, `.resolvePathFn`, `.getFile()`, `transports.console.level`).
    The remote/IPC transports are inert (they always were unused).
  - `hunspell-asm` (790 KB asm.js) -> ~1 KB stub. Fluxer only reaches for it
    when spellcheck is forced away from Electron's native engine (Linux
    fallback path); the stub rejects cleanly into Fluxer's existing catch.
- **Tracking / crash reporting audit.** Before installing, the build scans
  every main/preload/renderer text asset for Sentry (`@sentry`, `Sentry.init`,
  `sentry.io`, `__SENTRY__`), `crashReporter`/`submitURL`/`uploadToServer`,
  PostHog, Bugsnag, Mixpanel, Segment, GA and Datadog RUM. If any signature is
  found, installation is refused. For this Fluxer build the audit finds none:
  the wrapper ships no Sentry/Electron crash reporter (only its own
  `account-store-telemetry-v1.json` local counters, which are not third-party
  telemetry), so there is nothing to delete inside the asar for that bullet.

Result for `2026.1213.22759`: `app.asar` shrinks from 15,159,590 bytes to
3,340,489 bytes (22.04%; packed `node_modules` 10.8 MB -> 0.25 MB, 2.3% of
original). The remaining size is Fluxer's own bundled `dist` JavaScript and
splash fonts, which cannot be replaced by 36-50 KB vanilla code without
rewriting Fluxer itself.

Install replaces `app.asar` atomically after copying the original to
`.fluxer-patch-bridge/backups/openasar-<timestamp>/app.asar`; `--restore`
puts the original back (it refuses if the archive changed since). If the slim
archive is already installed, menu `[6]` / `openasar` reports `slim app.asar
is ALREADY installed ... nothing to do` and changes nothing, and `[5]` preview
compares the backed-up original with a fresh rebuild. Close
Fluxer before installing, and run `_verify/slim_verify.py <current_dir>` to
check integrity, reachability of every runtime specifier, and orphaned
unpacked native addons.

## Patch manifest

```json
{
  "schema": 1,
  "target": { "name": "fluxer", "version": "2026.1217" },
  "patches": [
    {
      "id": "runtime-cache",
      "source": "openasar-adapter",
      "description": "Example Fluxer-specific adaptation",
      "enabled": true,
      "kind": "replace",
      "target": "src/runtime.js",
      "sha256": "...",
      "old": "old text",
      "new": "optimized text",
      "compatible": { "min": "2026.1201", "max": "2027.0" }
    }
  ]
}
```

The `source` field is provenance only; it does not imply that a Discord patch
is compatible with Fluxer. Keep third-party patch files reviewed. Use
`kind: "diff"` with a `diff` file for unified diffs, or `kind: "replace"` with
`replacements` entries for small changes in unpacked assets.
`kind: "asset"` installs a payload file instead: `file` names the payload
inside the manifest folder (`patches/rx/...`), `sha256` and `bytes` pin it, and
`upsert: true` lets the engine append a file the module's `module.json` does
not declare yet (removed again on rollback).

### Any Fluxer build

Hash pins (`sha256`, `sha256_alt`, `post_sha256`, `post_sha256_alt`) and the
`compatible` version range are advisory. A new Fluxer build re-hashes every
file, renames content-hashed chunks and renames minified identifiers, so the
engine validates each patch against the target's *content* instead:

| situation | `check` verdict |
|-----------|-----------------|
| replacement text matches this build | `OK ... replacement text matches this build (hash pins are advisory)` |
| patch already present | `OK ... already applied (content match)` |
| some replacements applied, some not | `FAIL ... only part of this patch is present in <file>; restore the original file and re-apply` |
| the edited code changed | `FAIL ... this Fluxer build changed the code the patch edits (<file>); update the patch pattern or wait for a bridge update` |

Each entry in `replacements` is one of:

| form | fields | meaning |
|------|--------|---------|
| literal | `old`, `new`, `old_count` (optional) | exact text swap; empty `new` deletes `old` |
| regex | `old_regex`, `new`, `old_count` | `old_regex` is a Python regex; `{{N}}` in `new` expands to capture group `N`, so a renamed minified identifier (one build's `te.IS`, the next build's `tt.IS`) is carried through |

Patches that edit a bundled `app.asar` chunk (`kind: "asar-replace"`) keep
their last known `inner` path, but when that path is gone the engine finds the
one packed JS file whose content matches the replacements.

## Development

Developer tooling lives in `python -m fluxer_patch_bridge.dev` (works in the repo checkout
and in an extracted share folder):

```text
python -m fluxer_patch_bridge.dev inspect           # manifest summary + structural checks
python -m fluxer_patch_bridge.dev anchors           # per-patch health vs renderer tree + app.asar
python -m fluxer_patch_bridge.dev repin [--write]   # re-pin replace chains after a Fluxer update
python -m fluxer_patch_bridge.dev test              # pytest + every tests/*.cjs harness
python -m fluxer_patch_bridge.dev roundtrip         # check/apply/check/rollback on a COPY of an install
python -m fluxer_patch_bridge.dev sync-share [--write]
python -m fluxer_patch_bridge.dev build --version <ver>
python -m fluxer_patch_bridge.dev verify-zip FluxerPatchBridge-<ver>.zip
```

Contributor and AI-agent guide: `AGENTS.md` (workflows, golden rules, code map),
`docs/ENGINE.md` (how apply/rollback works) and `docs/PATCHES.md` (manifest schema and chains).
