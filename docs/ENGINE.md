# Engine notes

How `fluxer_patch_bridge.engine` turns `patches/manifest.json` into changes on a
Fluxer install, and the invariants the developer CLI (`python -m
fluxer_patch_bridge.dev`) relies on.

## Install layout the engine assumes

```
<root>                               %LOCALAPPDATA%\fluxer_desktop\current (or --root)
  Fluxer.exe
  resources/
    app.asar                         main process + renderer entry (asar-replace targets)
    app.asar.unpacked/dist/renderer/ bundled renderer tree (replace + asset targets)
      assets/*.js                    hashed chunks: index-XXXX.js, chunk-YYYY.js, ...
      assets/rx-*.onnx.z / .wasm.z   neural voice payloads (asset patches)
      index.html
  .fluxer-patch-bridge/
    state.json                       transaction log (what apply changed)
    backups/<timestamp>/             per-apply copies of touched files
%APPDATA%\fluxer\modules\fluxer_renderer\   optional committed renderer module
```

`FLUXER_MODULES_DIR` overrides `%APPDATA%\fluxer\modules` (the sandbox in
`dev roundtrip` uses it so the real modules store is never opened). An install
extracted with the OpenAsar-style slim build is handled by `openasar.py`
(`python -m fluxer_patch_bridge.cli openasar --root <app> [--dry-run] [--restore]`).

## Public entry points

| Function | Returns | Notes |
|---|---|---|
| `check(root, manifest, flags=None)` | `list[str]` lines, one per patch (`OK …` / `FAIL …` / notes) | Never writes. A patch is `OK` when it is already applied **or** ready to apply; `FAIL` explains what is missing (anchor, hash pin, payload, MIME gate, chain predecessor). |
| `apply(root, manifest, dry_run=False, flags=None)` | `list[str]` lines ending `APPLIED <n> patch(es); backup: <rel>` | Applies pending patches in manifest order, backs up each touched file first, appends a transaction to `state.json`. `APPLIED 0` on an already-patched install (idempotent). `dry_run=True` reports without writing. |
| `rollback(root)` | `str` (`ROLLED BACK <n> patch(es)`) | Restores the last transaction's files from its backup, removes files the transaction created (asset mirrors `.onnx`/`.wasm` companions), and rewrites `state.json`. |

`flags` comes from `parse_developer_flags(args)`: `--igpu` / `--hardware-gpu`
(exclusive, hardware wins), `--encode`, `--decode`. They only affect generated
launcher files (`startup-profile` → `Fluxer-Startup.json`). `--encode` /
`--decode` are no-ops for real WebRTC on Windows (Media Foundation) and must not
be turned into `--disable-webrtc-hw-encoding` style flags.

## Target resolution

A manifest target is either a plain relative path (under `<root>` or under the
module dir) or `@module:<module>/<relative>`. For the renderer:

- `@module:fluxer_renderer/...` → committed renderer module when one exists and
  is preferred (`_bundled_renderer_preferred`), otherwise the **bundled**
  unpacked tree `resources/app.asar.unpacked/dist/renderer` with `module=None`.
- `_locate_by_signature` finds a chunk by its `signature` substring when the
  pinned hashed filename moved to a new build (`_resolve_patch_file`).

`asar-replace` patches edit packed JS inside `resources/app.asar`:
`_resolve_asar_inner` tries the pinned `inner` path first and then picks the one
packed text entry whose content satisfies the replacements. **Hash pins
(`sha256`, `post_sha256`, `*_alt`) of an `asar-replace` patch are hashes of
`resources/app.asar` itself**, not of the inner file.

## Replacement semantics (`replacements.py`)

Each patch has a `replacements` list. A change is either

- literal: `{"old": "...", "new": "...", "old_count": n}` — exact swap; an empty
  `new` deletes `old`; or
- regex: `{"old_regex": "...", "new": "...", "old_count": n}` — Python regex;
  `{{N}}` in `new` expands capture group `N` (carries renamed minified
  identifiers across builds).

