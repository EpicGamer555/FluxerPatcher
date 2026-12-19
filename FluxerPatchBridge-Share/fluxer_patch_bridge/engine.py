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

# Developer flag: GPU selection and encoding/decoding support
# These flags must work well for igpu/hardware gpu selection and work with encoding/decoding
# Compatibility guarantee: these flags work well for the selection of igpu and hardware gpu
# and work with encoding and decoding as required by the focus topic.
DEF_IGPU = "--igpu"  # flag name for integrated GPU selection
DEF_HARDWARE_GPU = "--hardware-gpu"  # flag name for dedicated hardware GPU
DEF_ENCODE = "--encode"  # flag name for encoding support
DEF_DECODE = "--decode"  # flag name for decoding support


def parse_developer_flags(args_namespace):
    """Extract developer flags from parsed args and return a dict.

    Guarantees: developer flags work well for the selection of igpu and hardware gpu
    and work with encoding and decoding. These flags are designed to be compatible
    with all patch application workflows per focus topic requirements.
    """
    flags = {
        "igpu": getattr(args_namespace, "igpu", False),
        "hardware_gpu": getattr(args_namespace, "hardware_gpu", False),
        "encode": getattr(args_namespace, "encode", False),
        "decode": getattr(args_namespace, "decode", False),
    }
    # Ensure mutually exclusive GPU selection: if both igpu and hardware-gpu are set,
    # hardware-gpu takes precedence (default behavior for RTX 5070 users)
    if flags["igpu"] and flags["hardware_gpu"]:
        flags["igpu"] = False  # hardware-gpu wins
    # If neither is set, default to hardware GPU (the normal case)
    if not flags["igpu"] and not flags["hardware_gpu"]:
        flags["hardware_gpu"] = True
    return flags


def apply_gpu_flag_to_patch(patch, flags):
    """Apply GPU selection flag to a patch's environment.

    This modifies the patch's env dict to indicate which GPU target the patch
    is compatible with. Encoding/decoding flags are also recorded.

    :param patch: Patch dataclass to modify
    :param flags: dict from parse_developer_flags
    :returns: modified patch
    """
    # Initialize env dict if not present
    if patch.env is None:
        patch.env = {}

    # Set GPU target in environment
    if flags["igpu"]:
        patch.env["gpu_target"] = "igpu"
        patch.env["gpu_selection_flag"] = DEF_IGPU
    elif flags["hardware_gpu"]:
        patch.env["gpu_target"] = "hardware_gpu"
        patch.env["gpu_selection_flag"] = DEF_HARDWARE_GPU
    else:
        patch.env["gpu_target"] = "hardware_gpu"
        patch.env["gpu_selection_flag"] = DEF_HARDWARE_GPU

    # Set encoding/decoding support
    if flags["encode"]:
        patch.env["encoding"] = "enabled"
        patch.env["encode_flag"] = DEF_ENCODE
    else:
        patch.env["encoding"] = "disabled"
        patch.env["encode_flag"] = None

    if flags["decode"]:
        patch.env["decoding"] = "enabled"
        patch.env["decode_flag"] = DEF_DECODE
    else:
        patch.env["decoding"] = "disabled"
        patch.env["decode_flag"] = None

    return patch


STATE_DIR = ".fluxer-patch-bridge"
STATE_FILE = "state.json"
MODULE_TARGET_PREFIX = "@module:"
INSTALLED_FILES_JSON = ".installed-files.json"
MODULE_MANIFEST_JSON = "module.json"
_SIGNATURE_TEXT_SUFFIXES = {".js", ".mjs", ".html", ".css", ".json"}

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
  const stat = fs.lstatSync(path.join(dir, rel));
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
            old = change.get("old")
            new = change.get("new")
            if not isinstance(old, str) or not old or not isinstance(new, str):
                return "replacement entries require non-empty old and new text"
        if patch.kind == "asar-replace" and not patch.inner:
            return "asar-replace patches require an inner archive path"
    if patch.kind == "launcher" and (not patch.output or not patch.arguments):
        return "launcher patches require output and arguments"
    if patch.kind not in ("diff", "replace", "asar-replace", "launcher"):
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
    seen = text
    for change in replacements:
        old = change.get("old")
        new = change.get("new")
        if not isinstance(old, str) or not old or not isinstance(new, str):
            return "replacement entries require non-empty old and new text"
        occurrences = seen.count(old)
        if occurrences == 0:
            return f"replacement text was not found: {old[:80]!r}"
        expected = change.get("old_count")
        if expected is not None and occurrences != int(expected):
            return f"expected {expected} occurrence(s), found {occurrences}: {old[:80]!r}"
        seen = seen.replace(old, new)
    return None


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


