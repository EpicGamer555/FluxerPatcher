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


STATE_DIR = ".fluxer-patch-bridge"
STATE_FILE = "state.json"
MODULE_TARGET_PREFIX = "@module:"
INSTALLED_FILES_JSON = ".installed-files.json"
MODULE_MANIFEST_JSON = "module.json"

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


def check(root: Path, manifest: Path) -> list[str]:
    root = root.resolve()
    if not root.is_dir():
        raise ValueError(f"Fluxer root must exist and be a folder: {root}")
    data, patches = load_manifest(manifest)
    version = str(data["target"].get("version", "0"))
    messages: list[str] = []
    for patch in patches:
        if not patch.enabled:
            messages.append(f"SKIP {patch.id}: disabled")
            continue
        try:
            target, _module = resolve_target(root, str(patch.target))
        except FileNotFoundError as error:
            messages.append(f"FAIL {patch.id}: target does not exist ({patch.target}; {error})")
            continue
        if not target.is_file():
            messages.append(f"FAIL {patch.id}: target does not exist ({patch.target})")
            continue
        actual = sha256(target)
        if actual in _post_hashes(patch):
            messages.append(f"OK   {patch.id}: already applied")
            continue
        if actual not in {patch.sha256, *(patch.sha256_alt or [])}:
            messages.append(f"FAIL {patch.id}: hash mismatch (expected {patch.sha256}, got {actual})")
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
    selected = [patch for patch in patches if patch.enabled]
    if dry_run:
        return [*results, "DRY RUN: no files changed"]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_dir = root / STATE_DIR / "backups" / stamp
    transactions = []
    touched_modules: dict[str, dict[str, Any]] = {}
    try:
        for patch in selected:
            target, module = resolve_target(root, str(patch.target))
            if sha256(target) in _post_hashes(patch):
                continue
            if patch.kind == "launcher":
                output = (root / str(patch.output)).resolve()
                if root.resolve() not in output.parents:
                    raise RuntimeError(f"patch {patch.id} output escapes Fluxer root")
                existed = output.exists()
                backup = backup_dir / str(patch.output)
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
                backup = backup_dir / "modules" / module["module"] / module["rel"]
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
                backup = backup_dir / patch.target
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
                if _post_hashes(patch) and sha256(target) not in _post_hashes(patch):
                    raise RuntimeError(f"patch {patch.id} produced an unexpected file hash")
            elif patch.kind == "asar-replace":
                archive = Archive.read(target)
                new_bytes = replace_in_archive(archive, {str(patch.inner): list(patch.replacements or [])})
                temp = target.with_name(target.name + ".patch.tmp")
                temp.write_bytes(new_bytes)
                os.replace(temp, target)
                if _post_hashes(patch) and sha256(target) not in _post_hashes(patch):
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
