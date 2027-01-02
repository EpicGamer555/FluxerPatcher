# AGENTS.md — working on FluxerPatchBridge

This file is the entry point for anyone (human or AI agent) changing this
repository. Read it before editing; it lists the conventions that keep the
patch manifest, the package and the release zip consistent.

## What this is

`fluxer_patch_bridge` applies reviewed, reversible patches to a Fluxer desktop
install (Electron app): bundled-renderer asset overrides (the neural voice
chain `rx-*`), renderer/main-process JS replacements, an opt-in startup
profile, and an OpenAsar-style slim build. Patches are declared in
`patches/manifest.json`; every patch records the exact pre/post file hashes so
it fails closed when Fluxer ships a new build.

## Layout

| Path | Role |
|---|---|
| `fluxer_patch_bridge/` | **Source of truth** for the package (engine, dev CLI, asar, replacements, models, cli, openasar). |
| `FluxerPatchBridge-Share/` | Release payload. Contains a **mirror** of `fluxer_patch_bridge/`, the CRLF manifest, `patches/rx/*` payloads, `openasar/`, `README.bat`, `README.md`, `SHARE-INFO.txt`, `START-HERE.txt` and `Run-Fluxer-Bridge.bat`. Users extract this folder and run `README.bat`. |
| `FluxerPatchBridge-*.zip` | Built release archives (untracked; never `git add -A`). |
| `patches/manifest.json` | Root manifest (LF, canonical formatting). |
| `patches/rx/` | Override payload files referenced by `asset` patches (e.g. `rx-chain-worker.js`). |
| `tests/` | pytest suites (`test_*.py`) + standalone `node tests/*.cjs` harnesses for injected JS. |
| `docs/` | `ENGINE.md` (how the engine works), `PATCHES.md` (manifest schema). |
| `scratch/` | Operational scripts used for past re-pins and releases (`build_zip.py`, `publish_release.py`, `repin_*.py`, `ptvenv/`). Prefer `python -m fluxer_patch_bridge.dev` over these. |
| `pyproject.toml` | Packaging metadata; `version` must equal `VERSION` in `FluxerPatchBridge-Share/README.bat`. |

`README.md` and `README.bat` exist **twice** (root and share) as byte copies:
after editing the share copy run `cp FluxerPatchBridge-Share/README.* .`.

## Command cheat sheet

Run from the repo root. `dev` is `python -m fluxer_patch_bridge.dev` — it works
in a checkout and in an extracted share folder.

| Task | Command |
|---|---|
| Manifest summary + structural checks (duplicates, missing payloads, MIME gate) | `python -m fluxer_patch_bridge.dev inspect` |
| Per-patch health against a renderer tree + `app.asar` | `python -m fluxer_patch_bridge.dev anchors [--renderer <tree>] [--app <root>] [--no-asar]` |
| Re-pin `replace` chains after a Fluxer update (dry-run first) | `python -m fluxer_patch_bridge.dev repin [--renderer <tree>] [--write]` |
| Full test gate: pytest + all `tests/*.cjs` | `python -m fluxer_patch_bridge.dev test` |
| Mirror package + manifest into the share folder | `python -m fluxer_patch_bridge.dev sync-share [--write]` |
| Build the release zip | `python -m fluxer_patch_bridge.dev build --version <ver>` |
| Verify a zip against the share folder | `python -m fluxer_patch_bridge.dev verify-zip <zip>` |
| Sandboxed check → apply → check → apply → rollback on a COPY of an install | `python -m fluxer_patch_bridge.dev roundtrip [--app <install>] [--keep]` |
| Apply/check/rollback for real (what the share README.bat drives) | `python -m fluxer_patch_bridge.cli check --root <app>` / `apply` / `rollback` |

`dev anchors`/`repin` default to the local Fluxer install and never modify
anything (`repin` writes the manifest only with `--write`). `roundtrip` copies
the install into a temp folder and sets `FLUXER_MODULES_DIR` to a sandbox
modules dir; the live install is only read.

## Golden rules

1. **Never modify the user's live Fluxer install** (`%LOCALAPPDATA%\fluxer_desktop`).
   Reads are fine (`anchors`, `roundtrip`); writes are not. Test in a sandbox.
2. **`fluxer_patch_bridge/` is the source; `FluxerPatchBridge-Share/` is a
   mirror.** After any package change run `dev sync-share --write` and commit
   both sides so `dev sync-share` reports every row `same`.
