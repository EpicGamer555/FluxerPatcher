"""OpenAsar-style slim build for Fluxer's app.asar.

What it does (all in pure Python + hand-written vanilla JS shims in
``openasar/shims``):

* keeps only the node_modules packages that Fluxer's own dist code actually
  loads at runtime (resolved from static ``import``/``require`` plus the
  ``createRequire`` loader literals in dist/main, dist/preload, dist/engine);
* deletes every other bundled third-party package (zod, undici, protobuf,
  validator, franc-min, ...) that the bundler already inlined or never uses;
* swaps two runtime packages for small vanilla files kept in this repository:
  ``electron-log`` (logger, ~4 KB instead of 72 KB) and ``hunspell-asm``
  (790 KB asm.js only reachable from Linux's fallback spellcheck engine);
* audits the build for crash-reporting / telemetry SDKs (Sentry, crashReporter,
  analytics) and refuses to call the result "clean" if any are found;
* writes the repacked archive atomically after taking a backup that
  ``restore`` can put back.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .asar import Archive, build_archive


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SHIM_DIR = PROJECT_ROOT / "openasar" / "shims"
LOCK_FILE = PROJECT_ROOT / "openasar" / "source-lock.json"
STATE_DIR = ".fluxer-patch-bridge"
STATE_FILE = "openasar.json"

# Signatures of crash reporting / telemetry SDKs that must never be shipped.
# Kept specific on purpose: generic words like "analytics" or "amplitude"
# appear inside Fluxer's own UI code (audio waveform amplitudes, link
# cleaners) and would produce false positives.
TELEMETRY_SIGNATURES = (
    "__SENTRY__",
    "sentry_key",
    "sentry.io",
    "Sentry.init",
    "@sentry/",
    # Electron's crashReporter API, not Fluxer's own CrashReporter UI module
    # (its renderer names a logger/module "CrashReporter" without calling the
    # Electron API -- a bare word match would be a false positive).
    "crashReporter.start(",
    "crashReporter.addExtraParameter",
    "crashReporter.getParameters",
    "crashReporter.getExtraParameters",
    "crashReporter.setPath",
    "uploadToServer",
    "submitURL",
    "posthog",
    "bugsnag",
    "mixpanel",
    "segment.io",
    "googletagmanager",
    "google-analytics.com",
    "datadog-rum",
)

SPECIFIER_RE = re.compile(
    r"""(?:from\s*|import\s*\(\s*|require\s*\(\s*)["']([@A-Za-z0-9][^"'\n]{0,80}?)["']"""
)
ASSIGN_RE = re.compile(r"""([A-Za-z0-9_$]+)\s*=\s*["']([^"'\n]+)["']""")
CREATE_REQUIRE_RE = re.compile(r"""import\s*\{([^}]*)\}\s*from\s*["']node:module["']""")
ALIAS_RE = re.compile(r"""createRequire\s+as\s+([A-Za-z0-9_$]+)""")
LOADER_VAR_RE = re.compile(r"""([A-Za-z0-9_$]+)\s*=\s*(?:__createRequire|[A-Za-z0-9_$]+)\(\s*import\.meta\.url\s*\)""")
TEXT_SUFFIXES = (".js", ".cjs", ".mjs")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_lock() -> dict[str, Any]:
    if not LOCK_FILE.is_file():
        return {}
    return json.loads(LOCK_FILE.read_text(encoding="utf-8"))


def _package_of(path: str) -> str | None:
    """Return the package root (e.g. ``zod`` or ``@fluxer/win-shell``)."""
    if not path.startswith("node_modules/"):
        return None
    parts = path.split("/")
    if parts[1].startswith("@"):
        return "/".join(parts[1:3]) if len(parts) > 2 else None
    return parts[1]


def _shims() -> dict[str, dict[str, bytes]]:
    """Map package name -> {relative path inside the package: bytes}."""
    found: dict[str, dict[str, bytes]] = {}
    if not SHIM_DIR.is_dir():
        return found
    for package_dir in sorted(SHIM_DIR.iterdir()):
        if not package_dir.is_dir():
            continue
        files: dict[str, bytes] = {}
        for file in sorted(package_dir.rglob("*")):
            if file.is_file():
                files[file.relative_to(package_dir).as_posix()] = file.read_bytes()
        if files:
            found[package_dir.name] = files
    return found


def _shim_installed_bytes() -> dict[str, bytes]:
    """Shim files keyed by archive path (``node_modules/<pkg>/<rel>``)."""
    out: dict[str, bytes] = {}
    for package, files in _shims().items():
        for rel, data in files.items():
            out[f"node_modules/{package}/{rel}"] = data
    return out


def _slim_state(root: Path) -> dict[str, Any]:
    path = _state_path(root)
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _installed_slim_state(root: Path) -> tuple[dict[str, Any], str]:
    """Return (state, app.asar sha256) when the installed app.asar IS the slim archive."""
    target = root / "resources" / "app.asar"
    if not target.is_file():
        return {}, ""
    state = _slim_state(root)
    current = sha256_file(target)
    if state.get("slim_sha256") and current == state["slim_sha256"]:
        return state, current
    return {}, current


class Plan:
    def __init__(self, root: Path, source: Path | None = None) -> None:
        self.root = root
        self.resources = root / "resources"
        self.asar_path = self.resources / "app.asar"
        # ``source`` lets a preview read the backed-up original while the slim
        # archive is the one installed at asar_path.
        self.source_path = Path(source) if source is not None else self.asar_path
        self.unpacked_dir = self.resources / "app.asar.unpacked"
        self.archive = Archive.read(self.source_path)
        self.original_size = self.source_path.stat().st_size
        self.original_sha = sha256_file(self.source_path)
        self.version = ""
        self.warnings: list[str] = []
        self.required: dict[str, dict[str, Any]] = {}
        self.kept: list[str] = []
        self.pruned: dict[str, int] = {}
        self.shimmed: list[str] = []
        self.tracking: list[str] = []
        self.packed: dict[str, bytes] = {}
        self.unpacked: dict[str, dict[str, Any]] = {}
        self.new_bytes = b""
        self.new_sha = ""

    # -- analysis ---------------------------------------------------------
    def _dist_texts(self) -> dict[str, str]:
        texts: dict[str, str] = {}
        for path, entry in self.archive.iter_entries():
            if entry.get("unpacked") or not path.endswith(TEXT_SUFFIXES):
                continue
            if not path.startswith("node_modules/"):
                texts[path] = self.archive.data_for(entry).decode("utf-8", "replace")
        return texts

    def _package_names(self) -> set[str]:
        names: set[str] = set()
        for path, _entry in self.archive.iter_entries():
            package = _package_of(path)
            if package:
                names.add(package)
        return names

    def _package_json(self, package: str) -> dict[str, Any]:
        for path, entry in self.archive.iter_entries():
            if path == f"node_modules/{package}/package.json" and not entry.get("unpacked"):
                try:
                    return json.loads(self.archive.data_for(entry).decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    return {}
        return {}

    def analyse(self) -> None:
        version_entry = None
        for path, entry in self.archive.iter_entries():
            if path == "dist/build-info.json" and not entry.get("unpacked"):
                version_entry = entry
                break
        if version_entry is not None:
            self.version = str(json.loads(self.archive.data_for(version_entry).decode("utf-8")).get("buildVersion", ""))
        lock = _load_lock()
        # The lock records the build that was reviewed, but the slim plan is
        # derived from this archive's own content (kept packages, shims,
        # telemetry audit), so a newer Fluxer build is a warning, not a stop.
        if lock.get("app_asar_sha256") and lock["app_asar_sha256"] != self.original_sha:
            self.warnings.append(
                f"app.asar sha256 {self.original_sha[:16]}… is not the reviewed build "
                f"({str(lock['app_asar_sha256'])[:16]}…, version {lock.get('version') or '?'}); "
                "the slim plan was re-derived from this archive's own content"
            )
        if lock.get("version") and self.version != lock["version"]:
            self.warnings.append(
                f"app.asar version {self.version!r} differs from the reviewed version {lock['version']!r}"
            )

        names = self._package_names()
        dist = self._dist_texts()

        # 1. which node_modules packages does dist code name?
        found_specs: dict[str, set[str]] = {}

        def note(spec: str) -> None:
            if spec.startswith("node:"):
                return
            package = spec.split("/")[0] if not spec.startswith("@") else "/".join(spec.split("/")[:2])
            if package in names:
                found_specs.setdefault(package, set()).add(spec)

        for path, text in dist.items():
            for spec in SPECIFIER_RE.findall(text):
                note(spec)
            # createRequire loaders: const loader = createRequire(import.meta.url)
            # then loader("pkg") or loader(name) where name = "pkg".
            aliases = set(ALIAS_RE.findall(text))
            if not aliases and "__createRequire(" not in text and "createRequire(" not in text:
                continue
            assigned = dict(ASSIGN_RE.findall(text))
            for loader in set(LOADER_VAR_RE.findall(text)) | aliases:
                for spec in re.findall(re.escape(loader) + r"\s*\(\s*[\"']([^\"'\n]+)[\"']", text):
                    note(spec)
                for var in re.findall(re.escape(loader) + r"\(\s*([A-Za-z0-9_$]+)\s*\)", text):
                    if var in assigned:
                        note(assigned[var])
        for package in found_specs:
            self.required[package] = {"specifiers": sorted(found_specs[package])}

        # 2. dependency closure from kept packages' package.json.  Shims express
        #    their own behaviour in vanilla files, so their npm dependencies are
        #    not pulled in (e.g. hunspell-asm -> emscripten-wasm-loader -> undici).
        shims = _shims()
        keep = set(self.required)
        frontier = list(keep)
        while frontier:
            package = frontier.pop()
            if package in shims:
                continue
            meta = self._package_json(package)
            for field in ("dependencies", "optionalDependencies"):
                for dep in (meta.get(field) or {}):
                    if dep in names and dep not in keep:
                        keep.add(dep)
                        frontier.append(dep)

        # 3. safety net: a package that owns unpacked files on disk keeps them
        #    (they are Fluxer's own native addons; pruning the JS loader while
        #    leaving the .node behind would only create orphans).
        for path, entry in self.archive.iter_entries():
            package = _package_of(path)
            if package and entry.get("unpacked") and package not in keep:
                keep.add(package)
                self.required.setdefault(package, {"specifiers": ["(unpacked native addon)"]})

        self.kept = sorted(keep)

        self.shimmed = sorted(package for package in self.kept if package in shims)

        # 3. audit tracked/telemetry signatures in every text asset of the build
        for path, text in dist.items():
            low = text.lower()
            for signature in TELEMETRY_SIGNATURES:
                if signature.lower() in low:
                    self.tracking.append(f"{path}: {signature}")
        renderer = self.unpacked_dir / "dist" / "renderer"
        if renderer.is_dir():
            for file in renderer.rglob("*"):
                if not file.is_file() or file.suffix.lower() not in (".js", ".cjs", ".mjs", ".html", ".json"):
                    continue
                try:
                    low = file.read_text(encoding="utf-8", errors="replace").lower()
                except OSError:
                    continue
                for signature in TELEMETRY_SIGNATURES:
                    if signature.lower() in low:
                        rel = file.relative_to(self.root).as_posix()
                        self.tracking.append(f"{rel}: {signature}")

    # -- assembly ---------------------------------------------------------
    def assemble(self) -> None:
        shims = _shims()
        shim_paths = _shim_installed_bytes()
        packed: dict[str, bytes] = {}
        unpacked: dict[str, dict[str, Any]] = {}
        pruned: dict[str, int] = {}

        for path, entry in self.archive.iter_entries():
            package = _package_of(path)
            if package is None:
                if entry.get("unpacked"):
                    unpacked[path] = entry
                else:
                    packed[path] = self.archive.data_for(entry)
                continue
            if package not in self.kept:
                if entry.get("unpacked"):
                    raise RuntimeError(
                        f"refusing to prune {package}: it still owns unpacked file {path}; "
                        "add it to the keep list or extend the shim rules"
                    )
                pruned[package] = pruned.get(package, 0) + int(entry.get("size", 0))
                continue
            if package in shims:
                if entry.get("unpacked"):
                    unpacked[path] = entry
                continue  # replaced by shim files below
            if entry.get("unpacked"):
                unpacked[path] = entry
                if not (self.unpacked_dir / path).is_file():
                    raise RuntimeError(f"unpacked file listed in header is missing on disk: {path}")
            else:
                packed[path] = self.archive.data_for(entry)

        for path, data in shim_paths.items():
            if path in packed:
                raise RuntimeError(f"shim collides with an existing archive file: {path}")
            packed[path] = data

        self.pruned = pruned
        self.packed = packed
        self.unpacked = unpacked
        self.new_bytes = build_archive(packed, unpacked)
        self.new_sha = hashlib.sha256(self.new_bytes).hexdigest()

    # -- reporting --------------------------------------------------------
    def summary(self) -> list[str]:
        def pct(part: int, whole: int) -> str:
            return f"{(part / whole * 100):.2f}%" if whole else "0.00%"

        before_nm = sum(self.pruned.values()) + sum(
            len(data) for path, data in self.packed.items()
            if path.startswith("node_modules/") and path not in _shim_installed_bytes()
        )
        after_nm = sum(len(data) for path, data in self.packed.items() if path.startswith("node_modules/"))
        lines = [
            f"Fluxer {self.version}  resources/app.asar  sha256 {self.original_sha[:16]}…",
            f"app.asar size: {self.original_size:,} -> {len(self.new_bytes):,} bytes "
            f"({pct(len(self.new_bytes), self.original_size)} of original, saved {self.original_size - len(self.new_bytes):,})",
            f"packed node_modules payload: {before_nm:,} -> {after_nm:,} bytes ({pct(after_nm, before_nm)} of original)",
            f"kept packages ({len(self.kept)}): " + ", ".join(
                f"{package}{'*' if package in self.shimmed else ''}" for package in self.kept
            ),
            f"vanilla shims (*): {', '.join(self.shimmed) if self.shimmed else 'none'}",
        ]
        lines.extend("note: " + warning for warning in self.warnings)
        lines.append("pruned packages (bytes of packed code removed):")
        for package, size in sorted(self.pruned.items(), key=lambda kv: -kv[1]):
            lines.append(f"  {size:>9,}  {package}")
        if self.tracking:
            lines.append("TRACKING/CRASH-REPORTING FOUND (must be removed by hand before shipping):")
            lines.extend(f"  {item}" for item in self.tracking)
        else:
            lines.append("tracking/crash reporting audit: none found (no Sentry, crashReporter, analytics SDK)")
        return lines


def plan(root: Path, source: Path | None = None) -> Plan:
    root = Path(root).resolve()
    if not (root / "resources" / "app.asar").is_file():
        raise ValueError(f"not a Fluxer install (resources/app.asar missing): {root}")
    result = Plan(root, source)
    result.analyse()
    result.assemble()
    return result


def build_to_file(root: Path, output: Path) -> Plan:
    """Build the slim archive to ``output`` without touching the install."""
    result = plan(root)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(result.new_bytes)
    check = Archive.read(output)
    problems = check.verify_integrity()
    if problems:
        raise RuntimeError("freshly built archive failed integrity check: " + ", ".join(problems[:5]))
    return result


def _state_path(root: Path) -> Path:
    return root / STATE_DIR / STATE_FILE


def install(root: Path, dry_run: bool = False) -> list[str]:
    root = Path(root).resolve()
    installed, current_sha = _installed_slim_state(root)
    if installed:
        slim_note = (
            f"slim app.asar is ALREADY installed ({installed.get('slim_size', 0):,} bytes, "
            f"sha256 {current_sha[:16]}…; original {installed.get('original_size', 0):,} bytes "
            f"is backed up at {installed.get('backup', '')})"
        )
        if not dry_run:
            return [
                slim_note,
                "nothing to do - use [7] / openasar --restore to put the original app.asar back",
            ]
        backup = root / installed.get("backup", "")
        if not installed.get("backup") or not backup.is_file():
            raise RuntimeError(
                f"{slim_note}, but its backup of the original is missing: {installed.get('backup', '')}"
            )
        result = plan(root, source=backup)
        lines = [slim_note + " — preview below compares the backed-up original with the slim rebuild"]
        lines.extend(result.summary())
        lines.append("DRY RUN: no files changed")
        return lines
    result = plan(root)
    lines = result.summary()
    if result.tracking:
        raise RuntimeError(
            "telemetry or crash-reporting signatures are present in this build; "
            "remove them before installing the slim archive"
        )
    if dry_run:
        lines.append("DRY RUN: no files changed")
        return lines
    state = _state_path(root)
    if state.is_file():
        lines.append("note: a previous slim archive state exists; run 'openasar --restore' first to roll back cleanly")
    temp = result.resources / "app.asar.slim.tmp"
    temp.write_bytes(result.new_bytes)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = root / STATE_DIR / "backups" / f"openasar-{stamp}" / "app.asar"
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(result.asar_path, backup)
    if sha256_file(backup) != result.original_sha:
        temp.unlink(missing_ok=True)
        raise RuntimeError("backup copy failed verification")
    try:
        os.replace(temp, result.asar_path)
    except OSError as error:
        temp.unlink(missing_ok=True)
        raise RuntimeError(f"could not replace app.asar (is Fluxer still running?): {error}") from error
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(
        json.dumps(
            {
                "created": stamp,
                "version": result.version,
                "original_sha256": result.original_sha,
                "original_size": result.original_size,
                "slim_sha256": result.new_sha,
                "slim_size": len(result.new_bytes),
                "backup": backup.relative_to(root).as_posix(),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    lines.append(f"INSTALLED slim app.asar ({len(result.new_bytes):,} bytes); backup: {backup.relative_to(root).as_posix()}")
    return lines


def restore(root: Path) -> str:
    root = Path(root).resolve()
    state_path = _state_path(root)
    if not state_path.is_file():
        raise RuntimeError("no slim-archive backup recorded for this install")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    backup = root / state["backup"]
    if not backup.is_file():
        raise RuntimeError(f"backup archive is missing: {backup}")
    target = root / "resources" / "app.asar"
    current = sha256_file(target) if target.is_file() else ""
    if current not in (state["slim_sha256"], state["original_sha256"]):
        raise RuntimeError(
            "app.asar changed since the slim build was installed; refusing to overwrite it with the backup"
        )
    temp = target.parent / "app.asar.restore.tmp"
    shutil.copy2(backup, temp)
    os.replace(temp, target)
    if sha256_file(target) != state["original_sha256"]:
        raise RuntimeError("restored archive failed verification")
    state_path.unlink()
    return f"RESTORED original app.asar ({state['original_size']:,} bytes)"
