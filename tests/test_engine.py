import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fluxer_patch_bridge.engine import (
    FLUXER_ASSET_GATE_EXTS,
    apply,
    check,
    rollback,
    sha256,
    _mirror_renderer_asset,
    _restore_transactions,
    _unpacked_renderer_root,
)


def _git_runnable() -> bool:
    try:
        return subprocess.run(["git", "--version"], capture_output=True).returncode == 0
    except OSError:
        return False


class EngineTests(unittest.TestCase):
    def test_empty_manifest_is_safe(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps({"schema": 1, "target": {"name": "fluxer"}, "patches": []}))
            self.assertEqual(apply(root, manifest, dry_run=True), ["DRY RUN: no files changed"])

    @unittest.skipUnless(_git_runnable(), "git cannot be spawned from this interpreter (sandboxed PATH)")
    def test_apply_and_rollback(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "client.js"
            target.write_bytes(b"old\n")
            diff = root / "change.diff"
            diff.write_bytes(b"diff --git a/client.js b/client.js\n--- a/client.js\n+++ b/client.js\n@@ -1 +1 @@\n-old\n+new\n")
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps({"schema": 1, "target": {"name": "fluxer"}, "patches": [{
                "id": "test", "source": "adapter", "target": "client.js",
                "sha256": hashlib.sha256(b"old\n").hexdigest(), "diff": "change.diff"
            }]}))
            self.assertTrue(check(root, manifest)[0].startswith("OK"))
            apply(root, manifest)
            self.assertEqual(target.read_bytes(), b"new\n")
            rollback(root)
            self.assertEqual(target.read_bytes(), b"old\n")


class NewEngineFeatureTests(unittest.TestCase):
    def test_multiple_replacements_and_post_hash(self):
        import tempfile
        from pathlib import Path
        from fluxer_patch_bridge import engine

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "a.js"
            target.write_bytes(b"alpha=1\nbeta=2\n")
            manifest = root / "m.json"
            manifest.write_text(json.dumps({
                "schema": 1, "target": {"name": "fluxer"}, "patches": [{
                    "id": "multi", "source": "test", "target": "a.js",
                    "sha256": engine.sha256(target), "kind": "replace",
                    "replacements": [
                        {"old": "alpha=1", "new": "alpha=10", "old_count": 1},
                        {"old": "beta=2", "new": "beta=20", "old_count": 1},
                    ],
                    "post_sha256": hashlib.sha256(b"alpha=10\nbeta=20\n").hexdigest(),
                }],
            }), encoding="utf-8")
            engine.apply(root, manifest)
            self.assertEqual(target.read_bytes(), b"alpha=10\nbeta=20\n")
            self.assertTrue(check(root, manifest)[0].endswith("already applied"))
            engine.rollback(root)
            self.assertEqual(target.read_bytes(), b"alpha=1\nbeta=2\n")

    def test_asar_replace_roundtrip(self):
        import tempfile
        from pathlib import Path
        from fluxer_patch_bridge import engine
        from fluxer_patch_bridge.asar import Archive, build_archive

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "resources").mkdir()
            archive_path = root / "resources" / "app.asar"
            original = build_archive({"dist/main/x.js": b"fce=[1,2];\n", "dist/main/y.js": b"keep\n"}, {})
            archive_path.write_bytes(original)
            patched = build_archive({"dist/main/x.js": b"fce=[1];\n", "dist/main/y.js": b"keep\n"}, {})
            manifest = root / "m.json"
            manifest.write_text(json.dumps({
                "schema": 1, "target": {"name": "fluxer"}, "patches": [{
                    "id": "asar", "source": "test", "target": "resources/app.asar",
                    "sha256": hashlib.sha256(original).hexdigest(), "kind": "asar-replace",
                    "inner": "dist/main/x.js",
                    "replacements": [{"old": "fce=[1,2];", "new": "fce=[1];", "old_count": 1}],
                    "post_sha256": hashlib.sha256(patched).hexdigest(),
                }],
            }), encoding="utf-8")
            engine.apply(root, manifest)
            self.assertEqual(archive_path.read_bytes(), patched)
            arc = Archive.read(archive_path)
            self.assertEqual(arc.verify_integrity(), [])
            self.assertIn(b"fce=[1];", arc.data_for(dict(arc.iter_entries())["dist/main/x.js"]))
            engine.rollback(root)
            self.assertEqual(archive_path.read_bytes(), original)

    def test_launcher_env_lines(self):
        import tempfile
        from pathlib import Path
        from fluxer_patch_bridge import engine

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "Fluxer.exe"
            exe.write_bytes(b"exe")
            manifest = root / "m.json"
            manifest.write_text(json.dumps({
                "schema": 1, "target": {"name": "fluxer"}, "patches": [{
                    "id": "launcher", "source": "test", "target": "Fluxer.exe",
                    "sha256": engine.sha256(exe), "kind": "launcher",
                    "output": "Launch.bat", "arguments": ["--flag"],
                    "env": {"FLUXER_STREAMING_GPU_SCHEDULING_PRIORITY": "off"},
                }],
            }), encoding="utf-8")
            engine.apply(root, manifest)
            text = (root / "Launch.bat").read_text(encoding="utf-8")
            self.assertIn('set "FLUXER_STREAMING_GPU_SCHEDULING_PRIORITY=off"', text)
            self.assertIn('start "" "%~dp0Fluxer.exe" --flag', text)
            engine.rollback(root)
            self.assertFalse((root / "Launch.bat").exists())


class SignatureRemapTests(unittest.TestCase):
    """Renderer updates rename content-hashed chunks; the signature field must
    re-resolve the patch onto the new file so check/apply keep working."""

    def _make_store(self, tmp, chunk_name, content):
        import json
        from pathlib import Path
        base = Path(tmp) / "modules"
        committed = "c" * 64
        module = base / "store" / "fluxer_renderer" / committed
        (module / "assets").mkdir(parents=True)
        (module / "assets" / chunk_name).write_text(content, encoding="utf-8")
        (module / ".installed-files.json").write_text(json.dumps({"files": {}}), encoding="utf-8")
        (module / "module.json").write_text(json.dumps(
            {"module": "fluxer_renderer", "files": [
                {"path": f"assets/{chunk_name}", "sha256": hashlib.sha256(content.encode()).hexdigest(),
                 "bytes": len(content)}]}), encoding="utf-8")
        (base / "state.json").write_text(
            json.dumps({"committed": {"fluxer_renderer": committed}, "staged": {}}),
            encoding="utf-8",
        )
        return base, module

    def _manifest(self, root, pinned_chunk, signature, content):
        import hashlib
        import json
        manifest = root / "m.json"
        manifest.write_text(json.dumps({
            "schema": 1,
            "target": {"name": "fluxer", "version": "1"},
            "patches": [{
                "id": "sig-remap", "source": "test",
                "target": f"@module:fluxer_renderer/assets/{pinned_chunk}",
                "sha256": "0" * 64, "kind": "replace",
                "old": "value=1", "new": "value=42", "old_count": 1,
                "signature": signature,
            }],
        }), encoding="utf-8")
        return manifest

    def test_renamed_chunk_is_found_by_signature(self):
        from fluxer_patch_bridge import engine

        content = "value=1;unique_signature_token;value=2;"
        with tempfile.TemporaryDirectory() as tmp:
            base, module = self._make_store(tmp, "newchunk.js", content)
            root = Path(tmp) / "app"
            root.mkdir()
            manifest = self._manifest(root, "oldchunk.js", "unique_signature_token", content)

            orig_modules_root = engine._modules_root
            engine._modules_root = lambda: base
            try:
                messages = engine.check(root, manifest)
                self.assertTrue(
                    any(m.startswith("OK   sig-remap: signature remap") for m in messages),
                    messages,
                )
                self.assertFalse(any(m.startswith("FAIL") for m in messages), messages)

                engine.apply(root, manifest)
                patched = (module / "assets" / "newchunk.js").read_text(encoding="utf-8")
                self.assertIn("value=42", patched)
                engine.rollback(root)
                restored = (module / "assets" / "newchunk.js").read_text(encoding="utf-8")
                self.assertEqual(restored, content)
            finally:
                engine._modules_root = orig_modules_root


