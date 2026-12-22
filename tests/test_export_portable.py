from __future__ import annotations

from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave


SCRIPT = Path(__file__).resolve().parents[1] / 'export_portable.py'
SPEC = importlib.util.spec_from_file_location('oopz_export_portable', SCRIPT)
exporter = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(exporter)


class PortableExportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.package = self.root / 'package'
        self.profile = self.root / 'profile'
        self.library = self.root / '自定义音效库'
        self.output = self.root / 'portable'
        for folder in (self.package / '_internal', self.package / 'log', self.package / 'source' / '__pycache__',
                       self.profile / 'cache', self.profile / 'models' / 'model-id', self.profile / 'sounds', self.library):
            folder.mkdir(parents=True)
        (self.package / 'OopzTTS.exe').write_bytes(b'fake exe')
        (self.package / '_internal' / 'runtime.dll').write_bytes(b'fake runtime')
        (self.package / 'log' / 'private.log').write_text('must not export')
        (self.package / 'source' / '__pycache__' / 'app.pyc').write_bytes(b'exclude')
        (self.package / 'source' / 'app.py').write_text('source')
        (self.library / '笑声.mp3').write_bytes(b'original-indexed-audio')
        (self.library / '额外未索引.mp3').write_bytes(b'extra-unindexed-audio')
        (self.profile / 'sounds' / '旧库备份.wav').write_bytes(b'legacy-unindexed')
        (self.profile / 'models' / 'model-id' / 'model.onnx').write_bytes(b'model')
        (self.profile / 'instance.lock').write_text('must not export')
        (self.profile / 'app.log').write_text('must not export')
        self.state = {
            'version': 1,
            'settings': {'sound_library_dir': str(self.library), 'output_device': 'old-device',
                         'calibration': {'values': {'old-device': True}}, 'voice': 'zh-CN-XiaoxiaoNeural',
                         'rate': -1, 'master_db': -2.0, 'voice_db': -4.0, 'sfx_db': 0.0,
                         'master_muted': False, 'voice_muted': False, 'sfx_muted': True},
            'favorites': [{'id': 'f1', 'text': '常用语'}],
            'history': [{'id': 'h1', 'text': '最近说过', 'created': 'now'}],
            'sounds': [{'id': 's1', 'name': '软件中自定义名称', 'group': '分组',
                        'path': str(self.library / '笑声.mp3'), 'source_url': '',
                        'managed_file': '笑声.mp3',
                        'content_sha256': hashlib.sha256(b'original-indexed-audio').hexdigest()}],
        }
        self.write_state()

    def write_state(self):
        self.source_bytes = json.dumps(self.state, ensure_ascii=False).encode('utf-8')
        (self.profile / 'state.json').write_bytes(self.source_bytes)

    def export(self):
        return exporter.export_portable(self.package, self.output, self.profile)

    def test_snapshot_preserves_audio_metadata_extras_models_and_valid_cache(self):
        key = 'a' * 64
        prepared = self.profile / 'cache' / f'prepared_{key}.wav'
        with wave.open(str(prepared), 'wb') as audio:
            audio.setnchannels(2)
            audio.setsampwidth(2)
            audio.setframerate(48000)
            audio.writeframes(b'\0\0\0\0' * 64)
        prepared.with_suffix('.json').write_text(json.dumps({'processing': 'test'}))
        (self.profile / 'cache' / f'source_{key}.audio').write_bytes(b'completed-source')
        (self.profile / 'cache' / 'download.part').write_bytes(b'partial')
        manifest = self.export()
        saved = json.loads((self.output / 'data' / 'state.json').read_bytes())
        expected = deepcopy(self.state)
        expected['settings'].update(sound_library_dir='', output_device='', calibration=None)
        expected['sounds'][0]['path'] = 'sounds/笑声.mp3'
        self.assertEqual(saved, expected)
        self.assertEqual((self.output / 'data' / 'state.json').read_bytes(),
                         (self.output / 'data' / 'state.json.bak').read_bytes())
        self.assertEqual((self.profile / 'state.json').read_bytes(), self.source_bytes)
        for name in ('笑声.mp3', '额外未索引.mp3'):
            self.assertEqual((self.output / 'data' / 'sounds' / name).read_bytes(),
                             (self.library / name).read_bytes())
        self.assertEqual((self.output / 'data' / 'legacy-sounds' / '旧库备份.wav').read_bytes(), b'legacy-unindexed')
        self.assertEqual(manifest['counts']['indexed_sounds'], 1)
        self.assertEqual(manifest['counts']['library_original_files'], 2)
        self.assertEqual(manifest['counts']['prepared_pairs'], 1)
        self.assertEqual(manifest['counts']['source_files'], 1)
        self.assertTrue((self.output / 'portable.flag').is_file())
        self.assertFalse((self.output / 'log').exists())
        self.assertFalse((self.output / 'source' / '__pycache__').exists())
        self.assertFalse((self.output / 'data' / 'app.log').exists())
        self.assertFalse((self.output / 'data' / 'instance.lock').exists())
        self.assertFalse((self.output / 'data' / 'cache' / 'download.part').exists())
        self.assertFalse((self.output / 'EXPORT_INCOMPLETE.txt').exists())
        for item in manifest['files']:
            path = self.output / item['path']
            self.assertEqual(exporter.digest(path), item['sha256'])
            self.assertEqual(path.stat().st_size, item['bytes'])

    def test_outside_indexed_audio_does_not_overwrite_same_named_library_file(self):
        outside = self.root / 'outside'
        outside.mkdir()
        source = outside / '笑声.mp3'
        source.write_bytes(b'different-outside-audio')
        self.state['sounds'].append({'id': 's2', 'name': '第二个', 'group': '', 'path': str(source), 'source_url': ''})
        self.write_state()
        manifest = self.export()
        saved = json.loads((self.output / 'data' / 'state.json').read_bytes())
        self.assertEqual([s['id'] for s in saved['sounds']], ['s1', 's2'])
        self.assertEqual(saved['sounds'][1]['path'], 'sounds/笑声 (2).mp3')
        self.assertEqual((self.output / 'data' / 'sounds' / '笑声.mp3').read_bytes(), b'original-indexed-audio')
        self.assertEqual((self.output / 'data' / 'sounds' / '笑声 (2).mp3').read_bytes(), b'different-outside-audio')
        self.assertEqual(manifest['counts']['outside_indexed_files'], 1)

    def test_concurrent_state_change_leaves_incomplete_marker(self):
        real_copy = exporter.copy_verified
        changed = False
        def copying(source, destination):
            nonlocal changed
            result = real_copy(source, destination)
            if not changed:
                changed = True
                (self.profile / 'state.json').write_bytes(self.source_bytes + b' ')
            return result
        with patch.object(exporter, 'copy_verified', copying):
            with self.assertRaisesRegex(exporter.ExportError, '源配置发生变化'):
                self.export()
        self.assertTrue((self.output / 'EXPORT_INCOMPLETE.txt').is_file())
        self.assertFalse((self.output / 'portable-manifest.json').exists())

    def test_pending_migration_and_existing_output_are_refused(self):
        (self.profile / 'library-migration.json').write_text('{}')
        with self.assertRaisesRegex(exporter.ExportError, '迁移尚未结束'):
            self.export()
        self.assertFalse(self.output.exists())
        (self.profile / 'library-migration.json').unlink()
        self.output.mkdir()
        (self.output / 'keep').write_bytes(b'keep')
        with self.assertRaisesRegex(exporter.ExportError, '输出目录已存在'):
            self.export()
        self.assertEqual((self.output / 'keep').read_bytes(), b'keep')

    def test_missing_or_modified_indexed_audio_fails_without_touching_source(self):
        (self.library / '笑声.mp3').write_bytes(b'changed')
        with self.assertRaisesRegex(exporter.ExportError, '与索引校验值不一致'):
            self.export()
        self.assertEqual((self.profile / 'state.json').read_bytes(), self.source_bytes)
        self.assertEqual((self.library / '笑声.mp3').read_bytes(), b'changed')
        self.assertTrue((self.output / 'EXPORT_INCOMPLETE.txt').is_file())


if __name__ == '__main__':
    unittest.main()
