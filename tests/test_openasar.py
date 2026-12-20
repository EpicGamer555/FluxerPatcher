import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fluxer_patch_bridge import openasar  # noqa: E402
from fluxer_patch_bridge.asar import Archive, build_archive  # noqa: E402


DIST_MAIN = """
import log from "electron-log";
import { createRequire as __createRequire } from "node:module";
const load = __createRequire(import.meta.url);
const NATIVE = "@fluxer/demo-native";
const native = load(NATIVE);
const kept = load("@fluxer/helper");
log.info("booted", native, kept);
"""


def make_archive(files=None):
    packed = {
        "dist/build-info.json": json.dumps({"buildVersion": "2026.1.1"}).encode(),
        "dist/main/index.js": DIST_MAIN.encode(),
        "package.json": json.dumps({"name": "fluxer_desktop", "version": "2026.1.1"}).encode(),
        "node_modules/electron-log/package.json": json.dumps({"name": "electron-log", "dependencies": {"its-dep": "1"}}).encode(),
        "node_modules/electron-log/index.js": b"module.exports = require('its-dep')",
        "node_modules/its-dep/package.json": json.dumps({"name": "its-dep"}).encode(),
        "node_modules/its-dep/index.js": b"module.exports = 1",
        "node_modules/zod/package.json": json.dumps({"name": "zod"}).encode(),
        "node_modules/zod/index.js": b"module.exports = 'zod'",
        "node_modules/@fluxer/helper/package.json": json.dumps({"name": "@fluxer/helper"}).encode(),
        "node_modules/@fluxer/helper/index.js": b"module.exports = 1",
        "node_modules/@fluxer/demo-native/package.json": json.dumps({"name": "@fluxer/demo-native"}).encode(),
        "node_modules/@fluxer/demo-native/index.js": b"module.exports = 2",
    }
    packed.update(files or {})
    unpacked = {
        "node_modules/@fluxer/demo-native/native.node": {"size": 3, "unpacked": True},
    }
    return build_archive(packed, unpacked)


class AsarFormatTests(unittest.TestCase):
    def test_roundtrip_and_integrity(self):
        blob = make_archive()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "app.asar"
            path.write_bytes(blob)
            archive = Archive.read(path)
            self.assertEqual(archive.verify_integrity(), [])
            entries = dict(archive.iter_entries())
            self.assertEqual(archive.data_for(entries["package.json"])[:1], b"{")
            self.assertTrue(entries["node_modules/@fluxer/demo-native/native.node"]["unpacked"])
            self.assertNotIn("offset", entries["node_modules/@fluxer/demo-native/native.node"])

    def test_offsets_are_contiguous_and_hashed(self):
        blob = make_archive()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "app.asar"
            path.write_bytes(blob)
            archive = Archive.read(path)
            cursor = 0
            for name, entry in archive.iter_entries():
                if entry.get("unpacked"):
                    continue
                self.assertEqual(int(entry["offset"]), cursor, name)
                cursor += int(entry["size"])
                self.assertEqual(len(entry["integrity"]["blocks"]), 1)
            self.assertEqual(cursor, len(archive.payload))


class OpenAsarPlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        resources = self.root / "resources"
        resources.mkdir()
        (resources / "app.asar").write_bytes(make_archive())
        unpacked = resources / "app.asar.unpacked" / "node_modules" / "@fluxer" / "demo-native"
        unpacked.mkdir(parents=True)
        (unpacked / "native.node").write_bytes(b"abc")
        self._lock = openasar.LOCK_FILE
        openasar.LOCK_FILE = self.root / "no-lock.json"

    def tearDown(self):
        openasar.LOCK_FILE = self._lock
        self.temp.cleanup()

    def test_prunes_unused_and_shims_electron_log(self):
        plan = openasar.plan(self.root)
        self.assertIn("zod", plan.pruned)
        self.assertNotIn("zod", plan.kept)
        self.assertIn("electron-log", plan.shimmed)
        self.assertIn("@fluxer/demo-native", plan.kept)
        self.assertIn("@fluxer/helper", plan.kept)
        self.assertNotIn("its-dep", plan.kept)  # dependency of a shimmed package
        self.assertIn("node_modules/electron-log/index.js", plan.packed)
        self.assertIn(b"Vanilla electron-log", plan.packed["node_modules/electron-log/index.js"])
        self.assertNotIn("node_modules/zod/index.js", plan.packed)
        self.assertEqual(plan.tracking, [])

    def test_install_backs_up_and_restore_roundtrips(self):
        original = (self.root / "resources" / "app.asar").read_bytes()
        lines = openasar.install(self.root)
        self.assertTrue(any(line.startswith("INSTALLED") for line in lines))
        slim = (self.root / "resources" / "app.asar").read_bytes()
        self.assertNotEqual(slim, original)
        slim_entries = dict(Archive.read(self.root / "resources" / "app.asar").iter_entries())
        self.assertNotIn("node_modules/zod/index.js", slim_entries)
        self.assertIn(b"Vanilla electron-log", Archive.read(self.root / "resources" / "app.asar").data_for(slim_entries["node_modules/electron-log/index.js"]))
        self.assertEqual(Archive.read(self.root / "resources" / "app.asar").verify_integrity(), [])
        self.assertTrue(openasar.restore(self.root).startswith("RESTORED"))
        self.assertEqual((self.root / "resources" / "app.asar").read_bytes(), original)
        self.assertFalse((self.root / ".fluxer-patch-bridge" / "openasar.json").exists())

    def test_unreviewed_archive_only_warns(self):
        # A new Fluxer build is not blocked: the slim plan re-derives everything
        # from the archive's own content and reports the stale lock as a note.
        openasar.LOCK_FILE = self.root / "lock.json"
        openasar.LOCK_FILE.write_text(json.dumps({"version": "2026.1.2", "app_asar_sha256": "0" * 64}), encoding="utf-8")
        result = openasar.plan(self.root)
        self.assertTrue(result.warnings, "expected a warning for the stale lock")
        self.assertTrue(any("not the reviewed build" in warning for warning in result.warnings))
        self.assertTrue(any("differs from the reviewed version" in warning for warning in result.warnings))
        self.assertFalse(result.tracking, "clean archive must pass the telemetry audit")

    def test_install_when_already_slim_is_a_clear_noop_and_preview_uses_backup(self):
        original = (self.root / "resources" / "app.asar").read_bytes()
        openasar.install(self.root)
        slim_bytes = (self.root / "resources" / "app.asar").read_bytes()
        backups_dir = self.root / ".fluxer-patch-bridge" / "backups"
        self.assertEqual(len(list(backups_dir.iterdir())), 1)

        lines = openasar.install(self.root)
        self.assertTrue(lines[0].startswith("slim app.asar is ALREADY installed"), lines)
        self.assertIn("nothing to do", lines[1])
        self.assertEqual((self.root / "resources" / "app.asar").read_bytes(), slim_bytes)
        self.assertEqual(len(list(backups_dir.iterdir())), 1)  # no second backup

        preview = openasar.install(self.root, dry_run=True)
        self.assertTrue(preview[0].startswith("slim app.asar is ALREADY installed"), preview)
        self.assertTrue(any("app.asar size:" in line for line in preview), preview)
        self.assertEqual(preview[-1], "DRY RUN: no files changed")
        self.assertEqual((self.root / "resources" / "app.asar").read_bytes(), slim_bytes)

        self.assertTrue(openasar.restore(self.root).startswith("RESTORED"))
        self.assertEqual((self.root / "resources" / "app.asar").read_bytes(), original)

    def test_restore_without_state_fails(self):
        with self.assertRaises(RuntimeError):
            openasar.restore(self.root)