if __name__ == "__main__":
    unittest.main()


class ModuleTargetResolutionTests(unittest.TestCase):
    def test_resolves_staged_module_when_no_committed_renderer_exists(self):
        import json
        import tempfile
        from pathlib import Path
        from fluxer_patch_bridge.engine import resolve_target

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "modules"
            root = Path(tmp) / "app"
            root.mkdir()
            staged_hash = "renderer-staged-hash"
            target = base / "store" / "fluxer_renderer" / staged_hash / "index.html"
            target.parent.mkdir(parents=True)
            target.write_text("renderer", encoding="utf-8")
            (base / "state.json").write_text(json.dumps({
                "committed": {}, "staged": {"modules": {"fluxer_renderer": staged_hash}}
            }), encoding="utf-8")

            resolved, module = resolve_target(
                root, "@module:fluxer_renderer/index.html", modules_root=base
            )
            self.assertEqual(resolved, target.resolve())
            self.assertEqual(module["dir"], str(target.parent.resolve()))
            self.assertEqual(module["rel"], "index.html")

    def test_prefers_committed_module_over_staged_module(self):
        import json
        import tempfile
        from pathlib import Path
        from fluxer_patch_bridge.engine import resolve_target

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "modules"
            root = Path(tmp) / "app"
            root.mkdir()
            state = {
                "committed": {"fluxer_renderer": "renderer-committed"},
                "staged": {"modules": {"fluxer_renderer": "renderer-staged"}},
            }
            (base / "state.json").parent.mkdir(parents=True)
            (base / "state.json").write_text(json.dumps(state), encoding="utf-8")

            resolved, _ = resolve_target(
                root, "@module:fluxer_renderer/index.html", modules_root=base
            )
            self.assertEqual(
                resolved,
                (base / "store" / "fluxer_renderer" / "renderer-committed" / "index.html").resolve(),
            )

    def test_missing_committed_and_staged_module_is_actionable(self):
        import json
        import tempfile
        from pathlib import Path
        from fluxer_patch_bridge.engine import resolve_target

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "modules"
            root = Path(tmp) / "app"
            root.mkdir()
            base.mkdir()
            (base / "state.json").write_text(json.dumps({"committed": {}, "staged": {"modules": {}}}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "neither committed nor staged"):
                resolve_target(root, "@module:fluxer_renderer/index.html", modules_root=base)

    def _bundled_root(self, tmp, version="2026.1221.210856"):
        import json
        from pathlib import Path
        from fluxer_patch_bridge.engine import UNPACKED_RENDERER_RELS

        root = Path(tmp) / "app"
        bundled = root.joinpath(*UNPACKED_RENDERER_RELS)
        bundled.mkdir(parents=True, exist_ok=True)
        (bundled / "version.json").write_text(json.dumps({"version": version}), encoding="utf-8")
        (bundled / "index.html").write_text("bundled", encoding="utf-8")
        return root, bundled

    def test_falls_back_to_bundled_renderer_when_module_is_gone(self):
        import json
        import tempfile
        from pathlib import Path
        from fluxer_patch_bridge.engine import resolve_target

        with tempfile.TemporaryDirectory() as tmp:
            root, bundled = self._bundled_root(tmp)
            base = Path(tmp) / "modules"
            base.mkdir()
            # Fluxer retired the renderer module (bundled-renderer-preferred):
            # the store entry is gone, floor still pins the retired hash.
            (base / "state.json").write_text(json.dumps({
                "committed": {"fluxer_grammar_json": "abc"},
                "staged": None,
                "floor": {"fluxer_renderer": "469d58495b2be7c9"},
            }), encoding="utf-8")

            resolved, module = resolve_target(root, "@module:fluxer_renderer/index.html", modules_root=base)
            self.assertEqual(resolved, (bundled / "index.html").resolve())
            self.assertIsNone(module)

    def test_bundled_renderer_wins_when_at_least_as_new_as_module(self):
        import json
        import tempfile
        from pathlib import Path
        from fluxer_patch_bridge.engine import resolve_target

        with tempfile.TemporaryDirectory() as tmp:
            root, bundled = self._bundled_root(tmp, "2026.1221.210856")
            base = Path(tmp) / "modules"
            module = base / "store" / "fluxer_renderer" / "renderer-hash"
            module.mkdir(parents=True)
            (module / "index.html").write_text("module", encoding="utf-8")
            (module / "module.json").write_text(json.dumps({
                "module": "fluxer_renderer", "build_version": "2026.1221.210856", "files": []
            }), encoding="utf-8")
            (base / "state.json").write_text(json.dumps({
                "committed": {"fluxer_renderer": "renderer-hash"}, "staged": None
            }), encoding="utf-8")

            resolved, meta = resolve_target(root, "@module:fluxer_renderer/index.html", modules_root=base)
            self.assertEqual(resolved, (bundled / "index.html").resolve())
            self.assertIsNone(meta)

    def test_module_renderer_wins_when_newer_than_bundled(self):
        import json
        import tempfile
        from pathlib import Path
        from fluxer_patch_bridge.engine import resolve_target

        with tempfile.TemporaryDirectory() as tmp:
            root, _bundled = self._bundled_root(tmp, "2026.1221.210856")
            base = Path(tmp) / "modules"
            module = base / "store" / "fluxer_renderer" / "renderer-hash"
            module.mkdir(parents=True)
            (module / "index.html").write_text("module", encoding="utf-8")
            (module / "module.json").write_text(json.dumps({
                "module": "fluxer_renderer", "build_version": "2026.1222.100000", "files": []
            }), encoding="utf-8")
            (base / "state.json").write_text(json.dumps({
                "committed": {"fluxer_renderer": "renderer-hash"}, "staged": None
            }), encoding="utf-8")

            resolved, meta = resolve_target(root, "@module:fluxer_renderer/index.html", modules_root=base)
            self.assertEqual(resolved, (module / "index.html").resolve())
            self.assertEqual(meta["module"], "fluxer_renderer")
            self.assertEqual(meta["rel"], "index.html")

    def test_bundled_tree_signature_remap_finds_renamed_chunk(self):
        import hashlib
        import json
        import tempfile
        from pathlib import Path
        from fluxer_patch_bridge import engine

        with tempfile.TemporaryDirectory() as tmp:
            root, bundled = self._bundled_root(tmp)
            assets = bundled / "assets"
            assets.mkdir()
            old_sig = "const SIGNATURE_SNIPPET_XYZ = 1;"
            (assets / "newchunk000000000000.js").write_text(old_sig + "var x=1;", encoding="utf-8")
            base = Path(tmp) / "modules"
            base.mkdir()
            (base / "state.json").write_text(json.dumps({"committed": {}, "staged": None}), encoding="utf-8")
            manifest = Path(tmp) / "manifest.json"
            manifest.write_text(json.dumps({
                "schema": 1, "target": {"name": "fluxer"},
                "patches": [{
                    "id": "chunk-remap", "kind": "replace", "enabled": True, "source": "test",
                    "target": "@module:fluxer_renderer/assets/oldchunk000000000000.js",
                    "sha256": "0" * 64, "sha256_alt": [],
                    "signature": old_sig,
                    "replacements": [{"old": "var x=1;", "new": "var x=2;"}],
                }],
            }), encoding="utf-8")

            orig = engine._modules_root
            engine._modules_root = lambda: base
            try:
                lines = engine.check(root, manifest)
                self.assertTrue(any(l.startswith("OK   chunk-remap: signature remap -> newchunk000000000000.js") for l in lines), lines)
                self.assertFalse(any(l.startswith("FAIL") for l in lines), lines)
            finally:
                engine._modules_root = orig


class ReplaceByteExactTests(unittest.TestCase):
    def test_replace_keeps_lf_bytes_and_enforces_old_count(self):
        import tempfile
        from pathlib import Path
        from fluxer_patch_bridge import engine

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "a.js"
            target.write_bytes(b"x=50\nline2\n")
            manifest = root / "m.json"
            manifest.write_text(
                '{"schema":1,"target":{"name":"fluxer","version":"2026.1213.22759"},"patches":[{'
                '"id":"t","source":"test","target":"a.js","sha256":"%s","kind":"replace",'
                '"old":"x=50","new":"x=100","old_count":1}]}' % engine.sha256(target),
                encoding="utf-8",
            )
            engine.apply(root, manifest)
            self.assertEqual(target.read_bytes(), b"x=100\nline2\n")
            engine.rollback(root)
            self.assertEqual(target.read_bytes(), b"x=50\nline2\n")


class ManifestChainTests(unittest.TestCase):
    """Several patches rewrite the same file; each must accept the final state.

    ``check`` treats a file as "already applied" only when its hash is one of
    the patch's post hashes. When patch A and patch B both rewrite one file,
    B's post hash is the file's real state afterwards, so A must list it too or
    every later ``apply`` aborts with a hash mismatch.
    """

    def test_chained_patches_accept_the_terminal_post_state(self):
        from fluxer_patch_bridge.engine import _post_hashes, load_manifest

        manifest = Path(__file__).resolve().parents[1] / "patches" / "manifest.json"
        _data, patches = load_manifest(manifest)
        groups: dict[str, list] = {}
        for patch in patches:
            if patch.enabled and patch.post_sha256:
                groups.setdefault(str(patch.target), []).append(patch)
        for target, group in groups.items():
            posts = {patch.post_sha256 for patch in group}
            pre_states = {
                state
                for patch in group
                for state in [patch.sha256, *(patch.sha256_alt or [])]
            }
            terminal = posts - pre_states
            if len(terminal) != 1:
                continue
            final = terminal.pop()
            for patch in group:
                with self.subTest(target=target, patch=patch.id):
                    self.assertIn(final, _post_hashes(patch))


class ModuleManifestSyncTests(unittest.TestCase):
    def test_resync_updates_declared_bytes_and_sha(self):
        from fluxer_patch_bridge.engine import _resync_module_manifest

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "index.html").write_text("patched content", encoding="utf-8")
            (d / "module.json").write_text(json.dumps({
                "module": "fluxer_renderer",
                "files": [{"path": "index.html", "sha256": "old", "bytes": 3}],
            }), encoding="utf-8")
            _resync_module_manifest(d, ["index.html"])
            entry = json.loads((d / "module.json").read_text(encoding="utf-8"))["files"][0]
            self.assertEqual(entry["bytes"], len("patched content"))
            self.assertEqual(entry["sha256"], hashlib.sha256(b"patched content").hexdigest())

    def test_resync_requires_declared_entry(self):
        from fluxer_patch_bridge.engine import _resync_module_manifest

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "index.html").write_text("x", encoding="utf-8")
            (d / "module.json").write_text(json.dumps({"files": []}), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "does not declare"):
                _resync_module_manifest(d, ["index.html"])

    def test_apply_resyncs_manifest_and_rollback_restores_it(self):
        import os
        from fluxer_patch_bridge import engine

        def _node_runnable() -> bool:
            try:
                return subprocess.run(["node", "--version"], capture_output=True).returncode == 0
            except OSError:
                return False

        if not _node_runnable():
            self.skipTest("node not available")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            base = Path(tmp) / "modules"
            mdir = base / "store" / "fluxer_renderer" / "sha1"
            mdir.mkdir(parents=True)
            root.mkdir()
            (root / "index.html").write_text("head", encoding="utf-8")  # unused fallback
            target = mdir / "index.html"
            target.write_text("head", encoding="utf-8")
            original_doc = {"module": "fluxer_renderer", "files": [
                {"path": "index.html", "sha256": hashlib.sha256(b"head").hexdigest(), "bytes": 4}]}
            (mdir / "module.json").write_text(json.dumps(original_doc), encoding="utf-8")
            (mdir / ".installed-files.json").write_text(json.dumps({"files": {}}), encoding="utf-8")
            (base / "state.json").write_text(json.dumps(
                {"committed": {}, "staged": {"modules": {"fluxer_renderer": "sha1"}}}), encoding="utf-8")
            manifest = root / "m.json"
            manifest.write_text(json.dumps({"schema": 1, "target": {"name": "fluxer"}, "patches": [{
                "id": "inject", "source": "test", "kind": "replace",
                "target": "@module:fluxer_renderer/index.html",
                "sha256": hashlib.sha256(b"head").hexdigest(),
                "replacements": [{"old": "head", "new": "HEAD PATCHED", "old_count": 1}],
                "post_sha256": hashlib.sha256(b"HEAD PATCHED").hexdigest(),
            }]}), encoding="utf-8")
            orig_modules_root = engine._modules_root
            engine._modules_root = lambda: base
            try:
                engine.apply(root, manifest)
                self.assertEqual(target.read_text(encoding="utf-8"), "HEAD PATCHED")
                doc = json.loads((mdir / "module.json").read_text(encoding="utf-8"))
                entry = doc["files"][0]
                self.assertEqual(entry["bytes"], target.stat().st_size)
                self.assertEqual(entry["sha256"], hashlib.sha256(b"HEAD PATCHED").hexdigest())
                rollback_state = json.loads((root / engine.STATE_DIR / engine.STATE_FILE).read_text(encoding="utf-8"))
                self.assertTrue(rollback_state["transactions"][0]["module_manifest_backup"])
                engine.rollback(root)
                self.assertEqual(target.read_bytes(), b"head")
                restored = json.loads((mdir / "module.json").read_text(encoding="utf-8"))
                self.assertEqual(restored["files"][0]["sha256"], hashlib.sha256(b"head").hexdigest())
            finally:
                engine._modules_root = orig_modules_root


