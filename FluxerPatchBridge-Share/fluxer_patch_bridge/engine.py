import hashlib
import json
import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .asar import Archive, replace_in_archive
from .models import Patch
from .replacements import APPLIED, READY, apply_change, change_state, is_regex, replacement_problem

# Developer flags: GPU selection (iGPU / hardware GPU) and video encoding/decoding.
# They take effect in the generated launcher .bat files: the matching Chromium
# switches are appended to the launcher arguments so the Fluxer window opens on
# the chosen GPU and with the requested hardware video codecs enabled.
DEF_IGPU = "--igpu"
DEF_HARDWARE_GPU = "--hardware-gpu"
DEF_ENCODE = "--encode"
DEF_DECODE = "--decode"

# Chromium/Electron command-line switches behind the developer flags.
GPU_SWITCH_IGPU = "--force_low_power_gpu"
GPU_SWITCH_HARDWARE = "--force_high_performance_gpu"
ENCODE_SWITCH = "--enable-features=AcceleratedVideoEncoder"
DECODE_SWITCH = "--enable-accelerated-video-decode"


def parse_developer_flags(args_namespace) -> dict:
    """Extract developer flags from parsed args and return a dict.

    GPU selection is exclusive: --hardware-gpu wins when both are passed and
    hardware GPU is the default when neither is passed.
    """
    flags = {
        "igpu": bool(getattr(args_namespace, "igpu", False)),
        "hardware_gpu": bool(getattr(args_namespace, "hardware_gpu", False)),
        "encode": bool(getattr(args_namespace, "encode", False)),
        "decode": bool(getattr(args_namespace, "decode", False)),
    }
    if flags["igpu"] and flags["hardware_gpu"]:
        flags["igpu"] = False
    if not flags["igpu"] and not flags["hardware_gpu"]:
        flags["hardware_gpu"] = True
    return flags


def developer_launcher_arguments(flags: dict | None) -> list[str]:
    """Return the Chromium switches the generated launchers get for these flags."""
    if not flags:
        return []
    extra: list[str] = []
    if flags.get("igpu"):
        extra.append(GPU_SWITCH_IGPU)
    elif flags.get("hardware_gpu"):
        extra.append(GPU_SWITCH_HARDWARE)
    if flags.get("encode"):
        extra.append(ENCODE_SWITCH)
    if flags.get("decode"):
        extra.append(DECODE_SWITCH)
    return extra


STATE_DIR = ".fluxer-patch-bridge"
STATE_FILE = "state.json"
MODULE_TARGET_PREFIX = "@module:"
INSTALLED_FILES_JSON = ".installed-files.json"
MODULE_MANIFEST_JSON = "module.json"
# Fluxer's fluxer-app:// handler serves renderer files that the committed module
# file index does not list out of the unpacked fallback tree (the main bundle's
# we() rewrites <app.asar> -> <app.asar.unpacked> when that tree exists). A
# patch-added asset that lives only in the module store is therefore not in the
# index and 404s on fetch(); it must also be mirrored here. See
# _unpacked_renderer_root() / _mirror_renderer_asset().
UNPACKED_RENDERER_RELS = ("resources", "app.asar.unpacked", "dist", "renderer")
_SIGNATURE_TEXT_SUFFIXES = {".js", ".mjs", ".html", ".css", ".json"}

# Extensions the fluxer-app:// asset gate lets through without authorization
# (the MIME map in Fluxer's main bundle, chunk-AQFROD7B.js: oe()/zs()/un).
# ".z" and ".bin" are absent from that map. A compressed renderer asset is
# mirrored under the stripped extension, and the worker's fetchBuf() fetches
# that stripped URL; if the stripped extension is not allowlisted the gate
# returns 404. The DFN3 state blob was originally "rx-dfn-states.bin", which
# made the whole chain worker fail to init ("chain unavailable, RNNoise
# fallback"), so asset patches are validated against this allowlist.
FLUXER_ASSET_GATE_EXTS = {
    ".html", ".htm", ".js", ".mjs", ".css", ".json", ".png", ".jpg", ".jpeg",
    ".gif", ".webp", ".avif", ".svg", ".ico", ".woff", ".woff2", ".ttf", ".otf",
    ".mp3", ".mp4", ".webm", ".ogg", ".txt", ".xml", ".webmanifest", ".map",
    ".onnx", ".wasm",
}
RENDERER_ASSET_PREFIX = MODULE_TARGET_PREFIX + "fluxer_renderer/assets/"

# Fluxer downloads its renderer (index.html + assets) as a versioned "module"
# into %APPDATA%\fluxer\modules\store\fluxer_renderer\<sha256> and serves those
# files in preference to the copy bundled in resources\app.asar.unpacked.
# Module files are integrity-checked against module.json: every entry declares
# {path, bytes, sha256} and publishInstallation() re-hashes any file whose stat
# tuple in .installed-files.json ([size, mtimeMs, ctimeMs, ino]) no longer
# matches (renderer module.json does not list its own cache file, so the cache
# is usually bypassed entirely).  A patched file that disagrees with module.json
# is deemed invalid and the app re-extracts the pristine .br package on the
# next launch, silently reverting patches.  After patching a module file we
# therefore rewrite its bytes+sha256 in module.json first, then refresh the
# cached stat tuples with Node, so the patched content is the trusted content.
_NODE_SYNC_SCRIPT = r"""
const fs = require("fs");
const path = require("path");
const dir = process.cwd();
const rels = process.argv.slice(1);
const file = path.join(dir, ".installed-files.json");
const doc = JSON.parse(fs.readFileSync(file, "utf8"));
doc.files = doc.files || {};
for (const rel of rels) {
  const full = path.join(dir, rel);
  if (!fs.existsSync(full)) { delete doc.files[rel]; continue; }
  const stat = fs.lstatSync(full);
  doc.files[rel] = [stat.size, stat.mtimeMs, stat.ctimeMs, stat.ino];
}
fs.writeFileSync(file, JSON.stringify(doc));
"""


def _post_hashes(patch) -> set:
    return {h for h in [patch.post_sha256, *(patch.post_sha256_alt or [])] if h}


def _patch_pre_states(patch) -> set:
    return {patch.sha256, *(patch.sha256_alt or [])}


def _queued_behind(chain: list, patch, state: str) -> list[str] | None:
    """Earlier patches on the same target that turn ``state`` into this patch's
    pre-state.

    Chained patches rewrite one file in sequence (A's post hash is B's pre
    hash, and so on). When the file sits at an earlier state, later patches
    cannot match their own pre hash yet -- but they are not broken either:
    they become applicable as soon as the earlier chain members apply. This
    returns those earlier patch ids in application order, or None when no
    sequence of earlier patches can make ``patch`` applicable.
    """
    ids: list[str] = []
    for other in chain:
        if other is patch:
            break
        if other.enabled and state in _patch_pre_states(other) and other.post_sha256:
            state = other.post_sha256
            ids.append(other.id)
    return ids if state in _patch_pre_states(patch) else None