3. **Manifest bytes are canonical**: root = `json.dumps(manifest, indent=2,
   ensure_ascii=False)` UTF-8, LF, **no trailing newline**; share copy = same
   text with CRLF plus a final `\r\n`. Use `dev.dump_manifest()`; a hand edit
   that changes formatting produces a huge noisy diff.
4. **Chunk filenames are grep anchors, not constants.** Every renderer build
   renames hashed chunks. Find targets by `signature`, verify with `dev
   anchors`, and only then re-pin with `dev repin --write`.
5. **Fail closed on hashes.** A `replace` patch must carry `sha256` (pre) and
   `post_sha256` (post); when a chain has >1 patch on one file, each member's
   `sha256`/`post_sha256` is the cumulative state and every member lists the
   chain's terminal hash in `post_sha256_alt`. Never loosen `check()`.
6. **`asar-replace` hashes are of `resources/app.asar`**, not the inner file.
7. **Bundled renderer first.** When there is no committed `fluxer_renderer`
   module, asset patches land in `<app>/resources/app.asar.unpacked/dist/renderer`
   with `module=None`; `_mirror_renderer_asset` must also write the plain
   non-`.z` companion for every `.z` payload (the worker fetches the stripped
   name). See `tests/test_engine.py::MirrorTests`.
8. **Measure before claiming a win**, and never ship a Chromium
   `--enable-features=` flag without checking the default in the tagged
   Chromium source. `--encode`/`--decode` are no-ops on Windows (Media
   Foundation); never emit `--disable-webrtc-hw-encoding/decoding`.
9. **Do not change the user's display/system state** (HDR, resolution) to
   reproduce a bug. The HDR screen-share mitigation is app-scoped, off by
   default, opt-in via the marker file `hdr-stream-fix.enabled` next to
   `Fluxer.exe`.
10. **Gates before "done"**: `dev test` (all green), `dev inspect` (MANIFEST OK),
    `dev sync-share` (clean), then `dev build` + `dev verify-zip`. For engine
    changes also `dev roundtrip` on a copy.

## Workflows

### Change or add a patch

1. Edit `patches/manifest.json` (or the generator script for bulk work). Keep
   patch ids stable; `patch_count` must equal `len(patches)`.
2. Run `dev inspect` and `dev anchors`. Anchors should be `OK` for your patch;
   other patches show `WARN`/`FAIL` only if the build moved (then re-pin).
3. Tests for injected JS: add/extend a `tests/*.cjs` harness; engine/CLI code:
   add a pytest in `tests/`. `dev test` must pass.
4. `dev sync-share --write`, copy READMEs if touched.

### Re-pin after a Fluxer update

1. Point `dev anchors --renderer <pristine renderer tree>` at the **new** build's
   `resources/app.asar.unpacked/dist/renderer` (a fresh install/download, before
   applying patches). `FAIL` rows tell you which signatures moved.
2. For moved code, update the replacement `old` text / `target` in the manifest
   (only the human/agent can decide the new `new` payload).
3. `dev repin` shows the dry-run plan; then `dev repin --write` stamps targets,
   `sha256` (with old pins moved into `sha256_alt`) and `post_sha256`
   (`post_sha256_alt` keeps the chain terminal hash) and the CRLF share copy.
4. `main-*` patches live inside `app.asar`; their chains are verified by
   `dev anchors` against `resources/app.asar`. Literal `new` text only for
   asar chains (`_guard_main` syntax-checks the raw replacement).
5. `dev roundtrip` then `dev test`, then release.