class ChainedPatchQueueTests(unittest.TestCase):
    """Patches chained on one file must queue instead of failing check.

    When patch A rewrites a file and patch B rewrites A's result, B cannot
    match its own pre hash while the file still sits at A's pre state. check
    must report B as queued (it applies as soon as A does) instead of a hard
    hash mismatch, and one apply must run the whole chain so rollback can undo
    it as a unit.
    """

    def _chain_fixture(self, root):
        target = root / "a.js"
        target.write_bytes(b"v0\n")
        h = lambda s: hashlib.sha256(s.encode()).hexdigest()
        manifest = root / "m.json"
        patches = []
        prev = "v0\n"
        for i, (old, new) in enumerate([("v0", "v1"), ("v1", "v2"), ("v2", "v3")]):
            nxt = prev.replace(old, new)
            patches.append({
                "id": chr(65 + i), "source": "test", "target": "a.js",
                "sha256": h(prev), "kind": "replace",
                "replacements": [{"old": old, "new": new, "old_count": 1}],
                "post_sha256": h(nxt),
            })
            prev = nxt
        manifest.write_text(json.dumps(
            {"schema": 1, "target": {"name": "fluxer"}, "patches": patches}), encoding="utf-8")
        return target, manifest

    def test_check_queues_chain_and_lifecycle_is_stable(self):
        from fluxer_patch_bridge import engine
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target, manifest = self._chain_fixture(root)

            msgs = engine.check(root, manifest)
            self.assertFalse([m for m in msgs if m.startswith("FAIL")], msgs)
            b_msg = next(m for m in msgs if m.startswith("OK   B:"))
            c_msg = next(m for m in msgs if m.startswith("OK   C:"))
            self.assertIn("queued (applies after A)", b_msg)
            self.assertIn("queued (applies after A, B)", c_msg)

            engine.apply(root, manifest)
            self.assertEqual(target.read_bytes(), b"v3\n")

            # Re-applying is a no-op and must not clobber the rollback point.
            out = engine.apply(root, manifest)
            self.assertTrue(out[-1].startswith("APPLIED 0 patch(es)"), out[-1])
            self.assertEqual(target.read_bytes(), b"v3\n")

            msgs = engine.check(root, manifest)
            self.assertFalse([m for m in msgs if m.startswith("FAIL")], msgs)
            self.assertTrue(all("applied" in m for m in msgs), msgs)

            engine.rollback(root)
            self.assertEqual(target.read_bytes(), b"v0\n")

            engine.apply(root, manifest)
            self.assertEqual(target.read_bytes(), b"v3\n")

    def test_check_is_green_at_every_intermediate_state(self):
        from fluxer_patch_bridge import engine
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target, manifest = self._chain_fixture(root)
            for content in (b"v0\n", b"v1\n", b"v2\n", b"v3\n"):
                target.write_bytes(content)
                msgs = engine.check(root, manifest)
                self.assertFalse([m for m in msgs if m.startswith("FAIL")], (content, msgs))

    def test_chained_module_backups_do_not_overwrite_each_other(self):
        """Each transaction needs its own backup slot.

        When two patches rewrite the same module file in one apply, a shared
        backup path lets the second patch's copy overwrite the first's, so
        rollback restores an intermediate state instead of the original.
        """
        from fluxer_patch_bridge import engine

        def _node_runnable() -> bool:
            try:
                return subprocess.run(["node", "--version"], capture_output=True).returncode == 0
            except OSError:
                return False

        if not _node_runnable():
            self.skipTest("node not available")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            base = Path(tmp) / "modules"
            mdir = base / "store" / "fluxer_renderer" / "sha1"
            mdir.mkdir(parents=True)
            root.mkdir()
            target = mdir / "index.html"
            target.write_text("v0", encoding="utf-8")
            (mdir / "module.json").write_text(json.dumps({"module": "fluxer_renderer", "files": [
                {"path": "index.html", "sha256": hashlib.sha256(b"v0").hexdigest(), "bytes": 2}]}),
                encoding="utf-8")
            (mdir / ".installed-files.json").write_text(json.dumps({"files": {}}), encoding="utf-8")
            (base / "state.json").write_text(json.dumps(
                {"committed": {}, "staged": {"modules": {"fluxer_renderer": "sha1"}}}), encoding="utf-8")
            h = lambda s: hashlib.sha256(s.encode()).hexdigest()
            manifest = root / "m.json"
            manifest.write_text(json.dumps({"schema": 1, "target": {"name": "fluxer"}, "patches": [
                {"id": "one", "source": "test", "kind": "replace",
                 "target": "@module:fluxer_renderer/index.html", "sha256": h("v0"),
                 "replacements": [{"old": "v0", "new": "v1", "old_count": 1}],
                 "post_sha256": h("v1")},
                {"id": "two", "source": "test", "kind": "replace",
                 "target": "@module:fluxer_renderer/index.html", "sha256": h("v1"),
                 "replacements": [{"old": "v1", "new": "v2", "old_count": 1}],
                 "post_sha256": h("v2")},
            ]}), encoding="utf-8")
            orig_modules_root = engine._modules_root
            engine._modules_root = lambda: base
            try:
                engine.apply(root, manifest)
                self.assertEqual(target.read_text(encoding="utf-8"), "v2")
                engine.rollback(root)
                self.assertEqual(target.read_text(encoding="utf-8"), "v0")
            finally:
                engine._modules_root = orig_modules_root