def _patch_covered(group: list, patch, state: str) -> bool:
    """True when ``state`` sits at or after this patch's post state.

    A patch is covered when the file already is in one of the patch's post
    hashes, or when the file moved past its post state because later patches
    on the same target applied on top of it. A state equal to the patch's own
    pre hash is never covered -- that patch still has to run.
    """
    if state in _post_hashes(patch):
        return True
    if state in _patch_pre_states(patch):
        return False
    ahead = False
    for other in group:
        if other is patch:
            ahead = True
            continue
        if not ahead or not other.enabled:
            continue
        if state in _patch_pre_states(other) or state in _post_hashes(other):
            return True
    return False


def _target_chains(root: Path, patches: list) -> dict[str, list]:
    """Group enabled patches by resolved target path, in manifest order.

    Manifest order is the application order; for a target rewritten by several
    patches this list is the chain used for queued/coverage decisions.
    """
    chains: dict[str, list] = {}
    for patch in patches:
        if not patch.enabled:
            continue
        try:
            target, _module, _remapped = _resolve_patch_file(root, patch)
        except (FileNotFoundError, ValueError):
            continue
        chains.setdefault(str(target), []).append(patch)
    return chains


def _structure_problem(patch) -> str | None:
    """Patch validations that do not need the target's current content.

    Queued patches cannot run the full replacement validation yet (their old
    text only exists after earlier chain members apply), so ``check`` validates
    structure only for them.
    """
    if patch.kind in ("replace", "asar-replace"):
        if not patch.replacements:
            return f"{patch.kind} patches require at least one replacement"
        for change in patch.replacements:
            new = change.get("new")
            if not isinstance(new, str):
                return "replacement entries require old text and a new string"
            if change.get("old_regex") is not None:
                regex = change.get("old_regex")
                if not isinstance(regex, str) or not regex:
                    return "replacement entries require a non-empty old_regex"
                continue
            old = change.get("old")
            if not isinstance(old, str) or not old:
                return "replacement entries require non-empty old and new text"
        if patch.kind == "asar-replace" and not patch.inner:
            return "asar-replace patches require an inner archive path"
    if patch.kind == "launcher" and (not patch.output or not patch.arguments):
        return "launcher patches require output and arguments"
    if patch.kind == "asset" and patch.file is None:
        return "asset patches require a file"
    if patch.kind == "asset":
        target = str(patch.target or "").replace("\\", "/")
        if target.startswith(RENDERER_ASSET_PREFIX):
            name = target[len(RENDERER_ASSET_PREFIX):]
            served = name[:-2] if name.endswith(".z") else name
            extension = Path(served).suffix.lower()
            if extension not in FLUXER_ASSET_GATE_EXTS:
                return (
                    f"renderer asset {name!r} would be served as {served!r}, but the fluxer-app:// "
                    f"asset gate only serves extensions in its MIME map "
                    f"({extension or 'no extension'} is not one); use an allowlisted extension "
                    f"such as .onnx or .wasm for the file name"
                )
    if patch.kind not in ("diff", "replace", "asar-replace", "launcher", "asset"):
        return f"unsupported patch kind {patch.kind}"
    return None


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_manifest(path: Path) -> tuple[dict[str, Any], list[Patch]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != 1:
        raise ValueError("unsupported manifest schema")
    target = data.get("target", {})
    if target.get("name") != "fluxer":
        raise ValueError("manifest target must be 'fluxer'")
    patches = [Patch.from_json(item, path.parent) for item in data.get("patches", [])]
    ids = [patch.id for patch in patches]
    if len(ids) != len(set(ids)):
        raise ValueError("patch ids must be unique")
    return data, patches


def _replacement_problem(text: str, replacements: list[dict[str, Any]]) -> str | None:
    """Return the first mismatch for a list of text replacements, or None."""
    return replacement_problem(text, replacements)


def _refresh_openasar_state(root: Path, asar_path: Path) -> None:
    """Keep the slim-build restore bookkeeping in sync after a packed patch."""
    state_path = root / STATE_DIR / "openasar.json"
    if not state_path.is_file():
        return
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    data["slim_sha256"] = sha256(asar_path)
    data["slim_size"] = asar_path.stat().st_size
    state_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _modules_root() -> Path:
    """Folder holding Fluxer's downloaded modules (state.json + store/)."""
    override = os.environ.get("FLUXER_MODULES_DIR")
    if override:
        return Path(override)
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise FileNotFoundError("cannot locate the Fluxer module store (APPDATA is not set)")
    return Path(appdata) / "fluxer" / "modules"


def _module_target(name: str, relative: str, modules_root: Path | None = None) -> tuple[Path, dict[str, Any]]:
    base = modules_root or _modules_root()
    state_path = base / "state.json"
    if not state_path.is_file():
        raise FileNotFoundError(f"Fluxer module state not found: {state_path}")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    committed = (state.get("committed") or {}).get(name)
    # Fluxer may have downloaded and staged a renderer update without listing
    # it in `committed` yet (for example, before the next app launch). In that
    # state the staged module is the only available renderer payload; allow the
    # user-requested patch to target it. Prefer committed modules whenever one
    # exists so an update staged alongside a live renderer is never patched by
    # mistake.
    if not committed:
        committed = ((state.get("staged") or {}).get("modules") or {}).get(name)
    if not committed:
        raise ValueError(f"Fluxer module is neither committed nor staged: {name}")
    rel_path = Path(*[part for part in relative.split("/") if part])
    if rel_path.is_absolute() or ".." in rel_path.parts:
        raise ValueError(f"invalid module-relative path: {relative}")
    module_dir = (base / "store" / name / str(committed)).resolve()
    target = (module_dir / rel_path).resolve()
    if module_dir not in target.parents:
        raise ValueError(f"patch target escapes module directory: {relative}")
    return target, {"module": name, "dir": str(module_dir), "rel": rel_path.as_posix()}


RENDERER_MODULE_NAME = "fluxer_renderer"


def _version_key(text: Any) -> tuple[int, ...] | None:
    """Parse a dotted numeric build version ("2026.1221.210856") for comparison."""
    if not text:
        return None
    pieces = str(text).strip().split(".")
    if not pieces or not all(piece.isdigit() for piece in pieces):
        return None
    return tuple(int(piece) for piece in pieces)


def _renderer_version(directory: Path) -> tuple[int, ...] | None:
    """Read a renderer tree's build version.

    The bundled tree ships ``version.json`` ({"version": ...}); a module store
    directory has no version.json and carries the build in module.json's
    ``build_version``.
    """
    for filename, key in (("version.json", "version"), (MODULE_MANIFEST_JSON, "build_version")):
        try:
            data = json.loads((directory / filename).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            version = _version_key(data.get(key))
            if version is not None:
                return version
    return None


def _bundled_renderer_preferred(root: Path, module_dir: Path) -> bool:
    """True when Fluxer serves the bundled renderer instead of the module store.

    Fluxer's module updater retires an installed ``fluxer_renderer`` module
    when "the renderer bundled with this shell is at least as new"
    (main.log: ``bundled-renderer-preferred``) and then serves
    ``resources/app.asar.unpacked/dist/renderer``. Patching the module store in
    that state is pointless: the module directory is deleted at the next
    launch, so the patches vanish. Renderer patches must go to whichever tree
    Fluxer will actually serve.
    """
    tree = _unpacked_renderer_root(root)
    if tree is None:
        return False
    if not module_dir.is_dir():
        return True
    bundled = _renderer_version(tree)
    module = _renderer_version(module_dir)
    if bundled is None or module is None:
        return False
    return bundled >= module


def _resolve_renderer_target(root: Path, relative: str, modules_root: Path | None = None) -> tuple[Path, dict[str, Any] | None]:
    """Resolve a fluxer_renderer target to the tree Fluxer actually serves.

    Prefer the bundled tree when no module is installed (or its directory is
    gone) and whenever the bundled renderer is at least as new as the module
    build - in that state Fluxer retires the module and serves bundled, so a
    module-store patch would be discarded on the next launch.
    """
    rel_path = Path(*[part for part in relative.split("/") if part])
    if rel_path.is_absolute() or ".." in rel_path.parts:
        raise ValueError(f"invalid module-relative path: {relative}")
    module_error: Exception | None = None
    module_meta: dict[str, Any] | None = None
    module_target: Path | None = None
    try:
        module_target, module_meta = _module_target(RENDERER_MODULE_NAME, relative, modules_root)
    except (FileNotFoundError, ValueError) as error:
        module_error = error
    bundled = _unpacked_renderer_root(root)
    if bundled is not None and (
        module_meta is None or _bundled_renderer_preferred(root, Path(module_meta["dir"]))
    ):
        return (bundled / rel_path).resolve(), None
    if module_meta is not None and module_target is not None:
        return module_target, module_meta
    assert module_error is not None
    raise module_error


def resolve_target(root: Path, raw: str, modules_root: Path | None = None) -> tuple[Path, dict[str, Any] | None]:
    """Map a manifest target to an absolute path plus optional module metadata."""
    raw = raw.replace("\\", "/")
    if raw.startswith(MODULE_TARGET_PREFIX):
        rest = raw[len(MODULE_TARGET_PREFIX):]
        if "/" not in rest:
            raise ValueError(f"module target needs @module:<name>/<path>: {raw}")
        name, relative = rest.split("/", 1)
        if name == RENDERER_MODULE_NAME:
            return _resolve_renderer_target(root, relative, modules_root)
        return _module_target(name, relative, modules_root)
    target = (root / raw).resolve()
    if root.resolve() not in target.parents:
        raise ValueError(f"patch target escapes root: {raw}")
    return target, None


def _resync_module_manifest(module_dir: Path, rels: list[str], add: list[str] | None = None) -> None:
    """Rewrite module.json bytes+sha256 for patched files.

    Fluxer validates installed module files against these declarations on the
    next launch; without this step the app treats the patch as corruption and
    re-extracts the pristine package from modules/download/<sha>.br.
    Files listed in ``add`` (asset patches with ``upsert``) may be appended
    when module.json does not declare them yet; everything else must already
    be declared.
    """
    manifest_path = module_dir / MODULE_MANIFEST_JSON
    if not manifest_path.is_file():
        raise RuntimeError(f"module {module_dir} has no {MODULE_MANIFEST_JSON}; refusing to patch it")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = data.get("files", [])
    entries = {entry.get("path"): entry for entry in files if isinstance(entry, dict)}
    allowed_new = set(add or ())
    for rel in rels:
        entry: dict[str, Any] | None = entries.get(rel)
        target = module_dir / rel
        if entry is None:
            if rel not in allowed_new:
                raise RuntimeError(f"{MODULE_MANIFEST_JSON} in {module_dir} does not declare {rel}")
            entry = {"path": rel}
            files.append(entry)
            entries[rel] = entry
        entry["bytes"] = target.stat().st_size
        entry["sha256"] = sha256(target)
    data["files"] = files
    manifest_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _sync_module_installed_files(module_dir: Path, rels: list[str]) -> None:
    """Refresh the cached stat tuples so Fluxer's module check still passes."""
    try:
        result = subprocess.run(
            ["node", "-e", _NODE_SYNC_SCRIPT, *rels],
            cwd=str(module_dir), capture_output=True, text=True,
        )
    except OSError as error:
        raise RuntimeError(f"node is required to patch Fluxer renderer modules: {error}") from error
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"cannot refresh {INSTALLED_FILES_JSON} in {module_dir}: {detail}")


def _sync_modules(backup_dir: Path, touched: dict[str, dict[str, Any]]) -> None:
    for name, entry in touched.items():
        module_dir = Path(entry["dir"])
        installed = module_dir / INSTALLED_FILES_JSON
        if not installed.is_file():
            raise RuntimeError(f"module {name} has no {INSTALLED_FILES_JSON}; refusing to patch it")
        json_backup = backup_dir / "modules" / name / INSTALLED_FILES_JSON
        json_backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(installed, json_backup)
        module_manifest = module_dir / MODULE_MANIFEST_JSON
        if not module_manifest.is_file():
            raise RuntimeError(f"module {name} has no {MODULE_MANIFEST_JSON}; refusing to patch it")
        manifest_backup = backup_dir / "modules" / name / MODULE_MANIFEST_JSON
        manifest_backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(module_manifest, manifest_backup)
        _resync_module_manifest(module_dir, entry["rels"], entry.get("add"))
        _sync_module_installed_files(module_dir, entry["rels"])


def _unpacked_renderer_root(root: Path) -> Path | None:
    """Return the unpacked renderer fallback tree when it exists.

    Fluxer's protocol handler resolves renderer files that are absent from the
    committed module file index against ``app.asar.unpacked/dist/renderer``.
    Patch-added assets are only written to the module store, so without a copy
    here the renderer's ``fetch()`` of them returns 404.
    """
    candidate = root.joinpath(*UNPACKED_RENDERER_RELS)
    return candidate if candidate.is_dir() else None


def _unpacked_renderer_rel(root: Path, source: Path) -> str | None:
    """POSIX path of ``source`` inside the unpacked renderer tree, else None."""
    mirror_root = _unpacked_renderer_root(root)
    if mirror_root is None:
        return None
    try:
        rel = source.resolve().relative_to(mirror_root.resolve())
    except ValueError:
        return None
    return rel.as_posix() or None


def _mirror_renderer_asset(root: Path, module: dict[str, Any] | None, source: Path,
                           expected_sha: str, transaction: dict[str, Any] | None) -> list[str]:
    """Copy a renderer asset into the unpacked fallback tree (idempotent).

    Returns the POSIX relative paths created. Only the ``fluxer_renderer``
    module and the bundled renderer tree map onto the ``dist/renderer``
    fallback; other modules have no unpacked counterpart. When
    ``transaction`` is given the mirror paths are recorded so rollback removes
    them.
    """
    mirror_root = _unpacked_renderer_root(root)
    if mirror_root is None:
        return []
    if module is None:
        # Bundled-renderer target: the asset already lives in the unpacked
        # tree, so only the non-".z" companion may still need publishing.
        rel = _unpacked_renderer_rel(root, source)
        if not rel:
            return []
        mirrors: list[str] = []
        if rel.endswith(".z"):
            plain_rel = rel[:-2]
            plain_target = mirror_root / plain_rel
            if not (plain_target.is_file() and sha256(plain_target) == expected_sha):
                plain_target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, plain_target)
                mirrors.append(plain_rel)
        if transaction is not None and mirrors:
            transaction.setdefault("mirrors", []).extend(mirrors)
        return mirrors
    if module.get("module") != "fluxer_renderer":
        return []
    rel = module.get("rel")
    if not rel:
        return []
    mirrors = []
    mirror_target = mirror_root / rel
    if not (mirror_target.is_file() and sha256(mirror_target) == expected_sha):
        mirror_target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, mirror_target)
        mirrors.append(rel)
    # Non-".z" companion: the fluxer-app:// asset gate (oe()/zs() in
    # chunk-AQFROD7B.js) only lets through extensions present in its MIME map,
    # and ".z" is absent, so the rx-chain worker fetches the stripped ".z" URL.
    # Store the same compressed bytes under a gate-allowlisted extension
    # (.wasm / .onnx); payload() still decompresses because it tests the
    # original ".z" URL. Extensions outside FLUXER_ASSET_GATE_EXTS (e.g. ".bin")
    # are rejected by _structure_problem for renderer asset patches.
    if rel.endswith(".z"):
        plain_rel = rel[:-2]
        plain_target = mirror_root / plain_rel
        if not (plain_target.is_file() and sha256(plain_target) == expected_sha):
            plain_target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, plain_target)
            mirrors.append(plain_rel)
    if transaction is not None and mirrors:
        transaction.setdefault("mirrors", []).extend(mirrors)
    return mirrors


