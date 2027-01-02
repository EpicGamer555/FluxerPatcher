"""Developer CLI for FluxerPatchBridge.

Run from a repo checkout (or an extracted ``FluxerPatchBridge-Share`` folder)::

    python -m fluxer_patch_bridge.dev <command> [options]

Commands
--------
``inspect``      Manifest summary: target build, patch counts per kind, missing
                 payload files, duplicate ids, disabled patches.
``anchors``      Per-patch health against a renderer tree and ``app.asar``:
                 which signatures still resolve, which chains are READY and
                 which pinned hashes went stale after a Fluxer update.
``repin``        Re-pin the ``replace`` chains onto a new renderer tree.
                 Dry-run by default; ``--write`` stamps targets and hashes.
``test``         Run the pytest suite and the node ``tests/*.cjs`` suite.
``build``        Build ``FluxerPatchBridge-<version>.zip`` from the share dir.
``verify-zip``   Verify a release zip against the share dir it was built from.
``sync-share``   Check (or ``--write``) that ``FluxerPatchBridge-Share`` holds
                 the current package files and manifest.
``roundtrip``    Sandboxed check -> apply -> check -> apply -> rollback -> check
                 on a COPY of a Fluxer install; the original is never touched.

Only ``build``, ``repin --write``, ``sync-share --write`` and ``roundtrip``
write anything, and ``roundtrip`` only writes inside a fresh temp directory.
See ``AGENTS.md`` and ``docs/ENGINE.md`` for the workflows behind these tools.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Iterable

SHARE_DIR_NAME = "FluxerPatchBridge-Share"
RENDERER_PREFIX = "@module:fluxer_renderer/"
RENDERER_TEXT_SUFFIXES = (".js", ".mjs", ".html", ".css", ".json")
ZIP_TEXT_SUFFIXES = {".bat", ".txt", ".md", ".ps1", ".json"}
PACKAGE_DIR_NAME = "fluxer_patch_bridge"
MANIFEST_REL = Path("patches") / "manifest.json"
VERSION_RE = re.compile(r'set "VERSION=([^"]+)"')


# ---------------------------------------------------------------------------
# shared helpers
# ---------------------------------------------------------------------------

def repo_root(start: Path | str | None = None) -> Path:
    """Return the project root: a checkout, or the share folder itself.

    ``dev.py`` lives inside ``fluxer_patch_bridge/`` both in the git checkout
    and in an extracted ``FluxerPatchBridge-Share`` folder, so the package's
    parent directory is the place to look for ``patches/``.
    """
    return Path(start).resolve() if start is not None else Path(__file__).resolve().parents[1]


def share_dir(root: Path) -> Path:
    """Locate the release share folder for *root* (root or share)."""
    root = Path(root)
    if root.name == SHARE_DIR_NAME and (root / "patches").is_dir():
        return root
    return root / SHARE_DIR_NAME


def manifest_path_for(root: Path) -> Path:
    """The root manifest of a checkout (share folders are handled too)."""
    return Path(root) / MANIFEST_REL


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path: Path) -> str:
    return sha256_bytes(Path(path).read_bytes())


def default_app_root() -> Path:
    """The Fluxer install directory on Windows (never modified by dev.py)."""
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local) / "fluxer_desktop" / "current"


def default_modules_root() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "fluxer" / "modules"


def bundled_renderer(app_root: Path) -> Path:
    """The unpacked renderer tree Fluxer serves when no module is committed."""
    return Path(app_root) / "resources" / "app.asar.unpacked" / "dist" / "renderer"


def dump_manifest(manifest: dict[str, Any], crlf: bool = False) -> bytes:
    """Canonical manifest bytes.

    Root copy: ``indent=2`` UTF-8 (no ``\\u`` escapes), LF, no trailing newline.
    Share copy: the same text with CRLF line endings plus a final CRLF.
    Anything else shows up as a noisy diff on every release.
    """
    text = json.dumps(manifest, indent=2, ensure_ascii=False)
    if crlf:
        return (text.replace("\n", "\r\n") + "\r\n").encode("utf-8")
    return text.encode("utf-8")


def _read_text(path: Path) -> str:
    return Path(path).read_bytes().decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# inspect
# ---------------------------------------------------------------------------

def inspect_manifest(path: Path) -> dict[str, Any]:
    """Summarise a manifest and flag problems that do not need an install."""
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    patches = data.get("patches", [])
    base = path.parent

    kinds: dict[str, int] = {}
    missing_payloads: list[tuple[str, str]] = []
    bad_assets: list[tuple[str, str]] = []
    duplicates: list[str] = []
    disabled: list[str] = []
    seen: set[str] = set()

    try:
        from .engine import FLUXER_ASSET_GATE_EXTS
    except Exception:  # pragma: no cover - engine always ships with the package
        FLUXER_ASSET_GATE_EXTS = ()

    for entry in patches:
        pid = str(entry.get("id"))
        kind = str(entry.get("kind"))
        kinds[kind] = kinds.get(kind, 0) + 1
        if pid in seen:
            duplicates.append(pid)
        seen.add(pid)
        if entry.get("enabled") is False:
            disabled.append(pid)
        if kind == "asset":
            file_value = entry.get("file")
            if file_value and not (base / file_value).is_file():
                missing_payloads.append((pid, str(file_value)))
            target = str(entry.get("target", ""))
            if target.startswith(RENDERER_PREFIX) and FLUXER_ASSET_GATE_EXTS:
                served = target[len(RENDERER_PREFIX):]
                served = served[:-2] if served.endswith(".z") else served
                ext = Path(served).suffix.lower()
                if ext not in FLUXER_ASSET_GATE_EXTS:
                    bad_assets.append((pid, f"{served!r} has extension {ext or '(none)'} outside the fluxer-app:// MIME map"))
        elif kind == "diff":
            diff_file = base / str(entry.get("diff", ""))
            if entry.get("diff") and not diff_file.is_file():
                missing_payloads.append((pid, str(entry.get("diff"))))

    return {
        "schema": data.get("schema"),
        "target": data.get("target", {}),
        "count": len(patches),
        "declared_count": data.get("patch_count"),
        "kinds": kinds,
        "missing_payloads": missing_payloads,
        "bad_assets": bad_assets,
        "duplicates": sorted(set(duplicates)),
        "disabled": disabled,
    }


def format_inspect(summary: dict[str, Any]) -> list[str]:
    target = summary.get("target", {})
    lines = [
        f"target: fluxer {target.get('version', '?')} (renderer_build={target.get('renderer_build') or '-'}, "
        f"renderer_module={target.get('renderer_module') or '(bundled)'})",
        f"schema {summary.get('schema')}  patches {summary.get('count')}  declared {summary.get('declared_count')}",
        "kinds: " + ", ".join(f"{k}={v}" for k, v in sorted(summary.get("kinds", {}).items())),
    ]
    ok = True
    if summary.get("count") != summary.get("declared_count"):
        lines.append(f"FAIL patch_count {summary.get('declared_count')} != len(patches) {summary.get('count')}")
        ok = False
    for pid in summary.get("duplicates", []):
        lines.append(f"FAIL duplicate patch id: {pid}")
        ok = False
    for pid, rel in summary.get("missing_payloads", []):
        lines.append(f"FAIL missing payload for {pid}: {rel}")
        ok = False
    for pid, why in summary.get("bad_assets", []):
        lines.append(f"FAIL asset gate extension for {pid}: {why}")
        ok = False
    if summary.get("disabled"):
        lines.append(f"disabled ({len(summary['disabled'])}): " + ", ".join(summary["disabled"]))
    lines.append("MANIFEST OK" if ok else "MANIFEST HAS PROBLEMS")
    return lines


# ---------------------------------------------------------------------------
# anchors / repin: renderer tree resolution and chain simulation
# ---------------------------------------------------------------------------

def _renderer_texts(renderer_dir: Path) -> dict[str, str]:
    renderer_dir = Path(renderer_dir)
    texts: dict[str, str] = {}
    for path in sorted(renderer_dir.rglob("*")):
        if path.is_file() and path.suffix.lower() in RENDERER_TEXT_SUFFIXES:
            texts[path.relative_to(renderer_dir).as_posix()] = path.read_bytes().decode("utf-8", "replace")
    return texts


def _resolve_replaces(patches: list[dict[str, Any]], texts: dict[str, str]) -> tuple[dict[str, str | None], dict[str, str]]:
    """Map replace-patch ids to the renderer file that currently holds them.

    Mirrors the historical re-pin policy: index.html stays put, otherwise a
    signature hit in exactly one file wins (retarget); a missing/ambiguous
    signature falls back to the pinned relative path if that file exists.
    """
    resolved: dict[str, str | None] = {}
    notes: dict[str, str] = {}
    for entry in patches:
        if entry.get("kind") != "replace":
            continue
        target = str(entry.get("target", ""))
        rel = target[len(RENDERER_PREFIX):] if target.startswith(RENDERER_PREFIX) else target
        pid = str(entry["id"])
        signature = entry.get("signature")
        if rel.endswith("index.html"):
            resolved[pid] = rel if rel in texts else None
            if resolved[pid] is None:
                notes[pid] = f"target missing: {rel}"
            continue
        hits = [name for name, text in texts.items() if signature and signature in text] if signature else []
        if len(hits) == 1:
            resolved[pid] = hits[0]
            if hits[0] != rel:
                notes[pid] = f"retarget {rel} -> {hits[0]}"
        elif rel in texts:
            resolved[pid] = rel
            if signature:
                notes[pid] = (f"signature matched {len(hits)} file(s) (normal when the file is already patched); "
                              f"kept pinned target {rel}")
        else:
            resolved[pid] = None
            where = f": {hits[:3]}" if hits else ""
            notes[pid] = f"target {rel} missing and signature matched {len(hits)} file(s){where}"
    return resolved, notes


def _eol_pinned(entry: dict[str, Any], pre: bool) -> set[str]:
    if pre:
        pins = {entry.get("sha256"), *(entry.get("sha256_alt") or [])}
    else:
        pins = {entry.get("post_sha256"), *(entry.get("post_sha256_alt") or [])}
    return {pin for pin in pins if pin}


def _chain_simulate(text: str, members: list[dict[str, Any]], *, allow_applied: bool = False) -> tuple[bool, str, str]:
    """Simulate a member chain forward; returns ``(ok, end_text, failure)``.

    Every replacement must be READY (applied in sequence) unless
    ``allow_applied`` is set, in which case a replacement already in the
    APPLIED state is tolerated (used for reversed pristine recovery where a
    regex change cannot be undone).
    """
    from .replacements import APPLIED, READY, apply_change, change_state

    for entry in members:
        for change in entry.get("replacements") or []:
            state = change_state(text, change)
            if state == READY:
                text = apply_change(text, change)
            elif allow_applied and state == APPLIED:
                continue
            else:
                return False, text, f"{entry['id']}: replacement not READY ({state})"
    return True, text, ""


def _reverse_chain(raw: str, members: list[dict[str, Any]]) -> tuple[str, set[str]]:
    """Best-effort pristine recovery for an already-patched renderer file.

    Reverses the members in reverse order, replacing each literal ``new``
    back with its ``old``. Regex changes and deletions cannot be reversed;
    their patch ids are returned in the second item so callers can flag the
    chain as approximate.
    """
    from .replacements import is_regex

    candidate = raw
    unreversed: set[str] = set()
    for entry in reversed(members):
        for change in reversed(entry.get("replacements") or []):
            old, new = change.get("old"), change.get("new")
            if is_regex(change) or not isinstance(old, str) or not isinstance(new, str) or new == "":
                unreversed.add(str(entry["id"]))
                continue
            if new in candidate:
                candidate = candidate.replace(new, old)
    return candidate, unreversed


def _pristine_group_text(raw: str, members: list[dict[str, Any]]) -> tuple[str, bool, set[str]]:
    """Return ``(base_text, recovered, unreversed_ids)`` for one chain group.

    The tree passed to ``anchors``/``repin`` should be a pristine renderer, but
    the usual default (the user's live install) is already patched. When the
    raw text cannot run the chain, the chain is reversed and accepted only if
    it simulates forward (READY, or APPLIED for un-reversible changes) and,
    when nothing had to be left applied, its hash matches the first member's
    pre-pin.
    """
    if _chain_simulate(raw, members)[0]:
        return raw, False, set()
    recovered, unreversed = _reverse_chain(raw, members)
    if recovered == raw:
        return raw, False, set()
    if not _chain_simulate(recovered, members, allow_applied=True)[0]:
        return raw, False, set()
    if not unreversed:
        pre_pins = _eol_pinned(members[0], True)
        if pre_pins and sha256_text(recovered) not in pre_pins:
            return raw, False, set()
    return recovered, True, unreversed


def chain_plan(patches: list[dict[str, Any]], renderer_dir: Path, texts: dict[str, str] | None = None,
               *, check_pins: bool = True) -> dict[str, Any]:
    """Resolve and simulate every ``replace`` chain on *renderer_dir*.

    Returns ``rows`` (one per replace patch), ``groups`` (rel -> members) and
    ``steps`` (rel -> [(before, after), ...]) for the stamps and terminal hash.
    ``check_pins=False`` skips the manifest hash comparison (what ``repin``
    wants: stale pins are expected there).
    """
    from .replacements import APPLIED, READY, apply_change, change_state

    texts = _renderer_texts(renderer_dir) if texts is None else texts
    resolved, notes = _resolve_replaces(patches, texts)

    groups: dict[str, list[dict[str, Any]]] = {}
    order: list[str] = []
    for entry in patches:
        if entry.get("kind") != "replace":
            continue
        rel = resolved.get(str(entry["id"]))
        if rel is None:
            continue
        if rel not in groups:
            order.append(rel)
            groups[rel] = []
        groups[rel].append(entry)

    rows: list[dict[str, Any]] = []
    steps: dict[str, list[tuple[str, str]]] = {}
    recovered_rels: list[str] = []
    approximate: dict[str, list[str]] = {}
    for rel in order:
        raw = _read_text(Path(renderer_dir) / rel)
        base, recovered, unreversed = _pristine_group_text(raw, groups[rel])
        if recovered:
            recovered_rels.append(rel)
            notes.setdefault("__recovered__", "already-patched tree: pristine text recovered by reversing the chain")
            if unreversed:
                approximate[rel] = sorted(unreversed)
        text: str | None = base
        rel_steps: list[tuple[str, str]] = []
        blocked_by: str | None = None
        for entry in groups[rel]:
            pid = str(entry["id"])
            if text is None:
                rows.append({"id": pid, "kind": "replace", "rel": rel, "status": "FAIL",
                             "message": f"blocked by earlier member {blocked_by}"})
                continue
            before = sha256_text(text)
            problem: str | None = None
            for change in entry.get("replacements") or []:
                state = change_state(text, change)
                if state == READY:
                    text = apply_change(text, change)
                elif rel in approximate and state == APPLIED:
                    continue  # regex/deletion change that could not be reversed
                else:
                    old = str(change.get("old", ""))
                    problem = f"replacement not READY ({state}): old[:70]={old[:70]!r}"
                    break
            after = sha256_text(text) if problem is None else ""
            if problem is None and check_pins and rel not in approximate:
                pre_pins = _eol_pinned(entry, True)
                post_pins = _eol_pinned(entry, False)
                if pre_pins and before not in pre_pins:
                    problem = (f"pre-pin stale: manifest {str(entry.get('sha256'))[:12]} != "
                               f"current {before[:12]} (run: dev repin --write)")
                elif post_pins and after not in post_pins:
                    problem = (f"post-pin stale: manifest {str(entry.get('post_sha256'))[:12]} != "
                               f"simulated {after[:12]} (run: dev repin --write)")
            note = notes.get(pid, "")
            if recovered and note.startswith("signature matched") and entry.get("signature") and entry["signature"] in base:
                note = ""  # signature matched only in the recovered pristine text; that is a hit
            if pid in (approximate.get(rel) or []):
                note = (note + "; " if note else "") + \
                    "already-patched tree with a regex/deletion change that cannot be reversed; chain pins not verified"
            if problem is None:
                rel_steps.append((before, after))
                rows.append({"id": pid, "kind": "replace", "rel": rel, "status": "WARN" if note else "OK",
                             "message": note or "ready", "before": before, "after": after})
            else:
                rows.append({"id": pid, "kind": "replace", "rel": rel, "status": "FAIL",
                             "message": problem, "before": before, "after": after})
                text = None
                blocked_by = pid
                if note:
                    rows[-1]["message"] += f" [{note}]"
        steps[rel] = rel_steps

    for entry in patches:
        if entry.get("kind") == "replace" and resolved.get(str(entry["id"])) is None:
            pid = str(entry["id"])
            rows.append({"id": pid, "kind": "replace", "rel": None, "status": "FAIL",
                         "message": notes.get(pid, "target unresolved")})

    rows.sort(key=lambda row: [str(e["id"]) for e in patches].index(row["id"]))
    return {"rows": rows, "groups": groups, "order": order, "steps": steps, "resolved": resolved,
            "notes": notes, "recovered": recovered_rels, "approximate": approximate}


def _asar_rows(patches: list[dict[str, Any]], app_root: Path) -> list[dict[str, Any]]:
    """Simulate asar-replace chains inside ``resources/app.asar``."""
    from .asar import Archive
    from .replacements import APPLIED, READY, apply_change, change_state

    rows: list[dict[str, Any]] = []
    asar_path = Path(app_root) / "resources" / "app.asar"
    archive = None
    archive_error = ""
    if asar_path.is_file():
        try:
            archive = Archive.read(asar_path)
        except Exception as error:  # corrupt / unreadable archive
            archive_error = str(error)
    else:
        archive_error = f"{asar_path} not found"

    if archive is not None:
        entries = {path: entry for path, entry in archive.iter_entries()}
        cache: dict[str, str | None] = {}

    for entry in patches:
        if entry.get("kind") != "asar-replace":
            continue
        pid = str(entry["id"])
        inner = str(entry.get("inner", "")).lstrip("/")
        if archive is None:
            rows.append({"id": pid, "kind": "asar-replace", "rel": inner, "status": "FAIL",
                         "message": archive_error})
            continue
        if inner not in entries:
            rows.append({"id": pid, "kind": "asar-replace", "rel": inner, "status": "FAIL",
                         "message": f"inner file {inner} missing from app.asar"})
            continue
        if inner not in cache:
            try:
                cache[inner] = archive.data_for(entries[inner]).decode("utf-8")
            except Exception:
                cache[inner] = None
        text = cache[inner]
        if text is None:
            rows.append({"id": pid, "kind": "asar-replace", "rel": inner, "status": "FAIL",
                         "message": "inner file is not utf-8 text (unpacked or binary)"})
            continue
        problem = None
        for change in entry.get("replacements") or []:
            state = change_state(text, change)
            if state == READY:
                text = apply_change(text, change)
            elif state == APPLIED:
                continue  # already applied inside the archive
            else:
                old = str(change.get("old", ""))
                problem = f"replacement not READY ({state}): old[:70]={old[:70]!r}"
                break
        if problem is None:
            cache[inner] = text
            rows.append({"id": pid, "kind": "asar-replace", "rel": inner, "status": "OK",
                         "message": "anchor found (archive hash pins are stamped by the asar re-pin script)"})
        else:
            rows.append({"id": pid, "kind": "asar-replace", "rel": inner, "status": "FAIL", "message": problem})
    return rows


def _asset_rows(patches: list[dict[str, Any]], manifests_dir: Path, renderer_dir: Path | None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    renderer_dir = Path(renderer_dir) if renderer_dir is not None else None
    for entry in patches:
        kind = str(entry.get("kind"))
        pid = str(entry["id"])
        if kind == "asset":
            payload = manifests_dir / str(entry.get("file", ""))
            note = "payload present"
            status = "OK"
            if not entry.get("file") or not payload.is_file():
                status, note = "FAIL", f"payload file missing: {entry.get('file')}"
            elif entry.get("sha256") and sha256_file(payload) != entry["sha256"]:
                status, note = "FAIL", f"payload sha256 differs from manifest ({payload.name})"
            else:
                target = str(entry.get("target", ""))
                if renderer_dir is not None and target.startswith(RENDERER_PREFIX):
                    rel = target[len(RENDERER_PREFIX):]
                    if rel.endswith(".z"):
                        if (renderer_dir / rel).is_file() and not (renderer_dir / rel[:-2]).is_file():
                            status = "WARN"
                            note += f"; plain companion {rel[:-2]} missing (apply creates it)"
                        elif not (renderer_dir / rel).is_file():
                            note += "; target not in bundled tree yet (apply creates it)"
                    elif not (renderer_dir / rel).is_file():
                        note += "; target not in bundled tree yet (apply creates it)"
            rows.append({"id": pid, "kind": kind, "rel": entry.get("target"), "status": status, "message": note})
        elif kind == "launcher":
            rows.append({"id": pid, "kind": kind, "rel": entry.get("output"), "status": "OK",
                         "message": "generated by apply"})
        elif kind == "diff":
            diff_rel = str(entry.get("diff", ""))
            exists = (manifests_dir / diff_rel).is_file()
            rows.append({"id": pid, "kind": kind, "rel": diff_rel, "status": "OK" if exists else "FAIL",
                         "message": "diff present" if exists else f"diff file missing: {diff_rel}"})
    return rows


def anchors_report(manifest_path: Path, renderer_dir: Path, app_root: Path | None = None) -> dict[str, Any]:
    """Health report for every patch of a manifest against a renderer tree.

    ``renderer_dir`` is the **pristine** bundled renderer tree
    (``<app>/resources/app.asar.unpacked/dist/renderer``). ``app_root`` enables
    the ``app.asar`` checks (asar-replace anchors); pass ``None`` to skip them.
    """
    manifest_path = Path(manifest_path)
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    patches = data.get("patches", [])
    texts = _renderer_texts(renderer_dir)
    plan = chain_plan(patches, renderer_dir, texts)
    rows = list(plan["rows"])
    if app_root is not None:
        rows += _asar_rows(patches, app_root)
    rows += _asset_rows(patches, manifest_path.parent, renderer_dir)
    order = {str(e["id"]): index for index, e in enumerate(patches)}
    rows.sort(key=lambda row: order.get(str(row["id"]), 10 ** 6))
    summary = {
        "ok": sum(1 for row in rows if row["status"] == "OK"),
        "warn": sum(1 for row in rows if row["status"] == "WARN"),
        "fail": sum(1 for row in rows if row["status"] == "FAIL"),
    }
    return {"rows": rows, "summary": summary, "plan": plan}


def format_anchors(report: dict[str, Any]) -> list[str]:
    lines = [f"{row['status']:<4} {row['id']}: {row['message']}" for row in report["rows"]]
    summary = report["summary"]
    lines.append(f"anchors: {summary['ok']} OK, {summary['warn']} WARN, {summary['fail']} FAIL "
                 f"({len(report['rows'])} patches)")
    return lines


def repin_manifest(
    manifest_path: Path,
    renderer_dir: Path,
    *,
    write: bool = False,
    share_manifest: Path | None = None,
    build: str | None = None,
) -> dict[str, Any]:
    """Re-pin every ``replace`` chain onto *renderer_dir*.

    Dry-run by default: the manifest is only touched with ``write=True``.
    Stamps each member's target (retargeted when the signature moved), moves
    the old pre/post hashes into ``*_alt`` lists and sets ``sha256`` /
    ``post_sha256`` to the freshly simulated values. ``share_manifest`` writes
    the CRLF copy with a final CRLF; ``build`` (default: ``version.json`` in
    the renderer tree) updates ``target.renderer_build`` / ``renderer_module``.
    """
    manifest_path = Path(manifest_path)
    renderer_dir = Path(renderer_dir)
    text = manifest_path.read_text(encoding="utf-8")
    manifest = json.loads(text)
    patches = manifest.get("patches", [])
    texts = _renderer_texts(renderer_dir)
    plan = chain_plan(patches, renderer_dir, texts, check_pins=False)

    lines = [f"renderer {renderer_dir} build {build or _renderer_build(renderer_dir) or '?'}"]
    if plan.get("recovered"):
        lines.append(f"  note: {len(plan['recovered'])} file(s) were already patched; pristine text recovered by reversing the chain")
    if plan.get("approximate"):
        detail = ", ".join(f"{rel} ({', '.join(ids)})" for rel, ids in sorted(plan["approximate"].items()))
        lines.append(f"  note: recovered approximately (regex/deletion changes cannot be reversed): {detail}")
    problems = [row for row in plan["rows"] if row["status"] == "FAIL"]
    if write and plan.get("approximate") and not problems:
        lines.append("REFUSING --write: the tree is already patched and these chains cannot be reversed exactly; "
                     "point --renderer at a pristine Fluxer renderer tree")
        return {"ok": False, "lines": lines, "written": [], "problems": []}
    for row in plan["rows"]:
        if row["status"] == "FAIL":
            lines.append(f"  FAIL {row['id']}: {row['message']}")
    for rel in plan["order"]:
        members = plan["groups"][rel]
        steps = plan["steps"].get(rel, [])
        terminal = steps[-1][1] if steps else ""
        lines.append(f"  {rel}: {len(members)} member(s) -> terminal {terminal[:12]}")
    if problems:
        lines.append(f"NOT READY: {len(problems)} replace patch(es) failed; manifest untouched")
        return {"ok": False, "lines": lines, "written": [], "problems": problems}

    if not write:
        lines.append("dry run OK — rerun with --write to stamp the manifest")
        return {"ok": True, "lines": lines, "written": [], "problems": []}

    for rel in plan["order"]:
        members = plan["groups"][rel]
        steps = plan["steps"][rel]
        terminal = steps[-1][1]
        for entry, (before, after) in zip(members, steps):
            entry["target"] = RENDERER_PREFIX + rel
            old_pre, old_alts = entry.get("sha256"), list(entry.get("sha256_alt") or [])
            old_post, old_alts_post = entry.get("post_sha256"), list(entry.get("post_sha256_alt") or [])
            entry["sha256"] = before
            entry["sha256_alt"] = [h for h in dict.fromkeys(old_alts + ([old_pre] if old_pre else []))
                                   if h and h != before]
            entry["post_sha256"] = after
            candidates = old_alts_post + ([old_post] if old_post else []) + [terminal]
            entry["post_sha256_alt"] = [h for h in dict.fromkeys(h for h in candidates if h) if h != after]
            # The stamp chain is re-derived by check(); drop nothing else.
    new_build = build or _renderer_build(renderer_dir)
    if new_build:
        manifest.setdefault("target", {})["renderer_build"] = new_build
        manifest["target"]["renderer_module"] = ""
    manifest_path.write_bytes(dump_manifest(manifest, crlf=b"\r\n" in manifest_path.read_bytes()))
    written = [str(manifest_path)]
    if share_manifest is not None:
        Path(share_manifest).write_bytes(dump_manifest(manifest, crlf=True))
        written.append(str(share_manifest))
    lines.append("stamped " + ", ".join(written))
    return {"ok": True, "lines": lines, "written": written, "problems": []}


def _renderer_build(renderer_dir: Path) -> str | None:
    try:
        data = json.loads((Path(renderer_dir) / "version.json").read_text(encoding="utf-8"))
        return data.get("version")
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------------------
# sync-share
# ---------------------------------------------------------------------------

def sync_share(root: Path, write: bool = False) -> list[tuple[str, str, str]]:
    """Compare package modules + manifest between root and the share folder.

    Returns ``(relative_path, state, detail)`` rows where state is one of
    ``same``, ``updated``, ``stale``, ``missing``. Engine and package modules
    must be byte-identical; the share manifest is the CRLF+trailing-CRLF copy
    of the root manifest.
    """
    root = Path(root)
    share = share_dir(root)
    rows: list[tuple[str, str, str]] = []
    if share == root:
        return [(".", "error", "sync-share needs the repo checkout (root + share folder)")]

    src_pkg = root / PACKAGE_DIR_NAME
    dst_pkg = share / PACKAGE_DIR_NAME
    for src in sorted(src_pkg.glob("*.py")):
        dst = dst_pkg / src.name
        rel = f"{PACKAGE_DIR_NAME}/{src.name}"
        src_bytes = src.read_bytes()
        if not dst.is_file():
            if write:
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(src_bytes)
                rows.append((rel, "updated", "copied"))
            else:
                rows.append((rel, "missing", "not in share"))
            continue
        if dst.read_bytes() != src_bytes:
            if write:
                dst.write_bytes(src_bytes)
                rows.append((rel, "updated", "copied"))
            else:
                rows.append((rel, "stale", "differs from root"))
        else:
            rows.append((rel, "same", ""))

    root_manifest = root / MANIFEST_REL
    share_manifest = share / MANIFEST_REL
    expected = root_manifest.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8") + b"\r\n"
    try:
        current = share_manifest.read_bytes()
    except OSError:
        current = None
    if current is None:
        if write:
            share_manifest.parent.mkdir(parents=True, exist_ok=True)
            share_manifest.write_bytes(expected)
            rows.append(("patches/manifest.json", "updated", "written (CRLF)"))
        else:
            rows.append(("patches/manifest.json", "missing", "not in share"))
    elif current != expected:
        same_content = False
        try:
            same_content = json.loads(current.decode("utf-8")) == json.loads(root_manifest.read_text(encoding="utf-8"))
        except ValueError:
            pass
        detail = "same JSON, differs in formatting" if same_content else "content differs from root"
        if write:
            share_manifest.write_bytes(expected)
            rows.append(("patches/manifest.json", "updated", detail))
        else:
            rows.append(("patches/manifest.json", "stale", detail))
    else:
        rows.append(("patches/manifest.json", "same", ""))
    return rows


# ---------------------------------------------------------------------------
# test
# ---------------------------------------------------------------------------

def _pytest_python(root: Path) -> tuple[str, str]:
    """Return ``(python_exe, error)`` for the first interpreter that has pytest.

    The Hermes/uv-managed interpreter running ``dev.py`` is not the project
    venv, so try the local venvs (``scratch/ptvenv``, ``.venv``, ``venv``)
    before giving up. Override with the ``PYTEST_PYTHON`` environment variable.
    """
    candidates: list[str] = []
    override = os.environ.get("PYTEST_PYTHON")
    if override:
        candidates.append(override)
    candidates.append(sys.executable)
    for rel in ("scratch/ptvenv/Scripts/python.exe", ".venv/Scripts/python.exe", "venv/Scripts/python.exe",
                "scratch/ptvenv/bin/python", ".venv/bin/python", "venv/bin/python"):
        path = Path(root) / rel
        if path.is_file():
            candidates.append(str(path))
    for exe in candidates:
        try:
            proc = subprocess.run([exe, "-m", "pytest", "--version"], capture_output=True, text=True)
        except OSError:
            continue
        if proc.returncode == 0:
            return exe, ""
    return sys.executable, ("no python with pytest found; create one with: "
                            "uv venv scratch/ptvenv --python 3.14 && "
                            "uv pip install --python scratch/ptvenv/Scripts/python.exe pytest")


def run_tests(root: Path, *, python: bool = True, js: bool = True, pytest_args: list[str] | None = None) -> dict[str, Any]:
    """Run the pytest suite and the node ``tests/*.cjs`` suite from *root*."""
    root = Path(root)
    results: list[dict[str, Any]] = []
    if python:
        exe, hint = _pytest_python(root)
        if hint:
            results.append({"name": "pytest", "ok": False, "rc": 127, "tail": [hint]})
        else:
            env = dict(os.environ, PYTHONPATH=str(root) + os.pathsep + os.environ.get("PYTHONPATH", ""))
            cmd = [exe, "-m", "pytest", "tests", "-q", *(pytest_args or [])]
            proc = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True)
            tail = [line for line in (proc.stdout + proc.stderr).splitlines() if line.strip()][-6:]
            results.append({"name": "pytest", "ok": proc.returncode == 0, "rc": proc.returncode, "tail": tail})
    if js:
        node = shutil.which("node")
        if not node:
            results.append({"name": "node", "ok": False, "rc": 127, "tail": ["node not found on PATH"]})
        else:
            for path in sorted((root / "tests").glob("*.cjs")):
                proc = subprocess.run([node, str(path)], cwd=root, capture_output=True, text=True)
                tail = [line for line in (proc.stdout + proc.stderr).splitlines() if line.strip()][-4:]
                results.append({"name": path.name, "ok": proc.returncode == 0, "rc": proc.returncode, "tail": tail})
    return {"ok": all(item["ok"] for item in results), "results": results}


# ---------------------------------------------------------------------------
# build / verify-zip
# ---------------------------------------------------------------------------

def _zip_member_bytes(path: Path) -> bytes:
    data = Path(path).read_bytes()
    if Path(path).suffix.lower() in ZIP_TEXT_SUFFIXES:
        data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    return data


def read_version(share: Path) -> str | None:
    """Read the release version from the share README.bat (``set "VERSION="``)."""
    try:
        match = VERSION_RE.search((Path(share) / "README.bat").read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    return match.group(1) if match else None


def build_zip(root: Path, version: str | None = None, out: Path | None = None) -> dict[str, Any]:
    """Build ``FluxerPatchBridge-<version>.zip`` from the share folder."""
    root = Path(root)
    share = share_dir(root)
    version = version or read_version(share)
    if not version:
        raise ValueError("no version given and README.bat has no VERSION line")
    out_path = Path(out) if out is not None else root / f"FluxerPatchBridge-{version}.zip"
    files = sorted(path for path in share.rglob("*")
                   if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc")
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in files:
            archive.writestr(SHARE_DIR_NAME + "/" + path.relative_to(share).as_posix(), _zip_member_bytes(path))
    return {"zip": out_path, "files": len(files), "bytes": out_path.stat().st_size,
            "sha256": sha256_file(out_path), "version": version}


def verify_zip(zip_path: Path, share: Path) -> dict[str, Any]:
    """Verify a release zip against the share folder it was built from.

    Same checks as the release skill's ``verify-zip.py``: integrity, inventory,
    CRLF-only text members, and inner engine/manifest hashes equal the share.
    """
    zip_path, share = Path(zip_path), Path(share)
    lines: list[str] = []
    ok = True
    internal = {
        SHARE_DIR_NAME + "/engine.py": "engine.py",
        SHARE_DIR_NAME + "/fluxer_patch_bridge/engine.py": "fluxer_patch_bridge/engine.py",
        SHARE_DIR_NAME + "/patches/manifest.json": "patches/manifest.json",
    }
    with zipfile.ZipFile(zip_path) as archive:
        bad = archive.testzip()
        if bad is not None:
            return {"ok": False, "lines": [f"FAIL corrupt member {bad}"], "sha256": sha256_file(zip_path), "members": 0}
        names = set(archive.namelist())
        expected = {SHARE_DIR_NAME + "/" + path.relative_to(share).as_posix()
                    for path in share.rglob("*") if path.is_file() and "__pycache__" not in path.parts}
        missing, extra = expected - names, names - expected
        if missing:
            lines.append(f"FAIL missing from zip: {sorted(missing)}")
            ok = False
        if extra:
            lines.append(f"FAIL extra in zip: {sorted(extra)}")
            ok = False
        if len(names) != len(expected):
            lines.append(f"FAIL member count {len(names)} != share file count {len(expected)}")
            ok = False
        for suffix in sorted(ZIP_TEXT_SUFFIXES):
            for name in sorted(n for n in names if n.lower().endswith(suffix)):
                data = archive.read(name)
                crlf = data.count(b"\r\n")
                bare = data.count(b"\n") - crlf
                if bare:
                    lines.append(f"FAIL {name} has {bare} bare LF byte(s)")
                    ok = False
        for member, rel in internal.items():
            if member not in names:
                lines.append(f"skip: {member} (legacy member not in this package)")
                continue
            inner = sha256_bytes(archive.read(member))
            source = sha256_file(share / rel)
            if inner != source:
                lines.append(f"FAIL {rel} hash mismatch zip={inner} source={source}")
                ok = False
            else:
                lines.append(f"OK {rel} {inner}")
    digest = sha256_file(zip_path)
    lines.append(f"{'OK' if ok else 'FAIL'}: {len(names)} members, zip sha256 {digest}")
    return {"ok": ok, "lines": lines, "sha256": digest, "members": len(names)}


# ---------------------------------------------------------------------------
# roundtrip (sandboxed check/apply/rollback gate)
# ---------------------------------------------------------------------------

def _tally(lines: Iterable[str]) -> tuple[int, list[str], int]:
    lines = list(lines)
    ok = sum(1 for line in lines if line.startswith("OK"))
    fails = [line for line in lines if line.startswith("FAIL")]
    notes = sum(1 for line in lines if "companion" in line)
    return ok, fails, notes


def roundtrip(
    app_root: Path,
    *,
    modules_root: Path | None = None,
    manifest_path: Path | None = None,
    keep: bool = False,
    workdir: Path | None = None,
) -> dict[str, Any]:
    """Run the full apply gate on a COPY of a Fluxer install.

    The source ``app_root`` is only read. A temp sandbox holds the copy and the
    modules copy; ``FLUXER_MODULES_DIR`` points the engine at the sandbox so
    the real ``%APPDATA%\\fluxer\\modules`` is never opened.
    """
    from . import engine

    app_root = Path(app_root)
    modules_root = Path(modules_root) if modules_root is not None else default_modules_root()
    manifest_path = Path(manifest_path) if manifest_path is not None else manifest_path_for(repo_root())
    if not (app_root / "resources").is_dir():
        raise ValueError(f"not a Fluxer install root (no resources/): {app_root}")
    if not manifest_path.is_file():
        raise ValueError(f"manifest not found: {manifest_path}")

    sandbox = Path(tempfile.mkdtemp(prefix="fluxer-roundtrip-", dir=str(workdir) if workdir else None))
    lines: list[str] = [f"sandbox {sandbox}", f"copying {app_root}"]
    app = sandbox / "app"
    shutil.copytree(app_root, app)
    modules = sandbox / "modules"
    if modules_root.is_dir():
        shutil.copytree(modules_root, modules)
    else:
        modules.mkdir(parents=True)

    previous = os.environ.get("FLUXER_MODULES_DIR")
    os.environ["FLUXER_MODULES_DIR"] = str(modules)
    ok = True
    report: dict[str, Any] = {"ok": False, "sandbox": str(sandbox), "lines": lines}
    try:
        check1 = engine.check(app, manifest_path)
        ok_count, fails, notes = _tally(check1)
        lines.append(f"check  #1: {ok_count} OK, {len(fails)} FAIL, {notes} companion note(s)")
        for fail in fails[:10]:
            lines.append("  " + fail)
        if fails:
            report["lines"] = lines
            return report

        apply1 = engine.apply(app, manifest_path)
        applied_line = apply1[-1] if apply1 else ""
        m = re.search(r"APPLIED (\d+)", applied_line)
        applied1 = int(m.group(1)) if m else -1
        lines.append(f"apply  #1: {applied_line}")
        if applied1 < 0:
            ok = False

        if applied1 == 0:
            lines.append("already fully patched: apply is a no-op (idempotent), so there is nothing to roll back; "
                         "pass --app pointing at a pristine Fluxer install for the full check/apply/rollback gate")
            report["lines"] = lines
            lines.append("ROUNDTRIP OK" if ok else "ROUNDTRIP FAILED")
            report["ok"] = ok
            return report

        check2 = engine.check(app, manifest_path)
        ok_count, fails, notes = _tally(check2)
        lines.append(f"check  #2: {ok_count} OK, {len(fails)} FAIL, {notes} companion note(s)")
        for fail in fails[:10]:
            lines.append("  " + fail)
        if fails:
            ok = False

        apply2 = engine.apply(app, manifest_path)
        applied_line2 = apply2[-1] if apply2 else ""
        lines.append(f"apply  #2: {applied_line2}")
        if "APPLIED 0 patch(es)" not in applied_line2:
            lines.append("  note: second apply was not a no-op")
            ok = False

        try:
            rolled = engine.rollback(app)
            lines.append(f"rollback: {rolled}")
        except RuntimeError as error:
            lines.append(f"rollback: FAILED ({error})")
            ok = False

        check3 = engine.check(app, manifest_path)
        ok_count, fails, notes = _tally(check3)
        lines.append(f"check  #3 (after rollback): {ok_count} OK, {len(fails)} FAIL, {notes} companion note(s)")
        for fail in fails[:10]:
            lines.append("  " + fail)
        if fails:
            ok = False
    except Exception as error:  # surfaced instead of a traceback for humans
        lines.append(f"FAILED: {error}")
        ok = False
    finally:
        if previous is None:
            os.environ.pop("FLUXER_MODULES_DIR", None)
        else:
            os.environ["FLUXER_MODULES_DIR"] = previous
        if not keep:
            shutil.rmtree(sandbox, ignore_errors=True)
        else:
            lines.append(f"kept sandbox: {sandbox}")
    report["ok"] = ok
    lines.append("ROUNDTRIP OK" if ok else "ROUNDTRIP FAILED")
    return report


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m fluxer_patch_bridge.dev",
        description="Developer tools for FluxerPatchBridge (see AGENTS.md).",
    )
    parser.add_argument("--root", type=Path, default=None,
                        help="project root (default: the checkout containing this package)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("inspect", help="manifest summary and structural checks")
    p.add_argument("--manifest", type=Path, default=None, help="manifest to inspect (default: root manifest)")

    p = sub.add_parser("anchors", help="per-patch health vs a renderer tree")
    p.add_argument("--manifest", type=Path, default=None)
    p.add_argument("--renderer", type=Path, default=None,
                   help="pristine bundled renderer tree (default: the local Fluxer install)")
    p.add_argument("--app", type=Path, default=None,
                   help="Fluxer root holding resources/app.asar (default: alongside --renderer, or local install)")
    p.add_argument("--no-asar", action="store_true", help="skip app.asar checks")

    p = sub.add_parser("repin", help="re-pin replace chains onto a renderer tree (dry-run by default)")
    p.add_argument("--manifest", type=Path, default=None)
    p.add_argument("--renderer", type=Path, default=None)
    p.add_argument("--share-manifest", type=Path, default=None,
                   help="also write the CRLF manifest at this path (default with --write: share copy)")
    p.add_argument("--write", action="store_true", help="stamp targets and hashes into the manifest")
    p.add_argument("--build", default=None, help="override target.renderer_build")

    p = sub.add_parser("test", help="run pytest + node tests/*.cjs")
    p.add_argument("--no-py", action="store_true")
    p.add_argument("--no-js", action="store_true")
    p.add_argument("pytest_args", nargs="*", help="extra args passed to pytest (after --)")

    p = sub.add_parser("build", help="build a release zip from the share folder")
    p.add_argument("--version", default=None)
    p.add_argument("--out", type=Path, default=None)

    p = sub.add_parser("verify-zip", help="verify a release zip against the share folder")
    p.add_argument("zip", nargs="?", type=Path, default=None)
    p.add_argument("--share", type=Path, default=None)

    p = sub.add_parser("sync-share", help="check/--write package files + manifest into the share folder")
    p.add_argument("--write", action="store_true")

    p = sub.add_parser("roundtrip", help="sandboxed check/apply/rollback gate on a COPY of an install")
    p.add_argument("--app", type=Path, default=None, help="Fluxer install root (default: local Fluxer)")
    p.add_argument("--modules", type=Path, default=None, help="modules store (default: %%APPDATA%%\\fluxer\\modules)")
    p.add_argument("--manifest", type=Path, default=None)
    p.add_argument("--keep", action="store_true", help="keep the sandbox dir for inspection")
    p.add_argument("--workdir", type=Path, default=None, help="parent dir for the sandbox")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    root = repo_root(args.root)
    try:
        if args.command == "inspect":
            summary = inspect_manifest(args.manifest or manifest_path_for(root))
            print("\n".join(format_inspect(summary)))
            return 0 if not (summary["duplicates"] or summary["missing_payloads"] or summary["bad_assets"]) \
                and summary["count"] == summary["declared_count"] else 1

        if args.command == "anchors":
            manifest = args.manifest or manifest_path_for(root)
            app = args.app or (args.renderer.parents[3] if args.renderer and len(args.renderer.parents) > 3 else default_app_root())
            renderer = args.renderer or bundled_renderer(app)
            report = anchors_report(manifest, renderer, None if args.no_asar else app)
            print("\n".join(format_anchors(report)))
            return 0 if report["summary"]["fail"] == 0 else 1

        if args.command == "repin":
            manifest = args.manifest or manifest_path_for(root)
            app = default_app_root()
            renderer = args.renderer or bundled_renderer(app)
            share_manifest = args.share_manifest
            if share_manifest is None and args.write:
                candidate = share_dir(root) / MANIFEST_REL
                if candidate.resolve() != manifest.resolve() and share_dir(root) != root.resolve():
                    share_manifest = candidate
            result = repin_manifest(manifest, renderer, write=args.write,
                                    share_manifest=share_manifest, build=args.build)
            print("\n".join(result["lines"]))
            return 0 if result["ok"] else 1

        if args.command == "test":
            report = run_tests(root, python=not args.no_py, js=not args.no_js, pytest_args=args.pytest_args)
            for item in report["results"]:
                print(f"{'PASS' if item['ok'] else 'FAIL'} {item['name']}")
                if not item["ok"]:
                    for line in item["tail"]:
                        print("    " + line[:200])
            return 0 if report["ok"] else 1

        if args.command == "build":
            info = build_zip(root, args.version, args.out)
            print(f"zip {info['zip']} files={info['files']} bytes={info['bytes']} sha256={info['sha256']}")
            return 0

        if args.command == "verify-zip":
            share = args.share or share_dir(root)
            zip_path = args.zip
            if zip_path is None:
                version = read_version(share)
                zip_path = (root / f"FluxerPatchBridge-{version}.zip") if version else None
            if not zip_path or not Path(zip_path).is_file():
                parser.error("verify-zip needs a zip path (and README.bat VERSION for the default)")
            report = verify_zip(zip_path, share)
            print("\n".join(report["lines"]))
            return 0 if report["ok"] else 1

        if args.command == "sync-share":
            rows = sync_share(root, write=args.write)
            for rel, state, detail in rows:
                print(f"{state:<8} {rel}" + (f" ({detail})" if detail else ""))
            bad = [row for row in rows if row[1] in ("stale", "missing", "error")]
            if args.write:
                bad = [row for row in rows if row[1] in ("error",)]
            if bad and not args.write:
                print("share is out of date — rerun with --write")
            return 1 if any(row[1] in ("error",) for row in rows) or (bad and not args.write) else 0

        if args.command == "roundtrip":
            app = args.app or default_app_root()
            report = roundtrip(app, modules_root=args.modules, manifest_path=args.manifest, keep=args.keep,
                               workdir=args.workdir)
            print("\n".join(report["lines"]))
            return 0 if report["ok"] else 1
    except (OSError, ValueError, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