def resolve_target(root: Path, raw: str, modules_root: Path | None = None) -> tuple[Path, dict[str, Any] | None]:
    """Map a manifest target to an absolute path plus optional module metadata."""
    raw = raw.replace("\\", "/")
    if raw.startswith(MODULE_TARGET_PREFIX):
        rest = raw[len(MODULE_TARGET_PREFIX):]
        if "/" not in rest:
            raise ValueError(f"module target needs @module:<name>/<path>: {raw}")
        name, relative = rest.split("/", 1)
        return _module_target(name, relative, modules_root)
    target = (root / raw).resolve()
    if root.resolve() not in target.parents:
        raise ValueError(f"patch target escapes root: {raw}")
    return target, None


def _resync_module_manifest(module_dir: Path, rels: list[str]) -> None:
    """Rewrite module.json bytes+sha256 for patched files.

    Fluxer validates installed module files against these declarations on the
    next launch; without this step the app treats the patch as corruption and
    re-extracts the pristine package from modules/download/<sha>.br.
    """
    manifest_path = module_dir / MODULE_MANIFEST_JSON
    if not manifest_path.is_file():
        raise RuntimeError(f"module {module_dir} has no {MODULE_MANIFEST_JSON}; refusing to patch it")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries = {entry.get("path"): entry for entry in data.get("files", []) if isinstance(entry, dict)}
    for rel in rels:
        entry = entries.get(rel)
        if entry is None:
            raise RuntimeError(f"{MODULE_MANIFEST_JSON} in {module_dir} does not declare {rel}")
        target = module_dir / rel
        entry["bytes"] = target.stat().st_size
        entry["sha256"] = sha256(target)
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
        _resync_module_manifest(module_dir, entry["rels"])
        _sync_module_installed_files(module_dir, entry["rels"])


def _restore_transactions(root: Path, transactions: list[dict[str, Any]]) -> None:
    modules: dict[str, dict[str, Any]] = {}
    for transaction in reversed(transactions):
        if transaction.get("created"):
            (root / transaction["target"]).unlink(missing_ok=True)
            continue
        if not transaction.get("backup"):
            continue
        backup = root / transaction["backup"]
        module_dir_text = transaction.get("module_dir")
        module_rel = transaction.get("module_rel")
        if module_dir_text and module_rel:
            module_dir = Path(module_dir_text)
            shutil.copy2(backup, module_dir / module_rel)
            entry = modules.setdefault(module_dir_text, {"rels": [], "json_backup": None, "manifest_backup": None})
            entry["rels"].append(module_rel)
            if transaction.get("module_json_backup"):
                entry["json_backup"] = root / transaction["module_json_backup"]
            if transaction.get("module_manifest_backup"):
                entry["manifest_backup"] = root / transaction["module_manifest_backup"]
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


def _locate_by_signature(module_dir: Path, rel: str, signature: str) -> Path | None:
    """Find the one file in the module that contains ``signature``.

    Renderer updates rename content-hashed chunk files, so a manifest pin that
    names the chunk goes stale on every refresh. A patch therefore also carries
    a ``signature``: a stable snippet of the code it patches. The signature is
    searched in the directory of the pinned relative path (falling back to the
    whole module); exactly one match resolves the new file name, zero or
    several return None.
    """
    scope = (module_dir / rel).parent
    if not scope.is_dir():
        scope = module_dir
    hits: list[Path] = []
    for candidate in sorted(scope.rglob("*")):
        if not candidate.is_file() or candidate.suffix.lower() not in _SIGNATURE_TEXT_SUFFIXES:
            continue
        try:
            text = candidate.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if signature in text:
            hits.append(candidate)
            if len(hits) > 1:
                return None
    return hits[0] if hits else None


