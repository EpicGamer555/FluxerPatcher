# Manifest reference (`patches/manifest.json`)

`schema: 1`. Top-level keys, in canonical order:

```json
{
  "schema": 1,
  "target": {
    "name": "fluxer",
    "version": "2026.1230.214704",
    "renderer_module": "",
    "renderer_build": "2026.1230.214704",
    "renderer_note": "free text: what changed in this re-pin"
  },
  "patches": [],
  "patch_count": 62
}
```

- `target.version` — Fluxer desktop build the pins were stamped on.
- `target.renderer_module` — `""` when patches land in the bundled renderer
  (`resources/app.asar.unpacked/dist/renderer`); otherwise the module hash/name.
- `target.renderer_build` — build of the renderer tree the renderer pins match.
- `patch_count` — must equal `len(patches)` (`dev inspect` fails otherwise).

`patches/minimal-manifest.json` is an old experimental subset (not shipped);
it is kept for reference only and its pins are stale.

## Canonical byte format

| Copy | Format |
|---|---|
| `patches/manifest.json` (repo root, source) | `json.dumps(manifest, indent=2, ensure_ascii=False)` UTF-8, LF, **no trailing newline** |
| `FluxerPatchBridge-Share/patches/manifest.json` | The same JSON text with CRLF line endings plus one final `\r\n` |

`fluxer_patch_bridge.dev.dump_manifest(manifest, crlf=False)` produces both.
`dev repin --write` and `dev sync-share --write` write them this way;
`tests/test_dev_cli.py` pins the format.

Manifest order is apply order. Patches that touch the same file form a chain
(see "Chains").

## Common patch fields

| Field | Meaning |
|---|---|
| `id` | Unique kebab-case id; used by `check`/`apply` output, backups and tests. |
| `kind` | `replace`, `asar-replace`, `asset`, `launcher` (`diff` is accepted by the engine, unused). |
| `description` | Human sentence shown nowhere critical; keep it factual. |
| `enabled` | `false` disables the patch without removing it (none currently). |
| `source` | Where the patch came from (`fluxer-adapter`, `electron-adapter`, …). |
| `target` | Path or `@module:<module>/<relative>` (renderer targets: `@module:fluxer_renderer/...`). |
| `signature` | A substring of the **pristine** file used to find the file again when its hashed chunk name changes. It is a grep anchor, not a constant. |
| `sha256` / `sha256_alt` | Pre-patch file hash / list of older pre-patch hashes still accepted by `check`. |
| `post_sha256` / `post_sha256_alt` | Post-patch file hash / list of other accepted post hashes (chain terminal hash for every member of a chain). |
| `compatible` | Optional compatibility metadata used by older generators. |
| `old_count` | Optional top-level copy of the expected occurrence count. |

## Kinds

### `replace` — text swap in an unpacked file (renderer chunks, `index.html`)

```json
{
  "id": "rx-display-budget",
  "kind": "replace",
  "enabled": true,
  "target": "@module:fluxer_renderer/assets/<chunk>.js",
  "signature": "<pristine substring>",
  "description": "...",
  "sha256": "<hash of file before this patch>",
  "post_sha256": "<hash of file after this patch>",
  "sha256_alt": ["<older pins>"],
  "post_sha256_alt": ["<chain terminal hashes>"],
  "replacements": [
    { "old": "…", "new": "…", "old_count": 1 }
  ]
}
```

Replacements (`replace` and `asar-replace` share the shape):

| Shape | Keys | Semantics |
|---|---|---|
| literal | `old`, `new`, `old_count` | Exact text swap; an empty `new` deletes `old`; `old_count` is the exact number of occurrences expected. |
| regex | `old_regex`, `new`, `old_count` | Python regex; `{{N}}` in `new` expands capture group `N`. Use it to survive renamed minified identifiers (one build's `te.IS`, the next build's `tt.IS`). |

Rules:

- `signature` must not be part of text that the patch itself rewrites.
- `index.html` is never retargeted by signature (only its own path).
- Main-process targets inside `app.asar` must use **literal** replacements only,
  because `_guard_main` syntax-checks the raw `new` string before committing.
- Never use `--enable-features=` for a flag that is already default-on in the
  tagged Chromium source; `--encode`/`--decode` are no-ops on Windows.

### `asar-replace` — text swap inside packed `resources/app.asar`

```json
{
  "id": "main-startup-profile",
  "kind": "asar-replace",
  "target": "resources/app.asar",
  "inner": "dist/main/chunks/<chunk>.js",
  "replacements": [ { "old": "…", "new": "…" } ],
  "sha256": "<hash of resources/app.asar before>",
  "post_sha256": "<hash of resources/app.asar after>"
}
```

- `inner` is the last known packed path; if that path is gone, the engine finds
  the single packed JS entry whose content satisfies the replacements
  (`_resolve_asar_inner`).
- **Hashes are of `resources/app.asar`**, not of the inner file.
- Use `fluxer_patch_bridge.asar.Archive` to inspect or rebuild bundles; raw
  `grep -a` on an asar mangles output.

### `asset` — drop an override file into the renderer tree

```json
{
  "id": "rx-asset-dtln-2-onnx-z",
  "kind": "asset",
  "target": "@module:fluxer_renderer/assets/rx-dtln-2.onnx.z",
  "file": "rx/rx-dtln-2.onnx.z",
  "sha256": "<hash of the payload file>",
  "bytes": 1234567,
  "upsert": true
}
```

- `file` is relative to `patches/`.
- `target` must sit under `@module:fluxer_renderer/assets/` **and** strip (remove
  a trailing `.z`) to an extension in `engine.FLUXER_ASSET_GATE_EXTS` — the MIME
  map of the `fluxer-app://` protocol. The worker fetches the stripped name, so
  for every `*.z` target apply also writes the plain companion (same zlib bytes);
  see `docs/ENGINE.md` → "Bundled renderer mirroring".
- Pair override JS (`rx-chain-core.js`, `rx-chain-worker.js`,
  `rx-chain.worklet.js`) with the model payloads it fetches.

### `launcher` — generated launcher / startup profile

```json
{
  "id": "startup-profile",
  "kind": "launcher",
  "target": "Fluxer.exe",
  "output": "Fluxer-Startup.json",
  "arguments": ["--disable-http-cache", "..."],
  "sha256": "<hash tracked for the generated profile>"
}
```

`output` is written next to `Fluxer.exe` (with developer flags appended);
`arguments` is the base list. See `docs/ENGINE.md` for `--igpu`,
`--hardware-gpu`, `--encode`, `--decode`.

## Chains (several patches on one file)

- Members are applied in manifest order.
- Each member's `sha256` is the cumulative hash **before** it runs;
  `post_sha256` the cumulative hash **after** it runs (not the hash of the file
  with only that member applied).
- All members of a chain list the **terminal** hash (after the last member) in
  `post_sha256_alt`; older such hashes accumulate there, and old `sha256` pins
  move into `sha256_alt` on re-pin.
- `dev repin --write` stamps all of this automatically. On a tree where a chain
  member is a regex/deletion change and the tree is already patched, recovery is
  marked `approximate` and `--write` refuses (use a pristine renderer tree).

## Adding a patch — checklist

1. Pick `id`, `kind`, `target`, write `replacements` (or payload file).
2. Compute pins with `python -m fluxer_patch_bridge.dev anchors` (stale/ready
   rows tell you what to fix) then `python -m fluxer_patch_bridge.dev repin --write`
   for replace chains; `asar-replace` pins are stamped by re-applying the asar
   re-pin flow on `resources/app.asar`.
3. `python -m fluxer_patch_bridge.dev inspect` → `MANIFEST OK`.
4. Add a test: `tests/*.cjs` for injected JS behaviour, `tests/test_*.py` for
   engine/dev behaviour.
5. `python -m fluxer_patch_bridge.dev test`, `sync-share --write`, release
   (see `AGENTS.md`).