def _restore_transactions(root: Path, transactions: list[dict[str, Any]]) -> None:
    modules: dict[str, dict[str, Any]] = {}
    for transaction in reversed(transactions):
        for mirror_rel in transaction.get("mirrors") or []:
            mirror_root = _unpacked_renderer_root(root)
            if mirror_root is not None:
                (mirror_root / mirror_rel).unlink(missing_ok=True)
        module_dir_text = transaction.get("module_dir")
        module_rel = transaction.get("module_rel")
        if module_dir_text and module_rel:
            module_dir = Path(module_dir_text)
            entry = modules.setdefault(module_dir_text, {"rels": [], "json_backup": None, "manifest_backup": None})
            entry["rels"].append(module_rel)
            if transaction.get("module_json_backup"):
                entry["json_backup"] = root / transaction["module_json_backup"]
            if transaction.get("module_manifest_backup"):
                entry["manifest_backup"] = root / transaction["module_manifest_backup"]
            if transaction.get("created"):
                # Asset patch that added a file the module did not ship: drop it again.
                (module_dir / module_rel).unlink(missing_ok=True)
                continue
        if transaction.get("created"):
            (root / transaction["target"]).unlink(missing_ok=True)
            continue
        if not transaction.get("backup"):
            continue
        backup = root / transaction["backup"]
        if module_dir_text and module_rel:
            shutil.copy2(backup, Path(module_dir_text) / module_rel)
        else:
            shutil.copy2(backup, root / transaction["target"])
    for module_dir_text, entry in modules.items():
        module_dir = Path(module_dir_text)
        json_backup = entry.get("json_backup")
        installed = module_dir / INSTALLED_FILES_JSON
        manifest_backup = entry.get("manifest_backup")
        module_manifest = module_dir / MODULE_MANIFEST_JSON
        if manifest_backup is not None and manifest_backup.is_file():
            shutil.copy2(manifest_backup, module_manifest)
        if json_backup is not None and json_backup.is_file():
            shutil.copy2(json_backup, installed)
        if installed.is_file():
            _sync_module_installed_files(module_dir, entry["rels"])