class ShimBehaviourTests(unittest.TestCase):
    @unittest.skipUnless(subprocess.run(["node", "--version"], capture_output=True).returncode == 0, "node not installed")
    def test_electron_log_shim_api(self):
        shim = openasar.SHIM_DIR / "electron-log" / "index.js"
        script = f"""
import log from {json.dumps(shim.as_uri())};
import {{ mkdtempSync, readFileSync, existsSync }} from "node:fs";
import {{ tmpdir }} from "node:os";
import {{ join }} from "node:path";
const dir = mkdtempSync(join(tmpdir(), "elog-"));
log.transports.file.level = "info";
log.transports.console.level = false;
log.transports.file.resolvePathFn = () => join(dir, "main.log");
log.debug("hidden");
log.info("hello", 42);
log.warn("careful");
const file = log.transports.file.getFile();
if (!file || !file.path.endsWith("main.log")) throw new Error("getFile failed");
const text = readFileSync(file.path, "utf8");
if (!text.includes("[info] hello 42") || !text.includes("[warn] careful")) throw new Error("missing lines: " + text);
if (text.includes("hidden")) throw new Error("debug leaked at info level");
console.log("ok");
"""
        result = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)

    @unittest.skipUnless(subprocess.run(["node", "--version"], capture_output=True).returncode == 0, "node not installed")
    def test_hunspell_shim_rejects(self):
        shim = openasar.SHIM_DIR / "hunspell-asm" / "index.js"
        script = f"""
import {{ loadModule }} from {json.dumps(shim.as_uri())};
try {{ await loadModule(); console.log("unexpected"); process.exit(1); }}
catch (e) {{ console.log(e.message.includes("not bundled") ? "ok" : "bad: " + e.message); }}
"""
        result = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)


class TelemetryAuditTests(unittest.TestCase):
    """The audit flags real crash/telemetry SDKs, not Fluxer's own module names."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        resources = self.root / "resources"
        resources.mkdir()
        (resources / "app.asar").write_bytes(make_archive())
        unpacked = resources / "app.asar.unpacked" / "node_modules" / "@fluxer" / "demo-native"
        unpacked.mkdir(parents=True)
        (unpacked / "native.node").write_bytes(b"abc")
        self._lock = openasar.LOCK_FILE
        openasar.LOCK_FILE = self.root / "no-lock.json"

    def tearDown(self):
        openasar.LOCK_FILE = self._lock
        self.temp.cleanup()

    def _renderer(self, files):
        base = self.root / "resources" / "app.asar.unpacked" / "dist" / "renderer"
        for rel, text in files.items():
            path = base / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def test_fluxer_crash_reporter_module_name_is_not_flagged(self):
        self._renderer({
            "module-map.json": json.dumps({"fluxer_app/src/features/platform/crash_reports/CrashReporter.ts": "assets/c9fd9cfd.js"}),
            "assets/c9fd9cfd.js": 'let B=new S.V("CrashReporter")',
        })
        self.assertEqual(openasar.plan(self.root).tracking, [])

    def test_electron_crash_reporter_api_is_still_flagged(self):
        self._renderer({"assets/x.js": "crashReporter.start({submitURL: 'https://example.invalid'})"})
        tracking = openasar.plan(self.root).tracking
        self.assertTrue(any(item.endswith("crashReporter.start(") for item in tracking), tracking)


if __name__ == "__main__":
    unittest.main()