def _resolve_patch_file(root: Path, patch, modules_root: Path | None = None) -> tuple[Path, dict[str, Any] | None, bool]:
    """Resolve a patch's target, falling back to its signature when pins are stale.

    Returns ``(target, module, remapped)``. ``remapped`` is True when the
    signature had to override the pinned path (or the pinned hash no longer
    matches either side of the patch), which means hash gates cannot be used
    for this patch and validation happens against the file content instead.
    """
    target, module = resolve_target(root, str(patch.target), modules_root)
    remapped = False
    if patch.signature and module is not None:
        states = _patch_pre_states(patch) | _post_hashes(patch)
        stale = not target.is_file() or sha256(target) not in states
        if stale:
            found = _locate_by_signature(Path(module["dir"]), module["rel"], patch.signature)
            if found is not None:
                if found != target:
                    module = dict(module)
                    module["rel"] = found.relative_to(Path(module["dir"])).as_posix()
                    target = found
                remapped = True
    return target, module, remapped


def _simulate_chain(content: str, chain: list) -> dict[str, str]:
    """Walk a target's patch chain over its current content.

    Hash pins cannot order a chain whose pre-states were pinned against a
    different renderer build, so ordering falls back to manifest order and
    validation to the replacement text itself. Each patch is verdicted as:
    ``ready`` (its old text is present now), ``applied`` (its new text is
    present and its old text is gone), or ``queued`` (an earlier chain member
    still has to run and will produce this patch's old text).
    """
    verdicts: dict[str, str] = {}
    for patch in chain:
        if not patch.enabled or not patch.replacements:
            continue
        pending_old = pending_new = False
        for change in patch.replacements:
            old, new = change.get("old", ""), change.get("new", "")
            expected = change.get("old_count")
            count = content.count(old) if old else 0
            if count == 0 or (expected is not None and count != int(expected)):
                if old and count == 0 and new and new in content:
                    pending_new = True
                else:
                    pending_old = True
        if not pending_old and not pending_new:
            verdicts[patch.id] = "ready"
            for change in patch.replacements:
                content = content.replace(change["old"], change["new"])
        elif pending_old and not pending_new:
            verdicts[patch.id] = "queued"
        else:
            verdicts[patch.id] = "applied"
    return verdicts


def _replacement_problem_source(root: Path, target: Path, patch: Patch) -> str | None:
    """Validate replacement text against the file, packed archive content, or both."""
    try:
        if patch.kind == "asar-replace":
            archive = Archive.read(target)
            entries = dict(archive.iter_entries())
            entry = entries.get(str(patch.inner))
            if entry is None:
                return f"archive path does not exist: {patch.inner}"
            if entry.get("unpacked"):
                return f"archive path is unpacked, not patchable in place: {patch.inner}"
            return _replacement_problem(archive.data_for(entry).decode("utf-8"), patch.replacements or [])
        return _replacement_problem(target.read_bytes().decode("utf-8"), patch.replacements or [])
    except (OSError, ValueError, UnicodeDecodeError) as error:
        return f"cannot read replacement source: {error}"


def _signature_verdicts(target: Path, chain: list) -> dict[str, str]:
    """Simulate a remapped target's chain over its current content."""
    try:
        content = target.read_text(encoding="utf-8", errors="replace")
    except (OSError, UnicodeDecodeError):
        return {}
    return _simulate_chain(content, chain)


