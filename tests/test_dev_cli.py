"""Tests for the developer CLI (fluxer_patch_bridge.dev)."""
from __future__ import annotations

import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path

import pytest

from fluxer_patch_bridge import dev

PREFIX = "@module:fluxer_renderer/"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _manifest(patches: list[dict], version: str = "1.0.0") -> dict:
    return {
        "schema": 1,
        "target": {"name": "fluxer", "version": version, "renderer_build": version, "renderer_module": ""},
        "patches": patches,
        "patch_count": len(patches),
    }


def _write_manifest(path: Path, manifest: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(dev.dump_manifest(manifest))
    return path


def _chain_fixture(tmp_path: Path, renderer_text: str) -> tuple[Path, Path, Path]:
    """Two chained replace patches on assets/a.js with correct pins."""
    renderer = tmp_path / "renderer"
    (renderer / "assets").mkdir(parents=True)
    (renderer / "assets" / "a.js").write_text(renderer_text, encoding="utf-8")
    (renderer / "version.json").write_text('{"version": "2.0.0"}', encoding="utf-8")

    mid = renderer_text.replace("const alpha=1;", "const alpha=42;")
    end = mid.replace("const beta=2;", "const beta=3;")
    patches = [
        {
            "id": "alpha", "kind": "replace", "enabled": True,
            "target": PREFIX + "assets/a.js", "signature": "const alpha=1;",
            "replacements": [{"old": "const alpha=1;", "new": "const alpha=42;", "old_count": 1}],
            "sha256": _sha(renderer_text), "post_sha256": _sha(mid),
        },
        {
            "id": "beta", "kind": "replace", "enabled": True,
            "target": PREFIX + "assets/a.js", "signature": "function tick()",
            "replacements": [{"old": "const beta=2;", "new": "const beta=3;", "old_count": 1}],
            "sha256": _sha(mid), "post_sha256": _sha(end),
        },
    ]
    manifest_path = _write_manifest(tmp_path / "patches" / "manifest.json", _manifest(patches))
    return manifest_path, renderer, renderer / "assets" / "a.js"


def test_dump_manifest_formats():
    manifest = _manifest([], version="1.2.3")
    root = dev.dump_manifest(manifest)
    share = dev.dump_manifest(manifest, crlf=True)
    assert b"\r" not in root and not root.endswith(b"\n")
    assert b'"version": "1.2.3"' in root
    assert share.endswith(b"\r\n") and b"\n" not in share.replace(b"\r\n", b"")
    assert json.loads(root) == json.loads(share)


def test_anchors_ready_chain_is_all_ok(tmp_path):
    manifest_path, renderer, _ = _chain_fixture(tmp_path, "const alpha=1;const beta=2;function tick(){return alpha}")
    report = dev.anchors_report(manifest_path, renderer, app_root=None)
    assert report["summary"] == {"ok": 2, "warn": 0, "fail": 0}
    assert [row["id"] for row in report["rows"]] == ["alpha", "beta"]


def test_anchors_flags_stale_pins_after_rebuild(tmp_path):
    manifest_path, renderer, source = _chain_fixture(tmp_path, "const alpha=1;const beta=2;function tick(){return alpha}")
    source.write_text("// rebuild\n" + source.read_text(encoding="utf-8"), encoding="utf-8")
    report = dev.anchors_report(manifest_path, renderer, app_root=None)
    assert report["summary"]["fail"] == 2
    assert "pre-pin stale" in report["rows"][0]["message"]
    assert "blocked by earlier member alpha" in report["rows"][1]["message"]


def test_anchors_recovers_pristine_text_from_a_patched_tree(tmp_path):
    manifest_path, renderer, source = _chain_fixture(tmp_path, "const alpha=1;const beta=2;function tick(){return alpha}")
    patched = "const alpha=42;const beta=3;function tick(){return alpha}"
    source.write_text(patched, encoding="utf-8", newline="")
    report = dev.anchors_report(manifest_path, renderer, app_root=None)
    assert report["summary"]["fail"] == 0
    assert all(row["status"] == "OK" for row in report["rows"])


def test_repin_dry_run_then_write_restamps_pins_and_retargets(tmp_path):
    manifest_path, renderer, source = _chain_fixture(tmp_path, "const alpha=1;const beta=2;function tick(){return alpha}")
    text = source.read_text(encoding="utf-8")
    # New Fluxer build: same anchors, different surrounding code, chunk renamed.
    rebuilt = "// new build\n" + text
    source.unlink()
    (renderer / "assets" / "b.js").write_text(rebuilt, encoding="utf-8", newline="")

    dry = dev.repin_manifest(manifest_path, renderer, write=False)
    assert dry["ok"] and dry["written"] == []
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["patches"][0]["target"].endswith("assets/a.js")

    result = dev.repin_manifest(manifest_path, renderer, write=True)
    assert result["ok"] and len(result["written"]) == 1
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    alpha, beta = manifest["patches"]
    mid = rebuilt.replace("const alpha=1;", "const alpha=42;")
    end = mid.replace("const beta=2;", "const beta=3;")
    assert alpha["target"] == PREFIX + "assets/b.js"
    assert alpha["sha256"] == _sha(rebuilt) and alpha["post_sha256"] == _sha(mid)
    assert beta["sha256"] == _sha(mid) and beta["post_sha256"] == _sha(end)
    assert alpha["sha256_alt"] == [_sha(text)]
    assert manifest["target"]["renderer_build"] == "2.0.0"
    # The manifest must stay in canonical root formatting (LF, no trailing newline).
    raw = manifest_path.read_bytes()
    assert b"\r" not in raw and not raw.endswith(b"\n")

    report = dev.anchors_report(manifest_path, renderer, app_root=None)
    assert report["summary"]["fail"] == 0


def test_repin_reports_missing_anchor_without_touching_manifest(tmp_path):
    manifest_path, renderer, source = _chain_fixture(tmp_path, "const alpha=1;const beta=2;function tick(){return alpha}")
    source.write_text("const alpha=999;const beta=2;function tick(){return alpha}", encoding="utf-8", newline="")
    before = manifest_path.read_bytes()
    result = dev.repin_manifest(manifest_path, renderer, write=True)
    assert not result["ok"]
    assert manifest_path.read_bytes() == before


def test_inspect_detects_missing_payload_and_bad_extension(tmp_path):
    patches = [
        {"id": "a1", "kind": "asset", "target": PREFIX + "assets/x.onnx.z", "file": "rx/x.onnx"},
        {"id": "a2", "kind": "asset", "target": PREFIX + "assets/x.exe", "file": "rx/y.bin"},
        {"id": "a3", "kind": "asset", "target": PREFIX + "assets/x.onnx.z", "file": "rx/present.onnx"},
        {"id": "r1", "kind": "replace", "target": PREFIX + "assets/a.js", "replacements": []},
        {"id": "r1", "kind": "replace", "target": PREFIX + "assets/a.js", "replacements": []},
    ]
    manifest_path = _write_manifest(tmp_path / "patches" / "manifest.json", _manifest(patches))
    (tmp_path / "patches" / "rx").mkdir(parents=True)
    (tmp_path / "patches" / "rx" / "present.onnx").write_bytes(b"payload")
    summary = dev.inspect_manifest(manifest_path)
    assert summary["kinds"] == {"asset": 3, "replace": 2}
    assert ("a1", "rx/x.onnx") in summary["missing_payloads"]
    assert [pid for pid, _ in summary["bad_assets"]] == ["a2"]
    assert "r1" in summary["duplicates"]
    text = "\n".join(dev.format_inspect(summary))
    assert "MANIFEST HAS PROBLEMS" in text and "duplicate patch id: r1" in text


def test_sync_share_check_then_write(tmp_path):
    root = tmp_path
    (root / "fluxer_patch_bridge").mkdir()
    (root / "fluxer_patch_bridge" / "engine.py").write_bytes(b"# engine v2\n")
    manifest = _manifest([{"id": "r1", "kind": "replace", "target": PREFIX + "a.js", "replacements": []}])
    _write_manifest(root / "patches" / "manifest.json", manifest)
    share = root / dev.SHARE_DIR_NAME
    (share / "fluxer_patch_bridge").mkdir(parents=True)
    (share / "fluxer_patch_bridge" / "engine.py").write_bytes(b"# engine v1\n")
    (share / "patches").mkdir()
    (share / "patches" / "manifest.json").write_bytes(dev.dump_manifest(manifest, crlf=True))

    rows = {rel: state for rel, state, _ in dev.sync_share(root, write=False)}
    assert rows["fluxer_patch_bridge/engine.py"] == "stale"
    assert rows["patches/manifest.json"] == "same"

    rows = {rel: state for rel, state, _ in dev.sync_share(root, write=True)}
    assert rows["fluxer_patch_bridge/engine.py"] == "updated"
    checked = {rel: state for rel, state, _ in dev.sync_share(root, write=False)}
    assert all(state == "same" for state in checked.values())
    assert (share / "fluxer_patch_bridge" / "engine.py").read_bytes() == b"# engine v2\n"


def test_build_zip_and_verify_zip(tmp_path):
    root = tmp_path
    share = root / dev.SHARE_DIR_NAME
    (share / "fluxer_patch_bridge").mkdir(parents=True)
    (share / "patches").mkdir()
    (share / "README.bat").write_bytes(b'@echo off\r\nset "VERSION=9.9.9"\r\necho hi\r\n')
    (share / "fluxer_patch_bridge" / "engine.py").write_bytes(b"print('engine')\n")
    manifest = _manifest([])
    (share / "patches" / "manifest.json").write_bytes(dev.dump_manifest(manifest, crlf=True))

    info = dev.build_zip(root)
    assert info["version"] == "9.9.9" and info["files"] == 3
    assert info["zip"].name == "FluxerPatchBridge-9.9.9.zip"
    report = dev.verify_zip(info["zip"], share)
    assert report["ok"], report["lines"]

    with zipfile.ZipFile(info["zip"], "a") as archive:
        archive.writestr(dev.SHARE_DIR_NAME + "/extra.txt", "x")
    bad = dev.verify_zip(info["zip"], share)
    assert not bad["ok"]
    assert any("extra" in line for line in bad["lines"])


def test_build_zip_normalises_text_members_to_crlf(tmp_path):
    root = tmp_path
    share = root / dev.SHARE_DIR_NAME
    share.mkdir(parents=True)
    (share / "README.bat").write_bytes(b'set "VERSION=1.0"\nline\n')
    info = dev.build_zip(root)
    with zipfile.ZipFile(info["zip"]) as archive:
        data = archive.read(dev.SHARE_DIR_NAME + "/README.bat")
    assert b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")


def test_default_paths_are_windows_installs(monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\X\AppData\Local")
    monkeypatch.setenv("APPDATA", r"C:\Users\X\AppData\Roaming")
    assert dev.default_app_root() == Path(r"C:\Users\X\AppData\Local\fluxer_desktop\current")
    assert dev.bundled_renderer(dev.default_app_root()) == Path(
        r"C:\Users\X\AppData\Local\fluxer_desktop\current\resources\app.asar.unpacked\dist\renderer")
    assert dev.default_modules_root() == Path(r"C:\Users\X\AppData\Roaming\fluxer\modules")


def test_pytest_python_finder_prefers_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("PYTEST_PYTHON", sys.executable)
    exe, hint = dev._pytest_python(tmp_path)
    if hint:
        pytest.skip("current interpreter has no pytest")
    assert Path(exe).name.lower().startswith("python")


def test_pyproject_version_matches_share_readme():
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    version = re.search(r'^version = "([^"]+)"', pyproject, re.M).group(1)
    assert dev.read_version(root / dev.SHARE_DIR_NAME) == version


def test_readme_copies_match_between_root_and_share():
    root = Path(__file__).resolve().parents[1]
    share = root / dev.SHARE_DIR_NAME
    if not share.is_dir():
        pytest.skip("share folder not present")
    for name in ("README.md", "README.bat"):
        assert (root / name).read_bytes() == (share / name).read_bytes(), name


def test_share_mirror_is_in_sync_with_root_package():
    root = Path(__file__).resolve().parents[1]
    if not (root / dev.SHARE_DIR_NAME).is_dir():
        pytest.skip("share folder not present")
    rows = dev.sync_share(root)
    out_of_sync = [(rel, state) for rel, state, _ in rows if state != "same"]
    assert not out_of_sync, "run: python -m fluxer_patch_bridge.dev sync-share --write"
