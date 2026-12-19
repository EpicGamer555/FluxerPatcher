# FluxerPatchBridge Release Comparison

## Version History

| Feature / Build | 0.1 | 0.2 | 0.2.1 | 0.3 | 0.3.1 FIX | 0.3.2 FIX |
|---|---|---|---|---|---|---|
| **Release date** | 2026-12-18 | 2026-12-18 | 2026-12-18 | 2026-12-18 | 2026-12-18 | 2026-12-19 |
| **Patches shipped** | 12 | 16 | 16 | 16 | 16 |
| **New in 0.2** | — | • 4 new receive-noise‑suppression patches<br>• Engine: chain‑aware check, per‑patch backups, no‑op re‑apply safe<br>• 25 tests including chain‑continuity audit<br>• Noise‑suppression UI toggle, settings persistence<br>• 12 → 16 patches in manifest | • Same 16 patches as 0.2<br>• **README.bat tutorial added** (click‑through walkthrough) | • Same 16 patches as 0.2/0.2.1<br>• **README.bat tutorial added** (identical to 0.2.1)<br>• Share README.md / SHARE-INFO.txt now point to tutorial<br>• **GPU selection flags** (`--igpu`, `--hardware-gpu`) added for iGPU/hardware GPU choice<br>• **Encoding/decoding support** (`--encode`, `--decode`) enabled in patch workflows<br>• **Garbage collection** (`--gc`) prunes old backup directories older than 30 days | • Same 16 patches<br>• Menu option 3 fixed (was `goto :apply_gpu` with no label → window closed)<br>• GPU/iGPU toggle restored as menu option 9 and wired to launcher switches<br>• `--igpu/--hardware-gpu/--encode/--decode` flags now reach the launchers |
| **README.bat** | No tutorial | No tutorial | **Added** — end‑to‑end tutorial: setup, safe order (check → dry run → apply), why `apply` refuses on build mismatch, slim build options (menus 5–7), troubleshooting | **Added** — identical to 0.2.1; Share docs updated to reference it<br>• **0.3 adds GPU selection toggle** (menus 8-9) and encoding/decoding support info | • Same 16 patches<br>• Menu option 3 fixed (was `goto :apply_gpu` with no label → window closed)<br>• GPU/iGPU toggle restored as menu option 9 and wired to launcher switches<br>• `--igpu/--hardware-gpu/--encode/--decode` flags now reach the launchers |
| **Engine / manifest** | 12 patches, basic check/apply/rollback | 16 patches, chain‑aware check, per‑patch backups, no‑op re‑apply safe | Identical to 0.2 | Identical to 0.2 | • Same 16 patches<br>• Menu option 3 fixed (was `goto :apply_gpu` with no label → window closed)<br>• GPU/iGPU toggle restored as menu option 9 and wired to launcher switches<br>• `--igpu/--hardware-gpu/--encode/--decode` flags now reach the launchers |
| **Slim build (openasar)** | Logic present, no source lock pin | Logic present, source lock pin added | Identical to 0.2 | Identical to 0.2 | • Same 16 patches<br>• Menu option 3 fixed (was `goto :apply_gpu` with no label → window closed)<br>• GPU/iGPU toggle restored as menu option 9 and wired to launcher switches<br>• `--igpu/--hardware-gpu/--encode/--decode` flags now reach the launchers |
| **Install** | Download zip, run .bat, point at Fluxer folder | Same; 25 tests validated end‑to‑end | Same; README.bat tutorial guides first run | Same; Share docs link to tutorial | • Same 16 patches<br>• Menu option 3 fixed (was `goto :apply_gpu` with no label → window closed)<br>• GPU/iGPU toggle restored as menu option 9 and wired to launcher switches<br>• `--igpu/--hardware-gpu/--encode/--decode` flags now reach the launchers |
| **Rollback** | Restores last apply transaction | Timestamped backups, restores true original files | Identical to 0.2 | Identical to 0.2 | • Same 16 patches<br>• Menu option 3 fixed (was `goto :apply_gpu` with no label → window closed)<br>• GPU/iGPU toggle restored as menu option 9 and wired to launcher switches<br>• `--igpu/--hardware-gpu/--encode/--decode` flags now reach the launchers |
| **Known caveats** | check exits 0 even on FAIL; “Done.” bug | ERRORLEVEL bug: `set RESULT=%errorlevel%` resets ERRORLEVEL to 0 | Same as 0.2 | Same as 0.2 | • Same 16 patches<br>• Menu option 3 fixed (was `goto :apply_gpu` with no label → window closed)<br>• GPU/iGPU toggle restored as menu option 9 and wired to launcher switches<br>• `--igpu/--hardware-gpu/--encode/--decode` flags now reach the launchers |
| **Node requirement** | Not documented | Not documented | Not documented | Not documented | • Same 16 patches<br>• Menu option 3 fixed (was `goto :apply_gpu` with no label → window closed)<br>• GPU/iGPU toggle restored as menu option 9 and wired to launcher switches<br>• `--igpu/--hardware-gpu/--encode/--decode` flags now reach the launchers |