class RealManifestChainContinuityTests(unittest.TestCase):
    """Every same-target patch group must form a continuous hash chain.

    Each patch's pre hash must accept the state produced by the previous patch
    on the same target (or be the group's initial state), and every hash-rewriting
    patch must declare a post hash so the next link can follow.
    """

    def test_groups_form_continuous_chains(self):
        from fluxer_patch_bridge.engine import _patch_pre_states, load_manifest

        manifest = Path(__file__).resolve().parents[1] / "patches" / "manifest.json"
        _data, patches = load_manifest(manifest)
        groups: dict[str, list] = {}
        for patch in patches:
            if patch.enabled and patch.kind in ("replace", "asar-replace"):
                groups.setdefault(str(patch.target), []).append(patch)
        for target, group in groups.items():
            state = None
            for patch in group:
                with self.subTest(target=target, patch=patch.id):
                    if state is None:
                        state = patch.sha256
                    self.assertIn(state, _patch_pre_states(patch))
                    self.assertIsNotNone(patch.post_sha256, "chain member lacks post_sha256")
                    state = patch.post_sha256


class AssetPatchTests(unittest.TestCase):
    """kind=asset installs a payload file into the module (or app root)."""

    def _node_runnable(self) -> bool:
        try:
            return subprocess.run(["node", "--version"], capture_output=True).returncode == 0
        except OSError:
            return False

    def _make_store(self, tmp: Path):
        root = tmp / "app"
        base = tmp / "modules"
        mdir = base / "store" / "fluxer_renderer" / "sha1"
        (mdir / "assets").mkdir(parents=True)
        root.mkdir()
        old = b"// old asset\n"
        (mdir / "assets" / "old.js").write_bytes(old)
        doc = {"module": "fluxer_renderer", "files": [
            {"path": "assets/old.js", "sha256": hashlib.sha256(old).hexdigest(), "bytes": len(old)},
        ]}
        (mdir / "module.json").write_text(json.dumps(doc), encoding="utf-8")
        (mdir / ".installed-files.json").write_text(json.dumps({"files": {}}), encoding="utf-8")
        (base / "state.json").write_text(json.dumps(
            {"committed": {"fluxer_renderer": "sha1"}, "staged": {}}), encoding="utf-8")
        return root, base, mdir

    def _asset_patch(self, patch_id, data: bytes, target: str, **extra):
        payload = self.tmp / "rx" / f"{patch_id}.bin"
        payload.parent.mkdir(parents=True, exist_ok=True)
        payload.write_bytes(data)
        patch = {
            "id": patch_id, "source": "test", "kind": "asset",
            "description": "asset " + patch_id, "target": target,
            "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data),
            "file": f"rx/{patch_id}.bin",
        }
        patch.update(extra)
        return patch

    def _manifest(self, root: Path, patches: list) -> Path:
        manifest = self.tmp / "m.json"
        manifest.write_text(json.dumps(
            {"schema": 1, "target": {"name": "fluxer"}, "patches": patches}), encoding="utf-8")
        return manifest

    def _with_store(self, patches_builder):
        from fluxer_patch_bridge import engine
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            self.tmp = tmp
            root, base, mdir = self._make_store(tmp)
            orig = engine._modules_root
            engine._modules_root = lambda: base
            try:
                patches_builder(root, base, mdir)
            finally:
                engine._modules_root = orig

    def test_new_module_asset_is_installed_upserted_and_rolled_back(self):
        if not self._node_runnable():
            self.skipTest("node not available")
        from fluxer_patch_bridge import engine

        def body(root, base, mdir):
            data = b"self.onmessage=()=>{};\n"
            patch = self._asset_patch("rx-new", data, "@module:fluxer_renderer/assets/rx-new.js", upsert=True)
            manifest = self._manifest(root, [patch])
            msgs = engine.check(root, manifest)
            self.assertTrue(any(m.startswith("OK   rx-new: asset rx-new") for m in msgs), msgs)
            engine.apply(root, manifest)
            target = mdir / "assets" / "rx-new.js"
            self.assertEqual(target.read_bytes(), data)
            doc = json.loads((mdir / "module.json").read_text(encoding="utf-8"))
            entry = next(e for e in doc["files"] if e["path"] == "assets/rx-new.js")
            self.assertEqual(entry["sha256"], hashlib.sha256(data).hexdigest())
            self.assertEqual(entry["bytes"], len(data))
            installed = json.loads((mdir / ".installed-files.json").read_text(encoding="utf-8"))
            self.assertIn("assets/rx-new.js", installed["files"])
            self.assertIn("already applied", engine.check(root, manifest)[0])
            engine.rollback(root)
            self.assertFalse(target.exists())
            doc = json.loads((mdir / "module.json").read_text(encoding="utf-8"))
            self.assertFalse([e for e in doc["files"] if e["path"] == "assets/rx-new.js"])
            installed = json.loads((mdir / ".installed-files.json").read_text(encoding="utf-8"))
            self.assertNotIn("assets/rx-new.js", installed["files"])

        self._with_store(body)

    def test_new_module_file_needs_upsert_flag(self):
        from fluxer_patch_bridge import engine

        def body(root, base, mdir):
            patch = self._asset_patch("rx-new", b"x\n", "@module:fluxer_renderer/assets/rx-new.js")
            manifest = self._manifest(root, [patch])
            msgs = engine.check(root, manifest)
            self.assertTrue(any(m.startswith("FAIL rx-new:") and "upsert" in m for m in msgs), msgs)
            with self.assertRaises(RuntimeError):
                engine.apply(root, manifest)
            self.assertFalse((mdir / "assets" / "rx-new.js").exists())

        self._with_store(body)

    def test_asset_replaces_declared_module_file_and_rollback_restores_bytes(self):
        if not self._node_runnable():
            self.skipTest("node not available")
        from fluxer_patch_bridge import engine

        def body(root, base, mdir):
            data = b"// new asset\n"
            patch = self._asset_patch("rx-old", data, "@module:fluxer_renderer/assets/old.js")
            manifest = self._manifest(root, [patch])
            msgs = engine.check(root, manifest)
            self.assertTrue(any(m.startswith("OK   rx-old:") and "replaces existing file" in m for m in msgs), msgs)
            engine.apply(root, manifest)
            target = mdir / "assets" / "old.js"
            self.assertEqual(target.read_bytes(), data)
            doc = json.loads((mdir / "module.json").read_text(encoding="utf-8"))
            self.assertEqual(len(doc["files"]), 1)
            entry = doc["files"][0]
            self.assertEqual(entry["sha256"], hashlib.sha256(data).hexdigest())
            engine.rollback(root)
            self.assertEqual(target.read_bytes(), b"// old asset\n")
            doc = json.loads((mdir / "module.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["files"][0]["sha256"], hashlib.sha256(b"// old asset\n").hexdigest())

        self._with_store(body)

    def test_asset_into_app_root_installs_and_rolls_back(self):
        from fluxer_patch_bridge import engine

        def body(root, base, mdir):
            data = b"root payload\n"
            patch = self._asset_patch("rx-root", data, "assets/rx-root.txt")
            manifest = self._manifest(root, [patch])
            engine.apply(root, manifest)
            target = root / "assets" / "rx-root.txt"
            self.assertEqual(target.read_bytes(), data)
            engine.rollback(root)
            self.assertFalse(target.exists())

        self._with_store(body)

    def test_asset_payload_hash_mismatch_is_reported(self):
        from fluxer_patch_bridge import engine

        def body(root, base, mdir):
            patch = self._asset_patch("rx-bad", b"good\n", "@module:fluxer_renderer/assets/rx-bad.js", upsert=True)
            patch["sha256"] = "0" * 64
            manifest = self._manifest(root, [patch])
            msgs = engine.check(root, manifest)
            self.assertTrue(any(m.startswith("FAIL rx-bad:") and "payload hash mismatch" in m for m in msgs), msgs)
            with self.assertRaises(RuntimeError):
                engine.apply(root, manifest)

        self._with_store(body)

    def test_renderer_asset_with_ungated_extension_is_rejected(self):
        from fluxer_patch_bridge import engine

        def body(root, base, mdir):
            patch = self._asset_patch(
                "rx-states", b"\x78\x9cstate", "@module:fluxer_renderer/assets/rx-dfn-states.bin.z", upsert=True
            )
            manifest = self._manifest(root, [patch])
            msgs = engine.check(root, manifest)
            self.assertTrue(
                any(m.startswith("FAIL rx-states:") and "asset gate" in m and ".bin" in m for m in msgs), msgs
            )
            with self.assertRaises(RuntimeError):
                engine.apply(root, manifest)

        self._with_store(body)

    def test_renderer_asset_with_gated_extension_is_accepted(self):
        from fluxer_patch_bridge import engine

        def body(root, base, mdir):
            patch = self._asset_patch(
                "rx-states", b"\x78\x9cstate", "@module:fluxer_renderer/assets/rx-dfn-states.onnx.z", upsert=True
            )
            manifest = self._manifest(root, [patch])
            msgs = engine.check(root, manifest)
            self.assertTrue(any(m.startswith("OK") and m.split()[1].startswith("rx-states") for m in msgs), msgs)

        self._with_store(body)


class DeveloperFlagTests(unittest.TestCase):
    """GPU selection and encode/decode flags must reach the generated launchers."""

    def _manifest(self, root):
        from fluxer_patch_bridge import engine

        exe = root / "Fluxer.exe"
        exe.write_bytes(b"exe")
        manifest = root / "m.json"
        manifest.write_text(json.dumps({
            "schema": 1, "target": {"name": "fluxer"}, "patches": [{
                "id": "launcher", "source": "test", "target": "Fluxer.exe",
                "sha256": engine.sha256(exe), "kind": "launcher",
                "output": "Launch.bat", "arguments": ["--flag"],
            }],
        }), encoding="utf-8")
        return manifest

    def test_parse_developer_flags_defaults(self):
        from types import SimpleNamespace
        from fluxer_patch_bridge.engine import parse_developer_flags

        blank = parse_developer_flags(SimpleNamespace(igpu=False, hardware_gpu=False, encode=False, decode=False))
        self.assertEqual(blank, {"igpu": False, "hardware_gpu": True, "encode": False, "decode": False})
        igpu = parse_developer_flags(SimpleNamespace(igpu=True, hardware_gpu=False, encode=True, decode=True))
        self.assertEqual(igpu, {"igpu": True, "hardware_gpu": False, "encode": True, "decode": True})
        # --hardware-gpu wins when both selection flags are passed
        both = parse_developer_flags(SimpleNamespace(igpu=True, hardware_gpu=True, encode=False, decode=False))
        self.assertEqual(both, {"igpu": False, "hardware_gpu": True, "encode": False, "decode": False})

    def test_launcher_gets_gpu_and_codec_switches(self):
        from fluxer_patch_bridge import engine

        cases = [
            ({"igpu": False, "hardware_gpu": True, "encode": False, "decode": False},
             ["--force_high_performance_gpu"]),
            ({"igpu": True, "hardware_gpu": False, "encode": True, "decode": True},
             ["--force_low_power_gpu", "--enable-features=AcceleratedVideoEncoder",
              "--enable-accelerated-video-decode"]),
        ]
        for flags, expected in cases:
            with self.subTest(flags=flags), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                manifest = self._manifest(root)
                engine.apply(root, manifest, flags=flags)
                line = (root / "Launch.bat").read_text(encoding="utf-8").splitlines()[-1]
                for switch in expected:
                    self.assertIn(switch, line)
                if flags["igpu"]:
                    self.assertNotIn("--force_high_performance_gpu", line)
                else:
                    self.assertNotIn("--force_low_power_gpu", line)
                # check() reports the switches that will be added, without changing files
                messages = engine.check(root, manifest, flags)
                self.assertTrue(any("[adds " in m for m in messages), messages)

    def test_dry_run_reports_launcher_flags(self):
        from fluxer_patch_bridge import engine

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manifest = self._manifest(root)
            flags = {"igpu": True, "hardware_gpu": False, "encode": False, "decode": False}
            output = engine.apply(root, manifest, dry_run=True, flags=flags)
            self.assertEqual(output[-2], "LAUNCHER FLAGS: --force_low_power_gpu")
            self.assertEqual(output[-1], "DRY RUN: no files changed")


class LauncherBatTests(unittest.TestCase):
    """The shipped Run-Fluxer-Bridge.bat must be internally consistent."""

    def _bats(self):
        root = Path(__file__).resolve().parents[1]
        return [p for p in (root / "Run-Fluxer-Bridge.bat",
                            root / "FluxerPatchBridge-Share" / "Run-Fluxer-Bridge.bat") if p.is_file()]

    def test_every_goto_target_has_a_label(self):
        import re

        for bat in self._bats():
            text = bat.read_text(encoding="utf-8", errors="replace")
            labels = {line.strip()[1:].lower() for line in text.splitlines() if line.strip().startswith(":")}
            targets = {m.group(1).lower() for m in re.finditer(r"(?i)\bgoto\s+:?([A-Za-z0-9_]+)", text)}
            self.assertEqual(sorted(targets - labels), [], f"{bat}: goto targets without labels")

    def test_menu_exposes_gpu_toggle_and_quit(self):
        for bat in self._bats():
            text = bat.read_text(encoding="utf-8", errors="replace")
            self.assertIn("echo [9] Toggle GPU", text)
            self.assertIn(":gpu_toggle", text)
            self.assertIn(":apply", text)
            self.assertIn("choice /c 123456789Q", text)
            self.assertIn("if errorlevel 10 goto :quit", text)
            self.assertIn("if errorlevel 3 goto :apply", text)
            self.assertNotIn("goto :apply_gpu", text)


class MirrorTests(unittest.TestCase):
    """The unpacked-fallback mirror also publishes non-".z" companions so the
    fluxer-app:// asset gate (oe()/zs() in chunk-AQFROD7B.js, which rejects
    extensions absent from its MIME map) lets the rx-chain worker fetch
    compressed payloads; fetchBuf strips ".z" before fetching while payload()
    still decompresses against the original ".z" URL."""

    def _make_root(self, tmp):
        root = Path(tmp)
        unpacked = root / "resources" / "app.asar.unpacked" / "dist" / "renderer"
        unpacked.mkdir(parents=True)
        return root, unpacked

    def test_mirror_creates_non_z_companion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, unpacked = self._make_root(tmp)
            src = root / "rx-ort-wasm.wasm.z"
            src.write_bytes(b"\\x78\\x9c fake-deflate-payload")
            exp = sha256(src)
            module = {"module": "fluxer_renderer", "rel": "assets/rx-ort-wasm.wasm.z"}
            txn = {}
            _mirror_renderer_asset(root, module, src, exp, txn)
            z = unpacked / "assets" / "rx-ort-wasm.wasm.z"
            plain = unpacked / "assets" / "rx-ort-wasm.wasm"
            self.assertTrue(z.is_file(), ".z mirror missing")
            self.assertEqual(sha256(z), exp, ".z mirror bytes differ")
            self.assertTrue(plain.is_file(), "non-.z companion missing")
            self.assertEqual(sha256(plain), exp, "non-.z companion bytes differ")
            self.assertEqual(txn.get("mirrors"), ["assets/rx-ort-wasm.wasm.z", "assets/rx-ort-wasm.wasm"])

    def test_mirror_rollback_removes_both(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, unpacked = self._make_root(tmp)
            src = root / "rx-dfn.onnx.z"
            src.write_bytes(b"\\x78\\x9c compressed")
            exp = sha256(src)
            module = {"module": "fluxer_renderer", "rel": "assets/rx-dfn.onnx.z"}
            txn = {}
            _mirror_renderer_asset(root, module, src, exp, txn)
            plain = unpacked / "assets" / "rx-dfn.onnx"
            self.assertTrue(plain.is_file())
            _restore_transactions(root, [txn])
            self.assertFalse((unpacked / "assets" / "rx-dfn.onnx.z").exists(), ".z mirror not rolled back")
            self.assertFalse(plain.exists(), "non-.z companion not rolled back")

    def test_mirror_ignores_non_renderer_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, unpacked = self._make_root(tmp)
            src = root / "some-font.ttf.z"
            src.write_bytes(b"font-data")
            exp = sha256(src)
            module = {"module": "fluxer_fonts_inter", "rel": "some-font.ttf.z"}
            txn = {}
            _mirror_renderer_asset(root, module, src, exp, txn)
            self.assertEqual(txn, {}, "non-renderer module recorded a mirror")
            self.assertFalse((unpacked / "some-font.ttf.z").exists(), "non-renderer asset mirrored")

    def _bundled_asset_patch(self, tmp: Path, patch_id="rx-test", name="rx-test.wasm.z",
                             data=b"\x78\x9c bundled-renderer-wasm") -> Path:
        payload = tmp / "rx" / f"{patch_id}.bin"
        payload.parent.mkdir(parents=True, exist_ok=True)
        payload.write_bytes(data)
        manifest = tmp / "m.json"
        manifest.write_text(json.dumps({
            "schema": 1, "target": {"name": "fluxer"},
            "patches": [{
                "id": patch_id, "source": "test", "kind": "asset",
                "description": "bundled asset " + patch_id,
                "target": "@module:fluxer_renderer/assets/" + name,
                "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data),
                "file": f"rx/{patch_id}.bin", "upsert": True,
            }],
        }), encoding="utf-8")
        return manifest

    def test_bundled_renderer_asset_creates_companion_without_module_store(self):
        # module is None: Fluxer serves the bundled tree, so the source already
        # lives inside _unpacked_renderer_root(root) and no module store exists.
        with tempfile.TemporaryDirectory() as tmp:
            root, unpacked = self._make_root(tmp)
            src = unpacked / "assets" / "rx-ort-wasm.wasm.z"
            src.parent.mkdir(parents=True)
            payload = b"\x78\x9c fake-deflate-payload"
            src.write_bytes(payload)
            exp = sha256(src)
            txn = {}
            created = _mirror_renderer_asset(root, None, src, exp, txn)
            plain = unpacked / "assets" / "rx-ort-wasm.wasm"
            self.assertTrue(plain.is_file(), "bundled-renderer companion missing")
            self.assertEqual(plain.read_bytes(), payload, "companion bytes differ")
            self.assertEqual(src.read_bytes(), payload, ".z source was rewritten/copied onto itself")
            self.assertEqual(txn.get("mirrors"), ["assets/rx-ort-wasm.wasm"])
            self.assertEqual(created, ["assets/rx-ort-wasm.wasm"])

    def test_bundled_renderer_companion_mirror_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, unpacked = self._make_root(tmp)
            src = unpacked / "assets" / "rx-ort-wasm.wasm.z"
            src.parent.mkdir(parents=True)
            src.write_bytes(b"payload")
            exp = sha256(src)
            plain = unpacked / "assets" / "rx-ort-wasm.wasm"
            plain.write_bytes(b"stale-companion")
            txn = {}
            created = _mirror_renderer_asset(root, None, src, exp, txn)
            self.assertEqual(plain.read_bytes(), b"payload", "stale companion not refreshed")
            self.assertEqual(created, ["assets/rx-ort-wasm.wasm"])
            self.assertEqual(txn.get("mirrors"), ["assets/rx-ort-wasm.wasm"])
            again_txn = {}
            again = _mirror_renderer_asset(root, None, src, exp, again_txn)
            self.assertEqual(again, [], "second mirror call reported creations")
            self.assertEqual(again_txn, {}, "idempotent mirror call recorded a transaction")

    def test_mirrors_only_transaction_rolls_back_companion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, unpacked = self._make_root(tmp)
            src = unpacked / "assets" / "rx-ort-wasm.wasm.z"
            src.parent.mkdir(parents=True)
            src.write_bytes(b"payload")
            exp = sha256(src)
            txn = {}
            _mirror_renderer_asset(root, None, src, exp, txn)
            plain = unpacked / "assets" / "rx-ort-wasm.wasm"
            self.assertTrue(plain.is_file())
            # A mirrors-only transaction has no target/backup/module keys at all;
            # restore must not KeyError/TypeError on it.
            _restore_transactions(root, [{"id": "rx-ort", "mirrors": ["assets/rx-ort-wasm.wasm"]}])
            self.assertFalse(plain.exists(), "mirrors-only transaction did not remove the companion")
            self.assertTrue(src.is_file(), "restore removed the .z source")
            # The transaction dict returned by the helper itself works too.
            plain.write_bytes(b"rebuilt")
            _restore_transactions(root, [txn])
            self.assertFalse(plain.exists())
            self.assertTrue(src.is_file())

    def test_bundled_renderer_asset_patch_applies_checks_noops_and_rolls_back(self):
        from fluxer_patch_bridge import engine

        with tempfile.TemporaryDirectory() as tmp:
            root, unpacked = self._make_root(tmp)
            data = b"\x78\x9c bundled-renderer-wasm"
            manifest = self._bundled_asset_patch(Path(tmp), data=data)
            missing_modules = Path(tmp) / "modules-absent"
            with mock.patch.object(engine, "_modules_root", lambda: missing_modules):
                msgs = check(root, manifest)
                self.assertEqual(len(msgs), 1, msgs)
                self.assertTrue(msgs[0].startswith("OK   rx-test:"), msgs)
                out = apply(root, manifest)
                self.assertIn("APPLIED 1 patch(es)", out[-1], out)
                z = unpacked / "assets" / "rx-test.wasm.z"
                plain = unpacked / "assets" / "rx-test.wasm"
                self.assertEqual(z.read_bytes(), data)
                self.assertTrue(plain.is_file(), "companion not mirrored for bundled renderer")
                self.assertEqual(plain.read_bytes(), data)
                state = json.loads((root / ".fluxer-patch-bridge" / "state.json").read_text(encoding="utf-8"))
                self.assertEqual(len(state["transactions"]), 1)
                self.assertEqual(state["transactions"][0].get("mirrors"), ["assets/rx-test.wasm"])
                msgs = check(root, manifest)
                self.assertTrue(msgs[0].startswith("OK   rx-test:"), msgs)
                self.assertFalse(any(line.startswith("FAIL") for line in msgs), msgs)
                self.assertIn("already applied", msgs[0])
                again = apply(root, manifest)
                self.assertIn("APPLIED 0 patch(es)", again[-1], again)
                result = rollback(root)
                self.assertIn("ROLLED BACK 1 patch(es)", result)
                self.assertFalse(z.exists(), ".z not removed by rollback")
                self.assertFalse(plain.exists(), "companion not removed by rollback")

    def test_bundled_renderer_already_applied_asset_repairs_missing_companion(self):
        from fluxer_patch_bridge import engine

        with tempfile.TemporaryDirectory() as tmp:
            root, unpacked = self._make_root(tmp)
            data = b"\x78\x9c bundled-renderer-wasm"
            manifest = self._bundled_asset_patch(Path(tmp), data=data)
            with mock.patch.object(engine, "_modules_root", lambda: Path(tmp) / "modules-absent"):
                apply(root, manifest)
                z = unpacked / "assets" / "rx-test.wasm.z"
                plain = unpacked / "assets" / "rx-test.wasm"
                plain.unlink()  # state written before the companion fix
                msgs = check(root, manifest)
                self.assertTrue(msgs[0].startswith("OK   rx-test:"), msgs)
                self.assertIn("companion", msgs[0].lower(), msgs)
                self.assertFalse(any(line.startswith("FAIL") for line in msgs), msgs)
                out = apply(root, manifest)
                self.assertIn("APPLIED 1 patch(es)", out[-1], out)
                self.assertTrue(plain.is_file(), "missing companion was not repaired")
                self.assertEqual(plain.read_bytes(), data)
                self.assertEqual(z.read_bytes(), data)
                state = json.loads((root / ".fluxer-patch-bridge" / "state.json").read_text(encoding="utf-8"))
                self.assertEqual(len(state["transactions"]), 1)
                txn = state["transactions"][0]
                self.assertEqual(txn.get("mirrors"), ["assets/rx-test.wasm"])
                self.assertFalse(txn.get("created"), "repair transaction must be mirrors-only")
                self.assertNotIn("target", txn)
                rollback(root)
                self.assertFalse(plain.exists(), "rollback did not remove the repaired companion")
                self.assertTrue(z.is_file(), "mirrors-only rollback removed the .z file")

    def test_shipped_rx_assets_serve_gate_allowlisted_extensions(self):
        repo = Path(__file__).resolve().parents[1]
        manifest = json.loads((repo / "patches" / "manifest.json").read_text(encoding="utf-8"))
        assets = [
            patch for patch in manifest["patches"]
            if patch.get("kind") == "asset" and str(patch.get("target", "")).startswith("@module:fluxer_renderer/assets/")
        ]
        self.assertTrue(assets, "no renderer asset patches in the shipped manifest")
        for patch in assets:
            name = str(patch["target"]).split("/assets/", 1)[1]
            served = name[:-2] if name.endswith(".z") else name
            self.assertIn(
                Path(served).suffix.lower(), FLUXER_ASSET_GATE_EXTS,
                f"{patch['id']} serves {served!r}; the fluxer-app:// asset gate rejects that extension",
            )
            payload = repo / "patches" / patch["file"]
            self.assertTrue(payload.is_file(), f"{patch['id']} payload missing: {payload}")


class BuildAgnosticTests(unittest.TestCase):
    """A new Fluxer build renames minified identifiers and chunk file names and
    changes file hashes; patches must be validated by their replacement content,
    not by stale hash pins."""

    def _root(self, tmp):
        root = Path(tmp)
        (root / "a.js").write_bytes(b'x(){tickHost(e){(0,tt.IS)(e,"tickHost.nowMs"),z=1}\n')
        return root

    def _manifest(self, root, replacements, target="a.js", **extra):
        manifest = root / "m.json"
        patch = {
            "id": "regex", "source": "test", "target": target,
            "sha256": "0" * 64, "kind": "replace",
            "replacements": replacements, "post_sha256": "f" * 64,
        }
        patch.update(extra)
        manifest.write_text(json.dumps({
            "schema": 1, "target": {"name": "fluxer", "version": "9"},
            "patches": [patch],
        }), encoding="utf-8")
        return manifest

    def test_regex_replacement_keeps_the_builds_identifier(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp)
            manifest = self._manifest(root, [{
                "old_regex": r'tickHost\(e\)\{\(0,([\w$]+)\.IS\)\(e,"tickHost\.nowMs"\),',
                "new": 'tickHost(e){if(document.hidden)return;(0,{{1}}.IS)(e,"tickHost.nowMs"),',
                "old_count": 1,
            }])
            self.assertEqual(
                check(root, manifest),
                ["OK   regex: replacement text matches this build (hash pins are advisory)"],
            )
            apply(root, manifest)
            content = (root / "a.js").read_text(encoding="utf-8")
            self.assertIn('if(document.hidden)return;(0,tt.IS)(e,"tickHost.nowMs"),', content)
            # Idempotent: a second check/apply on the same build is a no-op.
            self.assertIn("already applied", check(root, manifest)[0])
            apply(root, manifest)
            self.assertEqual((root / "a.js").read_text(encoding="utf-8"), content)

    def test_changed_code_is_reported_as_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp)
            manifest = self._manifest(root, [{
                "old": "this code no longer exists),",
                "new": "whatever",
                "old_count": 1,
            }])
            lines = check(root, manifest)
            self.assertTrue(lines[0].startswith("FAIL regex: this Fluxer build changed the code"), lines)
            with self.assertRaises(RuntimeError):
                apply(root, manifest)

    def test_partially_applied_patch_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp)
            manifest = self._manifest(root, [
                {"old": 'tickHost(e){(0,tt.IS)', "new": 'tickHost(e){if(x)return;(0,tt.IS)', "old_count": 1},
                {"old": "z=1}", "new": "z=2}", "old_count": 1},
            ])
            # Apply only the first replacement the way a stale build would.
            (root / "a.js").write_bytes(
                b'x(){tickHost(e){if(x)return;(0,tt.IS)(e,"tickHost.nowMs"),z=1}\n'
            )
            lines = check(root, manifest)
            self.assertTrue(lines[0].startswith("FAIL regex: only part of this patch is present"), lines)

    def test_asar_chunk_renamed_by_build_is_found_by_content(self):
        from fluxer_patch_bridge.asar import Archive, build_archive

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "resources").mkdir()
            archive_path = root / "resources" / "app.asar"
            original = build_archive({
                "dist/main/chunks/chunk-NEWHASH123.js": b"mde=[1,2,3];\n",
                "dist/main/chunks/other.js": b"keep\n",
            }, {})
            archive_path.write_bytes(original)
            manifest = root / "m.json"
            manifest.write_text(json.dumps({
                "schema": 1, "target": {"name": "fluxer"},
                "patches": [{
                    "id": "asar", "source": "test", "target": "resources/app.asar",
                    "sha256": "0" * 64, "kind": "asar-replace",
                    "inner": "dist/main/chunks/chunk-GONE.js",  # the old build's chunk name
                    "replacements": [{"old": "mde=[1,2,3];", "new": "mde=[1];", "old_count": 1}],
                    "post_sha256": "f" * 64,
                }],
            }), encoding="utf-8")
            self.assertEqual(
                check(root, manifest),
                ["OK   asar: replacement text matches this build (hash pins are advisory)"],
            )
            apply(root, manifest)
            archive = Archive.read(archive_path)
            self.assertEqual(archive.verify_integrity(), [])
            entries = dict(archive.iter_entries())
            self.assertIn(b"mde=[1];", archive.data_for(entries["dist/main/chunks/chunk-NEWHASH123.js"]))
            self.assertIn(b"keep", archive.data_for(entries["dist/main/chunks/other.js"]))