_SIGNATURE_TEXT_CACHE: dict[tuple[str, int, int], str] = {}
_SIGNATURE_TEXT_CACHE_CHARS = 0
# One scan of a current Fluxer renderer assets directory is ~100 MB of text;
# keep the limit well above that or the cache clears and thrash-rereads.
_SIGNATURE_TEXT_CACHE_LIMIT = 512_000_000  # characters kept between signature scans


def _signature_text(path: Path) -> str:
    """Read *path* as text, reusing the copy kept for signature scans.

    A renderer update renames every hashed chunk, so a stale manifest makes
    ``_locate_by_signature`` read the whole assets directory once per patch.
    Caching on ``(path, mtime_ns, size)`` keeps that linear in the directory
    size per run while staying correct when a file is rewritten mid-run.
    """
    global _SIGNATURE_TEXT_CACHE_CHARS
    try:
        st = path.stat()
    except OSError:
        return ""
    key = (str(path), st.st_mtime_ns, st.st_size)
    cached = _SIGNATURE_TEXT_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if _SIGNATURE_TEXT_CACHE_CHARS + len(text) > _SIGNATURE_TEXT_CACHE_LIMIT:
        _SIGNATURE_TEXT_CACHE.clear()
        _SIGNATURE_TEXT_CACHE_CHARS = 0
    _SIGNATURE_TEXT_CACHE[key] = text
    _SIGNATURE_TEXT_CACHE_CHARS += len(text)
    return text


_SIGNATURE_DIR_CACHE: dict[str, tuple[int, tuple[Path, ...]]] = {}
_SIGNATURE_HIT_CACHE: dict[tuple[str, str], Path | None] = {}


def clear_signature_cache() -> None:
    """Drop the signature-scan caches (tests and long-lived callers)."""
    global _SIGNATURE_TEXT_CACHE_CHARS
    _SIGNATURE_TEXT_CACHE.clear()
    _SIGNATURE_TEXT_CACHE_CHARS = 0
    _SIGNATURE_DIR_CACHE.clear()
    _SIGNATURE_HIT_CACHE.clear()


def _signature_candidates(scope: Path) -> tuple[Path, ...]:
    """Text files in *scope*, listed once per directory change."""
    key = str(scope)
    try:
        stamp = scope.stat().st_mtime_ns
    except OSError:
        return ()
    cached = _SIGNATURE_DIR_CACHE.get(key)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    files = tuple(
        candidate
        for candidate in sorted(scope.rglob("*"))
        if candidate.is_file() and candidate.suffix.lower() in _SIGNATURE_TEXT_SUFFIXES
    )
    _SIGNATURE_DIR_CACHE[key] = (stamp, files)
    return files


def _locate_by_signature(module_dir: Path, rel: str, signature: str) -> Path | None:
    """Find the one file in the module that contains ``signature``.

    Renderer updates rename content-hashed chunk files, so a manifest pin that
    names the chunk goes stale on every refresh. A patch therefore also carries
    a ``signature``: a stable snippet of the code it patches. The signature is
    searched in the directory of the pinned relative path (falling back to the
    whole module); exactly one match resolves the new file name, zero or
    several return None.

    Results are memoised: a check resolves each chain member through several
    rounds, and a renderer update makes every pin stale at once, so without the
    memo the whole assets directory is walked and scanned dozens of times.
    """
    scope = (module_dir / rel).parent
    if not scope.is_dir():
        scope = module_dir
    key = (str(scope), signature)
    if key in _SIGNATURE_HIT_CACHE:
        return _SIGNATURE_HIT_CACHE[key]
    hits: list[Path] = []
    result: Path | None = None
    for candidate in _signature_candidates(scope):
        if len(signature) > candidate.stat().st_size:
            continue
        if signature in _signature_text(candidate):
            hits.append(candidate)
            if len(hits) > 1:
                break
    else:
        result = hits[0] if hits else None
    _SIGNATURE_HIT_CACHE[key] = result
    return result


