"""Pure-stdlib reader/writer for Electron asar archives.

The archive format is a Chromium Pickle carrying a JSON header followed by the
concatenated contents of every packed file.  Nothing here depends on Node.js,
npm or Electron, so the slim build runs on a stock Python install.
"""

from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path
from typing import Any, Iterator


BLOCK_SIZE = 4 * 1024 * 1024  # Electron's asar integrity block size


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def integrity_for(data: bytes) -> dict[str, Any]:
    blocks = [_sha256(data[i:i + BLOCK_SIZE]) for i in range(0, len(data), BLOCK_SIZE)] or [_sha256(b"")]
    return {
        "algorithm": "SHA256",
        "hash": _sha256(data),
        "blockSize": BLOCK_SIZE,
        "blocks": blocks,
    }


class Archive:
    """A parsed asar archive: header tree plus the packed payload bytes."""

    def __init__(self, header: dict[str, Any], payload: bytes) -> None:
        self.header = header
        self.payload = payload

    @classmethod
    def read(cls, path: Path) -> "Archive":
        data = Path(path).read_bytes()
        if len(data) < 16:
            raise ValueError(f"not an asar archive: {path}")
        size_payload, header_size = struct.unpack_from("<II", data, 0)
        inner_payload, json_size = struct.unpack_from("<II", data, 8)
        if size_payload != 4 or header_size < 8 or inner_payload + 4 > header_size:
            raise ValueError(f"unsupported asar header layout: {path}")
        header = json.loads(data[16:16 + json_size].decode("utf-8"))
        if not isinstance(header, dict) or not isinstance(header.get("files"), dict):
            raise ValueError(f"asar header has no files table: {path}")
        base = 8 + header_size
        return cls(header, data[base:])

    def iter_entries(self) -> Iterator[tuple[str, dict[str, Any]]]:
        """Yield (path, entry) for every file, packed or unpacked."""

        def walk(node: dict[str, Any], prefix: str) -> Iterator[tuple[str, dict[str, Any]]]:
            for name, entry in node.get("files", {}).items():
                path = f"{prefix}/{name}" if prefix else name
                if "files" in entry:
                    yield from walk(entry, path)
                else:
                    yield path, entry

        yield from walk(self.header, "")

    def data_for(self, entry: dict[str, Any]) -> bytes:
        if entry.get("unpacked"):
            raise ValueError("unpacked entries do not live inside the archive")
        offset = int(entry.get("offset", 0))
        size = int(entry.get("size", 0))
        return self.payload[offset:offset + size]

    def verify_integrity(self) -> list[str]:
        """Return problems for packed entries whose bytes fail their hash."""
        problems = []
        for path, entry in self.iter_entries():
            if entry.get("unpacked"):
                continue
            declared = entry.get("integrity")
            if not declared:
                continue
            data = self.data_for(entry)
            actual = integrity_for(data)
            if actual["hash"] != declared.get("hash") or actual["blocks"] != declared.get("blocks"):
                problems.append(path)
        return problems


def _packed_entry(data: bytes) -> dict[str, Any]:
    return {"size": len(data), "offset": "0", "integrity": integrity_for(data)}


def replace_in_archive(archive: Archive, changes: dict[str, list[dict[str, Any]]]) -> bytes:
    """Return a rebuilt archive with UTF-8 text replacements applied to packed files.

    ``changes`` maps an archive-internal path to a list of
    ``{"old": str, "new": str, "old_count": int | None}`` replacements.  Every
    replacement must match exactly the expected number of times, so a patch
    cannot silently hit the wrong code.
    """
    entries = dict(archive.iter_entries())
    new_packed: dict[str, bytes] = {}
    unpacked: dict[str, dict[str, Any]] = {}
    for path, entry in entries.items():
        if entry.get("unpacked"):
            unpacked[path] = entry
        elif path in changes:
            text = archive.data_for(entry).decode("utf-8")
            for change in changes[path]:
                old = change.get("old")
                new = change.get("new")
                if not isinstance(old, str) or not old or not isinstance(new, str):
                    raise ValueError(f"invalid replacement for {path}")
                occurrences = text.count(old)
                expected = change.get("old_count")
                if occurrences == 0:
                    raise ValueError(f"replacement text was not found in {path}: {old[:80]!r}")
                if expected is not None and occurrences != int(expected):
                    raise ValueError(
                        f"expected {expected} occurrence(s) in {path}, found {occurrences}: {old[:80]!r}"
                    )
                text = text.replace(old, new)
            new_packed[path] = text.encode("utf-8")
        else:
            new_packed[path] = archive.data_for(entry)
    return build_archive(new_packed, unpacked)


def build_archive(packed: dict[str, bytes], unpacked: dict[str, dict[str, Any]]) -> bytes:
    """Assemble a complete asar archive from packed and unpacked entries.

    ``packed`` maps archive paths to bytes.  ``unpacked`` maps archive paths to
    the original header entry (its size and integrity describe the file that
    already sits in ``app.asar.unpacked`` on disk and must not change).
    """
    root: dict[str, Any] = {"files": {}}
    blob = bytearray()

    def place(path: str) -> dict[str, Any]:
        parts = path.split("/")
        node = root
        for part in parts[:-1]:
            child = node["files"].setdefault(part, {"files": {}})
            if "files" not in child:
                raise ValueError(f"path collides with a file: {path}")
            node = child
        return node["files"]

    for path in sorted(packed):
        data = packed[path]
        entry = _packed_entry(data)
        entry["offset"] = str(len(blob))
        blob += data
        place(path)[path.split("/")[-1]] = entry

    for path in sorted(unpacked):
        entry = dict(unpacked[path])
        entry["unpacked"] = True
        place(path)[path.split("/")[-1]] = entry

    def sort_tree(node: dict[str, Any]) -> dict[str, Any]:
        files = node.get("files", {})
        ordered = {}
        for name in sorted(files):
            child = files[name]
            if "files" in child:
                sort_tree(child)
            ordered[name] = child
        node["files"] = ordered
        return node

    sort_tree(root)
    json_bytes = json.dumps(root, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    pad = (4 - ((4 + len(json_bytes)) % 4)) % 4
    inner_payload = 4 + len(json_bytes) + pad
    header_size = 4 + inner_payload
    header = struct.pack("<4I", 4, header_size, inner_payload, len(json_bytes))
    return header + json_bytes + b"\0" * pad + bytes(blob)