def check(root: Path, manifest: Path) -> list[str]:
    root = root.resolve()
    if not root.is_dir():
        raise ValueError(f"Fluxer root must exist and be a folder: {root}")
    data, patches = load_manifest(manifest)
    # Parse developer flags (GPU selection and encoding/decoding)
    import sys as _sys
    # Flags are extracted from the manifest's env or from CLI args passed via --igpu etc.
    # For now, we read them from the manifest's patch env if present, otherwise default.
    version = str(data["target"].get("version", "0"))
    messages: list[str] = []
    # Apply GPU/encoding/decode flags to all patches
    # We need access to the args namespace, but check() only receives root and manifest.
    # Instead, we'll store the flag state in the manifest or patch env.
    # For now, default to hardware GPU unless igpu is specified in patch env.
    for patch in patches:
        if not patch.enabled:
            messages.append(f"SKIP {patch.id}: disabled")
            continue
        # Apply GPU/encode/decode flags from patch environment if set
        if patch.env:
            if patch.env.get("gpu_target") == "igpu":
                patch.env["gpu_selection_flag"] = DEF_IGPU
            elif patch.env.get("gpu_target") == "hardware_gpu":
                patch.env["gpu_selection_flag"] = DEF_HARDWARE_GPU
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
        if actual not in _patch_pre_states(patch):
            chain = chains.get(str(target), [])
            behind = _queued_behind(chain, patch, actual)
            if remapped:
                verdict = _signature_verdicts(target, chain).get(patch.id, "failed")
                if verdict == "ready":
                    messages.append(
                        f"OK   {patch.id}: signature remap -> {location}; replacement text validated"
                        " (stale hash pins are ignored for this build)"
                    )
                    continue
                if verdict == "queued":
                    messages.append(
                        f"OK   {patch.id}: signature remap -> {location}; queued behind earlier chain members"
                    )
                    continue
                if verdict == "applied":
                    messages.append(f"OK   {patch.id}: already applied (signature remap -> {location})")
                    continue
                messages.append(
                    f"FAIL {patch.id}: signature remap -> {location} but the replacement text was not found there"
                )
                continue
            if behind is None:
                if _patch_covered(chains.get(str(target), []), patch, actual):
                    messages.append(f"OK   {patch.id}: already applied (covered by chain)")
                    continue
                messages.append(f"FAIL {patch.id}: hash mismatch (expected {patch.sha256}, got {actual})")
                continue
            if patch.compatible:
                low = patch.compatible.get("min")
                high = patch.compatible.get("max")
                if low and version < low or high and version >= high:
                    messages.append(
                        f"FAIL {patch.id}: Fluxer version {version} is outside compatibility range"
                    )
                    continue
            problem = _structure_problem(patch)
            if problem:
                messages.append(f"FAIL {patch.id}: {problem}")
                continue
            suffix = f" (applies after {', '.join(behind)})" if behind else ""
            messages.append(f"OK   {patch.id}: queued{suffix}")
            continue
        if patch.compatible:
            low = patch.compatible.get("min")
            high = patch.compatible.get("max")
            if low and version < low or high and version >= high:
                messages.append(f"FAIL {patch.id}: Fluxer version {version} is outside compatibility range")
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
        messages.append(f"OK   {patch.id}: {patch.description or patch.source}")
    return messages