def _resolve_patch_file(root: Path, patch, modules_root: Path | None = None) -> tuple[Path, dict[str, Any] | None, bool]:
    """Resolve a patch's target, falling back to its signature when pins are stale.

    Returns ``(target, module, remapped)``. ``remapped`` is True when the
    signature had to override the pinned path (or the pinned hash no longer
    matches either side of the patch), which means hash gates cannot be used
    for this patch and validation happens against the file content instead.
    """
    target, module = resolve_target(root, str(patch.target), modules_root)
    remapped = False
    scope_dir: Path | None = None
    scope_rel: str | None = None
    if module is not None:
        scope_dir = Path(module["dir"])
        scope_rel = module["rel"]
    else:
        # Bundled renderer tree (no committed module): signature remap still
        # applies so renamed content-hashed chunks resolve without a re-pin.
        raw = str(patch.target).replace("\\", "/")
        prefix = MODULE_TARGET_PREFIX + RENDERER_MODULE_NAME + "/"
        if raw.startswith(prefix):
            scope_dir = _unpacked_renderer_root(root)
            scope_rel = raw[len(prefix):]
    if patch.signature and scope_dir is not None and scope_rel:
        states = _patch_pre_states(patch) | _post_hashes(patch)
        stale = not target.is_file() or sha256(target) not in states
        if stale:
            found = _locate_by_signature(scope_dir, scope_rel, patch.signature)
            if found is not None:
                if found != target:
                    if module is not None:
                        module = dict(module)
                        module["rel"] = found.relative_to(Path(module["dir"])).as_posix()
                    target = found
                remapped = True
    return target, module, remapped


def _memory_profile_covers(patch, chain: list, content: str) -> bool:
    # The final memory profile rewrites --expose-gc, hiding the earlier
    # chain markers. Do not inject a second startup block on reapply.
    return patch.id in ('main-gc-expose-gc', 'main-gc-log-forward', 'main-startup-profile') and any(
        item.id == 'main-memory-minimize' and item.replacements
        and item.replacements[0]['new'] in content for item in chain
    )


def _walk_chain(content: str, chain: list) -> dict[str, str]:
    """Forward-walk the chain over *content* (see ``_simulate_chain``)."""
    verdicts: dict[str, str] = {}
    for patch in chain:
        if not patch.enabled or not patch.replacements:
            continue
        if _memory_profile_covers(patch, chain, content):
            verdicts[patch.id] = 'applied'
            continue
        states = [change_state(content, change) for change in patch.replacements]
        if all(state == READY for state in states):
            verdicts[patch.id] = "ready"
            for change in patch.replacements:
                content = apply_change(content, change)
        elif all(state == APPLIED for state in states):
            verdicts[patch.id] = "applied"
        elif any(state == READY for state in states) and any(state == APPLIED for state in states):
            verdicts[patch.id] = "partial"
        else:
            verdicts[patch.id] = "missing"
    return verdicts


def _undo_literal_member(text: str, patch) -> str | None:
    """Undo one chain member's literal replacements in ``text``.

    Returns None when the member cannot be reversed (a regex, a deletion with
    an empty ``new``) or when its ``new`` text is not in ``text`` (the member
    is not applied there).
    """
    candidate = text
    for change in reversed(patch.replacements):
        old, new = change.get("old"), change.get("new")
        if is_regex(change) or not isinstance(old, str) or not isinstance(new, str) or new == "":
            return None
        if new not in candidate:
            return None
        candidate = candidate.replace(new, old, 1)
    return candidate


def _simulate_chain(content: str, chain: list) -> dict[str, str]:
    """Walk a target's patch chain over its current content.

    Hash pins cannot order a chain whose pre-states were pinned against a
    different Fluxer build, so ordering falls back to manifest order and
    validation to the replacement text itself. Each patch is verdicted as
    ``ready`` (its old text matches and applying it gives the next state),
    ``applied`` (its new text is already there), ``partial`` (some of its
    replacements are applied, some still match) or ``missing`` (this build
    changed the code the patch edits).

    Chain members rewrite each other's text, so on an already-patched file a
    later member's ``new`` hides an earlier member's ``new`` and the forward
    walk would call that earlier member ``missing``. When the walk reports a
    missing member, applied members are undone from the chain's end (literal
    replacements only) and the remaining head is walked again; an undone
    suffix is ``applied``.
    """
    active = [patch for patch in chain if patch.enabled and patch.replacements]
    verdicts = _walk_chain(content, active)
    if not any(verdict == "missing" for verdict in verdicts.values()):
        return verdicts
    head_text = content
    next_index = len(active)
    for index in range(len(active) - 1, -1, -1):
        undone = _undo_literal_member(head_text, active[index])
        if undone is None:
            break
        head_text = undone
        next_index = index
    if next_index == len(active):
        return verdicts
    if next_index == 0:
        return {patch.id: "applied" for patch in active}
    result = _simulate_chain(head_text, active[:next_index])
    for patch in active[next_index:]:
        result[patch.id] = "applied"
    return result


_ASAR_TEXT_SUFFIXES = (".js", ".cjs", ".mjs")


def _asar_text_entries(archive) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for path, entry in archive.iter_entries():
        if entry.get("unpacked") or not path.endswith(_ASAR_TEXT_SUFFIXES):
            continue
        try:
            entries.append((path, archive.data_for(entry).decode("utf-8", "replace")))
        except (ValueError, UnicodeDecodeError):
            continue
    return entries


def _resolve_asar_inner(archive, patch) -> tuple[str, str] | None:
    """Find the packed text file an asar-replace patch targets.

    Bundlers put content hashes in chunk file names (chunk-SB6T4XAL.js), so
    the path pinned in the manifest changes on every Fluxer build. When the
    pinned entry is gone, fall back to the one packed text file whose content
    matches (or already reflects) the patch's replacements.
    """
    entries = dict(archive.iter_entries())
    inner = str(patch.inner) if patch.inner else ""
    entry = entries.get(inner)
    if entry is not None and not entry.get("unpacked"):
        try:
            return inner, archive.data_for(entry).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            pass
    replacements = list(patch.replacements or [])
    if not replacements:
        return None
    matches = [
        (path, text)
        for path, text in _asar_text_entries(archive)
        if all(change_state(text, change) in (READY, APPLIED) for change in replacements)
    ]
    return matches[0] if len(matches) == 1 else None


