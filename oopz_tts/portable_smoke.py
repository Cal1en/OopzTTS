"""Hidden, muted acceptance of an extracted, relocated portable archive."""
import hashlib
import json
from pathlib import Path

from PySide6.QtCore import QTimer


def run_portable_smoke_test(app, window, report_path):
    controller = window.controller
    window.settings['master_muted'] = True
    controller.output.setMuted(True)
    controller.output.setVolume(0)
    report = {'ok': False, 'portable': window.paths.portable, 'muted': True,
              'data_root': str(window.paths.root), 'sounds': 0, 'prepared': 0,
              'decoded_bytes': 0, 'errors': []}
    finished = False
    selected = []

    def finish(error=None):
        nonlocal finished
        if finished:
            return
        finished = True
        if error:
            report['errors'].append(str(error))
        report['ok'] = (not report['errors'] and report['portable'] and report['muted']
                        and report['prepared'] == len(selected) and report['decoded_bytes'] > 0)
        Path(report_path).parent.mkdir(parents=True, exist_ok=True)
        Path(report_path).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        window.close()
        app.exit(0 if report['ok'] else 1)

    def begin():
        try:
            root = window.paths.root.resolve()
            library = window.storage.library_directory
            assert library.is_relative_to(root), 'Library escaped portable profile'
            serialized = json.loads((root / 'state.json').read_text(encoding='utf-8'))
            assert all(not Path(s['path']).is_absolute() for s in serialized['sounds']), 'Absolute paths in portable state'
            sounds = window.storage.sounds
            assert sounds, 'No sounds bundled'
            for sound in sounds:
                path = Path(sound['path'])
                assert path.is_file() and path.is_relative_to(root), 'Missing or external sound'
                if sound.get('content_sha256'):
                    assert hashlib.sha256(path.read_bytes()).hexdigest() == sound['content_sha256'], 'Sound bytes changed'
            report['sounds'] = len(sounds)
            selected.extend(sounds[:2])
            for sound in selected:
                window.play_library_sound(sound['id'])
        except Exception as error:
            finish(error)

    def prepared(audio):
        if not audio.path.resolve().is_relative_to(window.paths.cache.resolve()):
            finish('Playback cache escaped portable profile')
            return
        report['prepared'] += 1

    def buffer(audio):
        if controller.output.volume() != 0 or not controller.output.isMuted():
            report['muted'] = False
            finish('Mute not preserved')
            return
        if audio.isValid():
            report['decoded_bytes'] += audio.byteCount()

    def changed():
        if selected and report['prepared'] == len(selected) and controller.active is None and not controller.pending:
            QTimer.singleShot(50, finish)

    controller.prepared.connect(prepared)
    controller.buffer_output.audioBufferReceived.connect(buffer)
    controller.changed.connect(changed)
    controller.status.connect(lambda message: finish(message) if message.startswith(('无法播放', '播放器错误')) else None)
    QTimer.singleShot(30, begin)
    QTimer.singleShot(60000, lambda: finish('Portable acceptance timed out'))