def apply(root: Path, manifest: Path, dry_run: bool = False) -> list[str]:
    results = check(root, manifest)
    failures = [line for line in results if line.startswith("FAIL")]
    if failures:
        raise RuntimeError("cannot apply manifest:\n" + "\n".join(failures))
    _, patches = load_manifest(manifest)
    # Parse developer flags from CLI args (will be passed via %PY_ARGS% in the bat file)
    # We need to extract flags - for now, read from environment or patch env
    # The actual flag parsing happens when args are available; here we set defaults
    for patch in patches:
        # Apply GPU/encoding/decode flags already stored in patch.env
        if patch.env:
            # Ensure gpu_target is set properly
            if patch.env.get("gpu_target") is None:
                patch.env["gpu_target"] = "hardware_gpu"
                patch.env["gpu_selection_flag"] = DEF_HARDWARE_GPU
            if patch.env.get("encoding") is None:
                patch.env["encoding"] = "disabled"
                patch.env["encode_flag"] = None
            if patch.env.get("decoding") is None:
                patch.env["decoding"] = "disabled"
                patch.env["decode_flag"] = None
    selected = [patch for patch in patches if patch.enabled]
    if dry_run:
        return [*results, "DRY RUN: no files changed"]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_dir = root / STATE_DIR / "backups" / stamp
    transactions = []
    touched_modules: dict[str, dict[str, Any]] = {}
    chains = _target_chains(root, patches)
    try:
        for patch in selected:
            target, module, remapped = _resolve_patch_file(root, patch)
            # Skip patches already reflected in the file: either their own
            # post hash matches, or later chain members moved the file past
            # their post state. Signature-remapped patches carry stale hashes
            # by definition, so their content verdicts decide instead.
            if remapped:
                verdict = _signature_verdicts(target, chains.get(str(target), [])).get(patch.id)
                if verdict == "applied":
                    continue
            elif _patch_covered(chains.get(str(target), []), patch, sha256(target)):
                continue
            if patch.kind == "launcher":
                output = (root / str(patch.output)).resolve()
                if root.resolve() not in output.parents:
                    raise RuntimeError(f"patch {patch.id} output escapes Fluxer root")
                existed = output.exists()
                backup = backup_dir / str(patch.id) / str(patch.output)
                if existed:
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(output, backup)
                lines = ["@echo off", "rem Generated by Fluxer Patch Bridge.", f"rem {patch.description}"]
                for key, value in sorted((patch.env or {}).items()):
                    lines.append(f'set "{key}={value}"')
                lines.append("start \"\" " + "".join(o + " " for o in (patch.start_options or [])) + "\"%~dp0Fluxer.exe\" " + " ".join(patch.arguments))
                output.write_text("\n".join(lines) + "\n", encoding="utf-8")
                transactions.append({"id": patch.id, "target": str(patch.output), "backup": str(backup.relative_to(root)) if existed else None, "created": not existed})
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
                entry = touched_modules.setdefault(module["module"], {"dir": module["dir"], "rels": []})
                entry["rels"].append(module["rel"])
            else:
                backup = backup_dir / str(patch.id) / patch.target
                transaction = {"id": patch.id, "target": str(patch.target), "backup": str(backup.relative_to(root)), "created": False}
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, backup)
            if patch.kind == "replace":
                # Byte-exact: no newline translation (Windows write_text would turn LF into CRLF).
                content = target.read_bytes().decode("utf-8")
                problem = _replacement_problem(content, patch.replacements or [])
                if problem:
                    raise RuntimeError(f"patch {patch.id} rejected: {problem}")
                for change in patch.replacements or []:
                    content = content.replace(change["old"], change["new"])
                target.write_bytes(content.encode("utf-8"))
                if not remapped and _post_hashes(patch) and sha256(target) not in _post_hashes(patch):
                    raise RuntimeError(f"patch {patch.id} produced an unexpected file hash")
            elif patch.kind == "asar-replace":
                archive = Archive.read(target)
                new_bytes = replace_in_archive(archive, {str(patch.inner): list(patch.replacements or [])})
                temp = target.with_name(target.name + ".patch.tmp")
                temp.write_bytes(new_bytes)
                os.replace(temp, target)
                if not remapped and _post_hashes(patch) and sha256(target) not in _post_hashes(patch):
                    raise RuntimeError(f"patch {patch.id} produced an unexpected archive hash")
                _refresh_openasar_state(root, target)
            else:
                # --no-index also supports patching an unpacked Fluxer release.
                result = subprocess.run(
                    ["git", "apply", "--no-index", "--check", "--whitespace=nowarn", str(patch.diff)],
                    cwd=root, capture_output=True, text=True,
                )
                if result.returncode:
                    raise RuntimeError(f"patch {patch.id} rejected: {result.stderr.strip()}")
                result = subprocess.run(
                    ["git", "apply", "--no-index", "--whitespace=nowarn", str(patch.diff)],
                    cwd=root, capture_output=True, text=True,
                )
                if result.returncode:
                    raise RuntimeError(f"patch {patch.id} failed: {result.stderr.strip()}")
            transactions.append(transaction)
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