`change_state(text, change)` classifies the text as `READY` (old present exactly
`old_count` times), `APPLIED` (new present), or a problem state. `check()`
accepts `OK` only when every change is READY or APPLIED and the file hash is in
the patch's pre or post sets (`sha256`/`sha256_alt`, `post_sha256`/`post_sha256_alt`).

### Chains

Several patches can touch the same file; they run in manifest order and each
one's `sha256` is the cumulative hash **before** its changes, `post_sha256` the
hash **after** them. Every member of a chain carries the chain's terminal hash
in `post_sha256_alt` (and old pins in `sha256_alt`), so re-ordering or adding a
member does not break the already-applied check. `_simulate_chain` computes the
cumulative state without touching disk.

`_guard_main` syntax-checks the raw `new` text of main-process (`asar`/main
chunk) patches with Node before the change is committed, so a broken injection
fails the apply instead of bricking startup. Because the guard parses the raw
replacement, chain members that live in the main process must stay **literal**
(`old`/`new`), not `old_regex`.

## Bundled renderer mirroring (the 0.5.36 fix)

Fluxer's renderer fetches neural-voice assets by stripping `.z`:

```js
const buf = await fetchBuf(u.replace(/\.z$/, ""));   // assets/rx-ort-wasm.wasm
const raw = await payload(buf);                      // DecompressionStream('deflate')
```

`asset` patches carry the zlib-compressed payload (`patches/rx/*.z` or the
unpacked `.onnx.z`/`.wasm.z` already in the tree). When a renderer module is
committed, `_mirror_renderer_asset` writes the file into the module. When the
patch resolves to the **bundled** tree (`module=None`), the payload lands as
`assets/<name>.z` **and** the plain companion `assets/<name>` with the same
zlib bytes must be written too:

- `_unpacked_renderer_rel(root, source)` maps a bundled file back to its
  relative path under the renderer tree (`None` when outside it).
- `_mirror_renderer_asset(root, module, source, target_rel)` returns the list of
  relative paths it created (now including `.z` → plain companions).
- `apply()` stores those created paths in the transaction as `mirrors`, counts
  them in `APPLIED <n>`, and `rollback` unlinks them.
- `_asset_verdict` adds a companion note (`… companion …`) when `.z` files are
  present without their plain twins, so `check()` tells an old install to
  re-apply instead of silently failing at runtime.

A companion-only apply is still a repair: the transaction is mirrors-only
(`{"id": …, "mirrors": [...]}`), and re-running `apply` afterwards reports
`APPLIED 0`.

`FLUXER_ASSET_GATE_EXTS` is the set of extensions the renderer's
`fluxer-app://` MIME gate serves (`.onnx`, `.wasm`, `.gz`, …). Asset targets
must strip to an extension in this set; `.z` is not served because the worker
strips it. `dev inspect` flags any asset patch outside the set.

## Renderer log ring

The receive-noise-suppression overlay keeps a ring log in localStorage under
`receive-noise-suppression:log`; Chromium LevelDB WAL records use
`crc32(4) len(2) type(1) data`. Lines such as
`fetch /assets/rx-ort-wasm.wasm.z -> HTTP 404 at fetchBuf (rx-chain-worker.js:89:20)`
followed by `using RNNoise: chainBroken` are the signature of the missing
companion bug. `GET http://127.0.0.1:9222/json` (remote debugging) exposes the
renderer console when needed.

## Opt-in HDR screen-share switch

`main-startup-profile` injects a startup IIFE into a main-process chunk. When
the marker file `hdr-stream-fix.enabled` exists next to `Fluxer.exe`
(`path.join(path.dirname(process.execPath), 'hdr-stream-fix.enabled')`), the
IIFE appends `--force-color-profile=srgb` (lowercase; Chromium rejects
`"sRGB"`) for that Fluxer process only and logs
`[FluxerStartup] hdr-stream-fix enabled: force-color-profile=srgb`. Without the
marker nothing is appended. It does not change monitor settings; it is
per-process. `tests/startup_profile.cjs` asserts both paths (default: no
`force-color-profile` switch; marker present: switch added and nothing else
changes).