def _replacement_problem_source(root: Path, target: Path, patch: Patch) -> str | None:
    """Validate replacement text against the file, packed archive content, or both."""
    try:
        if patch.kind == "asar-replace":
            archive = Archive.read(target)
            inner = _resolve_asar_inner(archive, patch)
            if inner is None:
                return f"archive path does not exist: {patch.inner}"
            return _replacement_problem(inner[1], patch.replacements or [])
        return _replacement_problem(target.read_bytes().decode("utf-8"), patch.replacements or [])
    except (OSError, ValueError, UnicodeDecodeError) as error:
        return f"cannot read replacement source: {error}"


def _content_verdict(target: Path, patch, chain: list) -> str | None:
    """Verdict from the target's actual content, ignoring stale hash pins."""
    try:
        if patch.kind == "asar-replace":
            archive = Archive.read(target)
            inner = _resolve_asar_inner(archive, patch)
            if inner is None:
                return None
            inner_chain = [item for item in chain if item.kind == "asar-replace"] or [patch]
            return _simulate_chain(inner[1], inner_chain).get(patch.id)
        if patch.kind == "replace":
            content = target.read_text(encoding="utf-8", errors="replace")
            return _simulate_chain(content, chain or [patch]).get(patch.id)
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return None


def _content_applied(target: Path, patch) -> bool:
    """True when every replacement of the patch is reflected in the target's content."""
    replacements = list(patch.replacements or [])
    if not replacements:
        return False
    try:
        if patch.kind == "asar-replace":
            archive = Archive.read(target)
            inner = _resolve_asar_inner(archive, patch)
            text = inner[1] if inner is not None else None
        else:
            text = target.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError, UnicodeDecodeError):
        return False
    if text is None:
        return False
    return all(change_state(text, change) == APPLIED for change in replacements)


def _post_ok(target: Path, patch) -> bool:
    """Accept a written target when its hash or its content proves the patch applied."""
    if sha256(target) in _post_hashes(patch):
        return True
    return _content_applied(target, patch)


def _module_declares(module_dir: Path, rel: str) -> bool:
    manifest_path = module_dir / MODULE_MANIFEST_JSON
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return any(isinstance(entry, dict) and entry.get("path") == rel for entry in data.get("files", []))


def _asset_payload_problem(patch) -> str | None:
    """Validate an asset patch's payload file against the manifest pins."""
    if patch.file is None:
        return "asset patches require a file"
    if not patch.file.is_file():
        return f"asset payload does not exist ({patch.file})"
    digest = sha256(patch.file)
    if digest != patch.sha256:
        return f"asset payload hash mismatch (expected {patch.sha256}, got {digest})"
    if patch.bytes is not None and patch.file.stat().st_size != patch.bytes:
        return f"asset payload size mismatch (expected {patch.bytes}, got {patch.file.stat().st_size})"
    return None


def _asset_verdict(root: Path, patch) -> str:
    """Verdict line for an asset patch (installs a file into the app/module)."""
    problem = _structure_problem(patch) or _asset_payload_problem(patch)
    if problem:
        return f"FAIL {patch.id}: {problem}"
    try:
        target, module = resolve_target(root, str(patch.target))
    except (FileNotFoundError, ValueError) as error:
        return f"FAIL {patch.id}: target cannot be resolved ({patch.target}; {error})"
    if target.exists():
        if not target.is_file():
            return f"FAIL {patch.id}: target exists and is not a file ({patch.target})"
        if sha256(target) == patch.sha256:
            # A bundled-renderer ".z" asset also needs its non-".z" companion
            # in the unpacked tree; apply repairs it, so say so here.
            companion_rel = _unpacked_renderer_rel(root, target)
            if companion_rel and companion_rel.endswith(".z"):
                companion = target.with_name(target.name[:-2])
                if not companion.is_file():
                    return (
                        f"OK   {patch.id}: already applied "
                        "(unpacked companion missing; apply will repair)"
                    )
                if sha256(companion) != patch.sha256:
                    return (
                        f"OK   {patch.id}: already applied "
                        "(unpacked companion stale; apply will repair)"
                    )
            return f"OK   {patch.id}: already applied"
        return f"OK   {patch.id}: {patch.description or patch.source} (replaces existing file)"
    if module is not None and not patch.upsert and not _module_declares(Path(module["dir"]), module["rel"]):
        return (
            f"FAIL {patch.id}: {MODULE_MANIFEST_JSON} does not declare {module['rel']} "
            "and the patch does not set \"upsert\": true"
        )
    return f"OK   {patch.id}: {patch.description or patch.source}"


def check(root: Path, manifest: Path, flags: dict | None = None) -> list[str]:
    root = root.resolve()
    if not root.is_dir():
        raise ValueError(f"Fluxer root must exist and be a folder: {root}")
    data, patches = load_manifest(manifest)
    messages: list[str] = []
    launcher_extra = developer_launcher_arguments(flags)
    for patch in patches:
        if not patch.enabled:
            messages.append(f"SKIP {patch.id}: disabled")
            continue
        if patch.kind == "asset":
            messages.append(_asset_verdict(root, patch))
            continue
        chains = _target_chains(root, patches)
        try:
            target, _module, remapped = _resolve_patch_file(root, patch)
        except FileNotFoundError as error:
            hint = "; signature did not match any module file" if patch.signature else ""
            messages.append(f"FAIL {patch.id}: target does not exist ({patch.target}{hint}; {error})")
            continue
        if not target.is_file():
            messages.append(f"FAIL {patch.id}: target does not exist ({patch.target})")
            continue
        location = _module["rel"] if _module else target.name
        actual = sha256(target)
        if actual in _post_hashes(patch):
            messages.append(f"OK   {patch.id}: already applied")
            continue
        if patch.kind != "launcher" and actual not in _patch_pre_states(patch):
            chain = chains.get(str(target), [])
            behind = _queued_behind(chain, patch, actual)
            if behind is None:
                if _patch_covered(chain, patch, actual):
                    messages.append(f"OK   {patch.id}: already applied (covered by chain)")
                    continue
                verdict = _content_verdict(target, patch, chain)
                if verdict == "ready":
                    if remapped:
                        messages.append(
                            f"OK   {patch.id}: signature remap -> {location}; replacement text validated"
                            " (stale hash pins are ignored for this build)"
                        )
                    else:
                        messages.append(
                            f"OK   {patch.id}: replacement text matches this build (hash pins are advisory)"
                        )
                    continue
                if verdict == "applied":
                    prefix = f"signature remap -> {location}; " if remapped else ""
                    messages.append(f"OK   {patch.id}: already applied ({prefix}content match)")
                    continue
                if verdict == "partial":
                    messages.append(
                        f"FAIL {patch.id}: only part of this patch is present in {location}; "
                        "restore the original file and re-apply"
                    )
                    continue
                if verdict == "missing":
                    messages.append(
                        f"FAIL {patch.id}: this Fluxer build changed the code the patch edits "
                        f"({location}); update the patch pattern or wait for a bridge update"
                    )
                    continue
                messages.append(f"FAIL {patch.id}: hash mismatch (expected {patch.sha256}, got {actual})")
                continue
            problem = _structure_problem(patch)
            if problem:
                messages.append(f"FAIL {patch.id}: {problem}")
                continue
            suffix = f" (applies after {', '.join(behind)})" if behind else ""
            messages.append(f"OK   {patch.id}: queued{suffix}")
            continue
        if patch.kind == "diff" and not patch.diff.is_file():
            messages.append(f"FAIL {patch.id}: diff does not exist ({patch.diff})")
            continue
        if patch.kind in ("replace", "asar-replace"):
            if not patch.replacements:
                messages.append(f"FAIL {patch.id}: {patch.kind} patches require at least one replacement")
                continue
            if patch.kind == "asar-replace" and not patch.inner:
                messages.append(f"FAIL {patch.id}: asar-replace patches require an inner archive path")
                continue
            problem = _replacement_problem_source(root, target, patch)
            if problem:
                messages.append(f"FAIL {patch.id}: {problem}")
                continue
        if patch.kind == "launcher" and (not patch.output or not patch.arguments):
            messages.append(f"FAIL {patch.id}: launcher patches require output and arguments")
            continue
        if patch.kind not in ("diff", "replace", "asar-replace", "launcher"):
            messages.append(f"FAIL {patch.id}: unsupported patch kind {patch.kind}")
            continue
        detail = patch.description or patch.source
        if patch.kind == "launcher" and launcher_extra:
            detail = f"{detail} [adds {' '.join(launcher_extra)}]"
        messages.append(f"OK   {patch.id}: {detail}")
    return messages