## What's in Each Distribution

All releases share the same folder layout (top‑level `FluxerPatchBridge-Share/` prefix):

- `Run-Fluxer-Bridge.bat` — Windows launcher/menu
- `fluxer_patch_bridge/` — Pure‑stdlib Python engine (manifest loading, hash checks, text/asar patching, backups, rollback, module‑metadata resync)
- `patches/manifest.json` — Patches with target, source, SHA‑256, compatibility range, and exact replacements
- `README.bat` — **Tutorial added in 0.2.1 and 0.3** (walkthrough of every menu, safe order, build‑mismatch refusal, slim options, troubleshooting)
- `SHARE-INFO.txt` — Package info file (830 chars)
- `README.md` — Full user documentation (comparative build notes now included)
- `START-HERE.txt` — Plain‑text quick start

## Download

- **0.2**: `FluxerPatchBridge-0.2.zip` — 12‑patch baseline
- **0.2.1**: `FluxerPatchBridge-0.2.1.zip` — 16‑patch + **README.bat tutorial**
- **0.3**: `FluxerPatchBridge-0.3.zip` — 16‑patch + **README.bat tutorial**, Share docs updated
- **0.3.2 FIX**: `FluxerPatchBridge-0.3.2-FIX.zip` — **menu fix + GPU/iGPU toggle restored**: `Run-Fluxer-Bridge.bat` option 3 no longer crashes (`goto :apply`), option 9 toggles GPU (hardware / iGPU) and saves it to `%LOCALAPPDATA%\FluxerPatchBridge\gpu.txt`; apply writes `--force_high_performance_gpu` (hardware, default) or `--force_low_power_gpu` (iGPU) into both generated launchers, and `--encode`/`--decode` add `--enable-features=AcceleratedVideoEncoder` / `--enable-accelerated-video-decode`
- **0.3.1 FIX**: `FluxerPatchBridge-0.3.1-FIX.zip` — **signature‑based target resolution**: renderer updates rename content‑hashed chunks; every module patch now carries a content signature so check/dry‑run/apply re‑resolve the new file names instead of failing with `hash mismatch`/`target does not exist`. Hash pins refreshed for renderer module `4cd37d95…` (2026.1213.22759); menu Q‑to‑quit and garbage‑collection path bugs fixed in `Run-Fluxer-Bridge.bat`

> **Note**: 0.2.1 and 0.3 are functionally identical in patches and engine; the only difference is the addition of the `README.bat` tutorial and, in 0.3, the Share‑package docs pointing to it.


## 0.4 — neural receive-side noise suppression chain

| Item | 0.4 |
|---|---|
| **Release date** | 2026-12-19 |
| **Patches shipped** | 28 (17 file edits/launcher/asar patches + 11 `kind: "asset"` payload installs) |
| **New in 0.4** | • Receive-side noise suppression now runs a 3-model chain on every incoming voice stream: **DeepFilterNet3 (48 kHz) → GTCRN (16 kHz) → DTLN (16 kHz, 2 stages)** on onnxruntime-web (wasm) in a Web Worker, fed by an AudioWorklet ring buffer (12-quanta look-ahead, dry path delayed 4,752 + 1,536 samples to stay aligned)<br>• New patch `receive-noise-suppression-overlay-rx-chain` rewrites the `index.html` overlay script (v4 → v5; `window.__fluxerRxNS.version === 5`, adds `engine()` and `chainStats()`)<br>• 11 new asset patches add `/assets/rx-*` to the `fluxer_renderer` module (about 17 MB, models + wasm zlib-compressed)<br>• RNNoise stays as automatic fallback if the chain cannot start (old Chromium, init timeout, load error)<br>• Engine: new declarative patch kind `asset` (`file`, `sha256`, `bytes`, `upsert: true` appends the file to `module.json`; rollback removes it and restores `module.json` / `.installed-files.json` byte-for-byte) |
| **Engine / manifest** | `fluxer_patch_bridge/models.py` + `engine.py` gain `kind: "asset"`; 36 unit tests (5 new asset tests); apply/check/rollback exercised end-to-end on a copy of a live 0.3.2 install |
| **Known caveats** | Chain adds about 130 ms of one-way delay on incoming voice; it is processed per-participant stream at 48 kHz only; needs a Chromium with `DecompressionStream` and AudioWorklet in the renderer (falls back to RNNoise otherwise). Node is still required on the machine that runs the bridge (module metadata sync) |
| **Download** | `FluxerPatchBridge-0.4.zip` |