`repin` on an already-patched tree reverses the chain in memory to recover the
pristine text (useful for `anchors` on the user's own install). Chains that
contain a regex or deletion change cannot be reversed exactly: they are marked
`approximate`, their pins are not verified, and `repin --write` refuses until
you pass a pristine renderer tree.

### Release

1. Bump `set "VERSION=…"` in `FluxerPatchBridge-Share/README.bat` and
   `version` in `pyproject.toml` (a test enforces they match). Add the
   changelog bullet(s) to the share README (md + bat), then copy both READMEs
   to the repo root.
2. `dev sync-share --write`; `dev test`; `dev inspect`.
3. `dev build --version <ver>` (writes `FluxerPatchBridge-<ver>.zip` in the
   repo root) then `dev verify-zip FluxerPatchBridge-<ver>.zip`.
4. Commit only the intended files (never `git add -A`; old zips are untracked),
   tag `git tag <ver>`, push `main` + tag, publish the GitHub release with the
   zip and the sha256 from `dev build` output.
5. Confirm the GitHub asset digest equals the local `sha256sum` of the zip.

## Code map

| Module | What to know |
|---|---|
| `engine.py` | `parse_developer_flags`, `load_manifest`, `check(root, manifest, flags) -> list[str]`, `apply(root, manifest, dry_run=False, flags=None) -> list[str]`, `rollback(root) -> str`. State lives in `<root>/.fluxer-patch-bridge/state.json`. Helpers: `_unpacked_renderer_root/_unpacked_renderer_rel`, `_mirror_renderer_asset` (returns mirrored relative paths), `_asset_verdict`, `_simulate_chain`, `_guard_main`, `_resolve_patch_file`, `_resolve_asar_inner`, `_modules_root` (honours `FLUXER_MODULES_DIR`), `FLUXER_ASSET_GATE_EXTS` (the `fluxer-app://` MIME map — asset targets must keep an extension in it). |
| `replacements.py` | `change_state(text, change) -> READY/APPLIED/…`, `apply_change`, `replacement_problem`, `is_regex`. States classify each change; `{{N}}` in regex `new` expands capture group N so renamed minified identifiers carry over. |
| `asar.py` | `Archive.read/iter_entries/data_for`, `build_archive`, `replace_in_archive`. Use this to inspect/rebuild bundles; never trust `grep -a` on an asar. |
| `models.py` | `Patch` dataclass: manifest entry → typed fields (`replace`/`asar-replace`/`asset`/`launcher`/`diff`). |
| `cli.py` | Front door used by the share `README.bat`: `check`/`apply`/`rollback`/`openasar`. `--root` is required; `--manifest` defaults to `patches/manifest.json`. |
| `openasar.py` | Slim `app.asar` build/restore (`openasar` CLI). |
| `dev.py` | Developer CLI described above. Import `inspect_manifest`, `anchors_report`, `chain_plan`, `repin_manifest`, `run_tests`, `build_zip`, `verify_zip`, `sync_share`, `roundtrip`, `dump_manifest` from tests instead of shelling out. |
| `tests/` | pytest: `test_engine.py` (engine + `MirrorTests`), `test_dev_cli.py` (dev CLI), `test_replacements.py`, `test_rx_alloc.py`, `test_call_audio.py`, `test_openasar.py`, `test_startup_syntax.py`. Node: `display-budget.cjs`, `gc_idle.cjs`, `mic-policy.cjs`, `minimized_cache.cjs`, `quiet-ui.cjs`, `share-policy.cjs`, `startup_profile.cjs`, `ui-clock.cjs` — each reads `patches/manifest.json`, runs the injected fragment in `vm` and asserts behaviour. |

## Environment

- Python ≥ 3.10 (tested on 3.14). The interpreter running `dev.py` may lack
  pytest: `dev test` auto-detects `scratch/ptvenv`, `.venv` or `venv`, and
  honours `PYTEST_PYTHON`; create one with
  `uv venv scratch/ptvenv --python 3.14 && uv pip install --python scratch/ptvenv/Scripts/python.exe pytest`.
- Node ≥ 20 is needed only for the `tests/*.cjs` harnesses (`dev test` skips
  with a clear failure if `node` is not on PATH).
- Windows paths: `default_app_root()` = `%LOCALAPPDATA%\fluxer_desktop\current`,
  `default_modules_root()` = `%APPDATA%\fluxer\modules`; override with
  `--app`/`--renderer` or the `FLUXER_MODULES_DIR` env var (sandboxing).
- Git: remote `origin` = `https://github.com/EpicGamer555/FluxerPatcher.git`
  (branch `main`). Push uses the Windows Credential Manager entry
  `gh:github.com:splatterpen`; do not print tokens into logs.

## Pitfalls seen before

- "chain unavailable" in the neural voice chain = the `.z` payloads were
  mirrored without their plain `.onnx`/`.wasm` companions (see `docs/ENGINE.md`,
  "Bundled renderer mirroring").
- `Invalid forced color profile: "sRGB"` → Chromium wants lowercase `srgb`.
- A hand-edited manifest that changes JSON formatting rewrites thousands of
  lines; always round-trip through `dev.dump_manifest()`.
- A claimed "second apply re-applies 1 patch" was a half-applied sandbox, not
  an engine bug — reproduce inside `dev roundtrip` before chasing engine bugs.
- Never run `gbrain setup hermes` or edit `config.yaml` by hand on this
  machine; unrelated to this repo but repeated here for the local agent.