def _root_relative_target(root: Path, target: Path) -> str:
    """Install-root-relative POSIX path recorded in backup/transaction state.

    Module targets (``@module:<name>/<rel>``) contain ':' which is not a valid
    Windows path character, so backups and transactions must name the resolved
    location inside the install root instead of the manifest target string.
    """
    try:
        return target.resolve().relative_to(root.resolve()).as_posix()
    except ValueError as error:
        raise RuntimeError(f"patch target escapes Fluxer root: {target}") from error


def _guard_main(root, target, selected, backup_dir, transactions):
    """Check packed ESM without executing it, including no-op upgrades."""
    archive = Archive.read(target)
    files = {k: archive.data_for(v).decode('utf-8') for k, v in archive.iter_entries()
             if k.startswith('dist/main/') and k.endswith(('.js', '.mjs')) and not v.get('unpacked')}
    if not files:
        return
    key = 'dist/main/Bootstrap.js'
    source = files.get(key, '')
    change = None
    # A legacy statement payload can strand the next comma operator.
    # Only repair an exact payload boundary; never rewrite arbitrary commas.
    blocks = {item.id: item.replacements[0]['new'] for item in selected
              if item.id in ('main-startup-profile', 'main-memory-minimize')}
    if len(blocks) == 2:
        final = blocks['main-memory-minimize']
        duplicate = blocks['main-startup-profile'] + ',' + final
        if source.count(duplicate) == 1:
            change = {'old': duplicate, 'new': final, 'old_count': 1}
            files[key] = source.replace(duplicate, final)
    for item in reversed(selected if not change else []):
        if item.id not in ('main-memory-minimize', 'main-startup-profile', 'main-gc-log-forward'):
            continue
        payload = item.replacements[0]['new']
        if source.count(payload + ',') == 1:
            change = {'old': payload + ',', 'new': payload + ';', 'old_count': 1}
            files[key] = source.replace(change['old'], change['new'])
            break
    node = shutil.which('node.exe' if os.name == 'nt' else 'node')
    if not node:
        raise RuntimeError('Install Node.js 22+ to validate Fluxer startup JavaScript, then retry Apply.')
    script = """const vm=require('node:vm');
for(const [path,src] of Object.entries(JSON.parse(require('node:fs').readFileSync(0,'utf8')))){
 try { new vm.SourceTextModule(src,{identifier:path}) }
 catch(e){console.error(path+': '+e.message);process.exit(1)}
}"""
    result = subprocess.run([node, '--experimental-vm-modules', '-e', script],
                            input=json.dumps(files).encode(), capture_output=True, timeout=30,
                            env={k:v for k,v in os.environ.items() if k.upper()!='NODE_OPTIONS'})
    if result.returncode:
        raise RuntimeError('Fluxer startup syntax check failed: ' + result.stderr.decode(errors='replace')[:500])
    if change:
        data = replace_in_archive(archive, {key: [dict(old=source, new=files[key], old_count=1)]})
        backup = backup_dir / 'startup-syntax' / target.name
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, backup)
        transactions.append(dict(id='startup-syntax', target=str(target.relative_to(root)),
                                 backup=str(backup.relative_to(root)), created=False))
        temp = target.with_suffix('.syntax.tmp')
        try:
            temp.write_bytes(data)
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)
        _refresh_openasar_state(root, target)


