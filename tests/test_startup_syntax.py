import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from fluxer_patch_bridge.asar import Archive, build_archive
from fluxer_patch_bridge.engine import _guard_main, _restore_transactions


class StartupTests(unittest.TestCase):
    def test_legacy_comma_and_rollback(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            js = 'dist/main/Bootstrap.js'
            path = root / 'app.asar'
            manifest = Path(__file__).resolve().parents[1] / 'patches/manifest.json'
            items = json.loads(manifest.read_bytes())['patches']
            item = SimpleNamespace(**next(x for x in items if x['id']=='main-memory-minimize'))
            payload = item.replacements[0]['new']
            startup = SimpleNamespace(**next(x for x in items if x['id']=='main-startup-profile'))
            from fluxer_patch_bridge.engine import _simulate_chain
            self.assertEqual(_simulate_chain(payload, [startup, item])[startup.id], 'applied')
            duplicate = startup.replacements[0]['new'] + ',' + payload
            broken = build_archive({js: (duplicate + ';next()').encode()}, {})
            path.write_bytes(broken)
            tx = []
            with self.assertRaisesRegex(RuntimeError, 'Unexpected token'):
                _guard_main(root, path, [], root/'backup', tx)
            self.assertEqual(path.read_bytes(), broken)
            _guard_main(root, path, [startup, item], root/'backup', tx)
            _guard_main(root, path, [startup, item], root/'backup', tx)
            self.assertEqual(len(tx), 1)
            archive = Archive.read(path)
            self.assertEqual(archive.data_for(dict(archive.iter_entries())[js]), (payload+';next()').encode())
            _restore_transactions(root, tx)
            self.assertEqual(path.read_bytes(), broken)