class FailedPatchRollbackTests(unittest.TestCase):
    """A patch that fails its post gate must roll back its own write."""

    def test_wrong_post_hash_still_applies_when_content_matches(self):
        # Hash pins are advisory across Fluxer builds: the content decides.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "a.js"
            target.write_bytes(b"alpha=1\n")
            manifest = root / "m.json"
            manifest.write_text(json.dumps({
                "schema": 1, "target": {"name": "fluxer"}, "patches": [{
                    "id": "ok", "source": "test", "target": "a.js",
                    "sha256": hashlib.sha256(b"alpha=1\n").hexdigest(), "kind": "replace",
                    "replacements": [{"old": "alpha=1", "new": "alpha=2", "old_count": 1}],
                    "post_sha256": hashlib.sha256(b"alpha=999\n").hexdigest(),
                }],
            }), encoding="utf-8")
            apply(root, manifest)
            self.assertEqual(target.read_bytes(), b"alpha=2\n")

    def test_failed_post_gate_restores_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "a.js"
            target.write_bytes(b"alpha=1\n")
            manifest = root / "m.json"
            manifest.write_text(json.dumps({
                "schema": 1, "target": {"name": "fluxer"}, "patches": [{
                    "id": "bad", "source": "test", "target": "a.js",
                    "sha256": hashlib.sha256(b"alpha=1\n").hexdigest(), "kind": "replace",
                    "replacements": [{"old": "alpha=1", "new": "alpha=2", "old_count": 1}],
                    "post_sha256": hashlib.sha256(b"alpha=999\n").hexdigest(),
                }],
            }), encoding="utf-8")
            with mock.patch("fluxer_patch_bridge.engine._post_ok", return_value=False):
                with self.assertRaises(RuntimeError):
                    apply(root, manifest)
            self.assertEqual(target.read_bytes(), b"alpha=1\n",
                             "failed patch left its write behind instead of rolling back")

    def test_failed_chain_member_rolls_back_earlier_members(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "a.js"
            target.write_bytes(b"alpha=1\n")
            manifest = root / "m.json"
            manifest.write_text(json.dumps({
                "schema": 1, "target": {"name": "fluxer"}, "patches": [
                    {
                        "id": "good", "source": "test", "target": "a.js",
                        "sha256": hashlib.sha256(b"alpha=1\n").hexdigest(), "kind": "replace",
                        "replacements": [{"old": "alpha=1", "new": "alpha=2", "old_count": 1}],
                        "post_sha256": hashlib.sha256(b"alpha=2\n").hexdigest(),
                    },
                    {
                        "id": "bad", "source": "test", "target": "a.js",
                        "sha256": hashlib.sha256(b"alpha=2\n").hexdigest(), "kind": "replace",
                        "replacements": [{"old": "alpha=2", "new": "alpha=3", "old_count": 1}],
                        "post_sha256": hashlib.sha256(b"alpha=999\n").hexdigest(),
                    },
                ],
            }), encoding="utf-8")
            with mock.patch("fluxer_patch_bridge.engine._post_ok", side_effect=lambda _t, p: p.id == "good"):
                with self.assertRaises(RuntimeError):
                    apply(root, manifest)
            self.assertEqual(target.read_bytes(), b"alpha=1\n")