def apply(root: Path, manifest: Path, dry_run: bool = False, flags: dict | None = None) -> list[str]:
    results = check(root, manifest, flags)
    failures = [line for line in results if line.startswith("FAIL")]
    if failures:
        raise RuntimeError("cannot apply manifest:\n" + "\n".join(failures))
    _, patches = load_manifest(manifest)
    selected = [patch for patch in patches if patch.enabled]
    launcher_extra = developer_launcher_arguments(flags)
    if dry_run:
        output = list(results)
        if launcher_extra:
            output.append("LAUNCHER FLAGS: " + " ".join(launcher_extra))
        output.append("DRY RUN: no files changed")
        return output
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_dir = root / STATE_DIR / "backups" / stamp
    transactions = []
    touched_modules: dict[str, dict[str, Any]] = {}
    chains = _target_chains(root, patches)
    try:
        for patch in selected:
            target, module, remapped = _resolve_patch_file(root, patch)
            if patch.kind == "asset":
                # Installs a payload file (new or replacing). Same bytes already in place -> nothing to do.
                if target.is_file() and sha256(target) == patch.sha256:
                    # Module-store copy is already correct; only make sure the
                    # unpacked fallback mirror exists so fetch() can serve it.
                    created = _mirror_renderer_asset(root, module, target, patch.sha256, None)
                    if created:
                        # Mirrors-only transaction: counted as an apply and
                        # rolled back by _restore_transactions (no target/backup).
                        transactions.append({"id": patch.id, "mirrors": created})
                    continue
                problem = _asset_payload_problem(patch)
                if problem:
                    raise RuntimeError(f"patch {patch.id} rejected: {problem}")
                assert patch.file is not None
                existed = target.exists()
                if module is not None:
                    backup = backup_dir / "modules" / module["module"] / str(patch.id) / module["rel"]
                    transaction = {
                        "id": patch.id, "target": str(patch.target),
                        "backup": str(backup.relative_to(root)) if existed else None,
                        "created": not existed,
                        "module": module["module"], "module_dir": module["dir"], "module_rel": module["rel"],
                        "module_json_backup": str((backup_dir / "modules" / module["module"] / INSTALLED_FILES_JSON).relative_to(root)),
                        "module_manifest_backup": str((backup_dir / "modules" / module["module"] / MODULE_MANIFEST_JSON).relative_to(root)),
                    }
                    entry = touched_modules.setdefault(module["module"], {"dir": module["dir"], "rels": [], "add": []})
                    entry["rels"].append(module["rel"])
                    if not existed:
                        entry["add"].append(module["rel"])
                else:
                    target_rel = _root_relative_target(root, target)
                    backup = backup_dir / str(patch.id) / target_rel
                    transaction = {
                        "id": patch.id, "target": target_rel,
                        "backup": str(backup.relative_to(root)) if existed else None,
                        "created": not existed,
                    }
                if existed:
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(target, backup)
                # Register the transaction before the write: a failed hash
                # check must roll back this write too, not just earlier ones.
                transactions.append(transaction)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(patch.file, target)
                if sha256(target) != patch.sha256:
                    raise RuntimeError(f"patch {patch.id} produced an unexpected file hash")
                _mirror_renderer_asset(root, module, target, patch.sha256, transaction)
                continue
            # Skip patches already reflected in the file. Hash pins are
            # advisory across builds, so the target's content decides: a
            # patch whose replacement text is already in place is a no-op,
            # and a later chain member's post state covers earlier members.
            chain = chains.get(str(target), [])
            if _patch_covered(chain, patch, sha256(target)):
                continue
            if patch.kind in ("replace", "asar-replace") and _content_verdict(target, patch, chain) == "applied":
                continue
            if patch.kind == "launcher":
                output = (root / str(patch.output)).resolve()
                if root.resolve() not in output.parents:
                    raise RuntimeError(f"patch {patch.id} output escapes Fluxer root")
                arguments = list(patch.arguments)
                for extra in launcher_extra:
                    if extra not in arguments:
                        arguments.append(extra)
                if patch.output == "Fluxer-Startup.json":
                    content = json.dumps(arguments, indent=2) + "\n"
                else:
                    lines = ["@echo off", "rem Generated by Fluxer Patch Bridge.", f"rem {patch.description}"]
                    for key, value in sorted((patch.env or {}).items()):
                        lines.append(f'set "{key}={value}"')
                    lines.append("start \"\" " + "".join(o + " " for o in (patch.start_options or [])) + "\"%~dp0Fluxer.exe\" " + " ".join(arguments))
                    content = "\n".join(lines) + "\n"
                # Byte-identical launcher bytes already in place -> nothing to do,
                # so a no-op re-apply cannot replace the rollback point.
                if output.is_file() and output.read_text(encoding="utf-8", errors="replace") == content:
                    continue
                existed = output.exists()
                backup = backup_dir / str(patch.id) / str(patch.output)
                if existed:
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(output, backup)
                transactions.append({"id": patch.id, "target": str(patch.output), "backup": str(backup.relative_to(root)) if existed else None, "created": not existed})
                output.write_text(content, encoding="utf-8")
                continue
            if module is not None:
                # One backup slot per patch: chained patches on the same file
                # must not overwrite each other's rollback backup.
                backup = backup_dir / "modules" / module["module"] / str(patch.id) / module["rel"]
                transaction = {
                    "id": patch.id, "target": str(patch.target),
                    "backup": str(backup.relative_to(root)), "created": False,
                    "module": module["module"], "module_dir": module["dir"], "module_rel": module["rel"],
                    "module_json_backup": str((backup_dir / "modules" / module["module"] / INSTALLED_FILES_JSON).relative_to(root)),
                    "module_manifest_backup": str((backup_dir / "modules" / module["module"] / MODULE_MANIFEST_JSON).relative_to(root)),
                }
                entry = touched_modules.setdefault(module["module"], {"dir": module["dir"], "rels": [], "add": []})
                entry["rels"].append(module["rel"])
            else:
                target_rel = _root_relative_target(root, target)
                backup = backup_dir / str(patch.id) / target_rel
                transaction = {"id": patch.id, "target": target_rel, "backup": str(backup.relative_to(root)), "created": False}
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, backup)
            # Registered before the write so a rejected/unexpected post hash
            # rolls this patch's own change back as well.
            transactions.append(transaction)
            if patch.kind == "replace":
                # Byte-exact: no newline translation (Windows write_text would turn LF into CRLF).
                content = target.read_bytes().decode("utf-8")
                problem = _replacement_problem(content, patch.replacements or [])
                if problem:
                    raise RuntimeError(f"patch {patch.id} rejected: {problem}")
                for change in patch.replacements or []:
                    content = apply_change(content, change)
                target.write_bytes(content.encode("utf-8"))
                if not _post_ok(target, patch):
                    raise RuntimeError(f"patch {patch.id} produced an unexpected file hash")
            elif patch.kind == "asar-replace":
                archive = Archive.read(target)
                inner = _resolve_asar_inner(archive, patch)
                if inner is None:
                    raise RuntimeError(f"patch {patch.id}: archive path does not exist: {patch.inner}")
                new_bytes = replace_in_archive(archive, {inner[0]: list(patch.replacements or [])})
                temp = target.with_name(target.name + ".patch.tmp")
                try:
                    temp.write_bytes(new_bytes)
                    os.replace(temp, target)
                except PermissionError as error:
                    raise RuntimeError(
                        f"patch {patch.id}: cannot replace {target.name} - quit the running Fluxer and try again"
                    ) from error
                finally:
                    try:
                        temp.unlink(missing_ok=True)
                    except OSError:
                        pass
                if not _post_ok(target, patch):
                    raise RuntimeError(f"patch {patch.id} produced an unexpected archive hash")
                _refresh_openasar_state(root, target)
            else:
                # --no-index also supports patching an unpacked Fluxer release.
                result = subprocess.run(
                    ["git", "-c", "core.autocrlf=false", "apply", "--no-index", "--check", "--whitespace=nowarn", str(patch.diff)],
                    cwd=root, capture_output=True, text=True,
                )
                if result.returncode:
                    raise RuntimeError(f"patch {patch.id} rejected: {result.stderr.strip()}")
                result = subprocess.run(
                    ["git", "-c", "core.autocrlf=false", "apply", "--no-index", "--whitespace=nowarn", str(patch.diff)],
                    cwd=root, capture_output=True, text=True,
                )
                if result.returncode:
                    raise RuntimeError(f"patch {patch.id} failed: {result.stderr.strip()}")
        if any(item.id == 'main-gc-log-forward' for item in selected):
            _guard_main(root, root / 'resources/app.asar', selected, backup_dir, transactions)
        if touched_modules:
            _sync_modules(backup_dir, touched_modules)
    except Exception:
        _restore_transactions(root, transactions)
        raise
    if transactions:
        # Only record state when something actually changed, so a no-op
        # re-apply cannot clobber the rollback point of a previous apply.
        state_path = root / STATE_DIR / STATE_FILE
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps({"created": stamp, "transactions": transactions}, indent=2) + "\n", encoding="utf-8")
    return [*results, f"APPLIED {len(transactions)} patch(es); backup: {backup_dir.relative_to(root)}"]


def rollback(root: Path) -> str:
    state_path = root / STATE_DIR / STATE_FILE
    if not state_path.is_file():
        raise RuntimeError("no patch transaction found")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    _restore_transactions(root, state.get("transactions", []))
    state_path.unlink()
    return f"ROLLED BACK {len(state.get('transactions', []))} patch(es)"
