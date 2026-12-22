"""Muted acceptance: synthetic key input -> service -> FIFO -> Qt decode."""
from pathlib import Path
import json

from PySide6.QtCore import QTimer
from PySide6.QtMultimedia import QMediaPlayer
from .models import PlaybackJob


def run_hotkey_smoke_test(app, window, report_path):
    service, controller = window.hotkey_service, window.controller
    window.settings['master_muted'] = True
    controller.output.setMuted(True)
    controller.output.setVolume(0)
    report = {'ok': False, 'muted': True, 'synthetic_input': True, 'decoded_bytes': 0,
              'requested': [], 'prepared': 0, 'errors': [], 'data_root': str(window.paths.root)}
    phase = 'init'
    finished = False
    sounds = []
    original_names = []

    def finish(error=None):
        nonlocal finished
        if finished:
            return
        finished = True
        if error:
            report['errors'].append(str(error))
        report['ok'] = (not report['errors'] and report['muted'] and report['decoded_bytes'] > 0
                        and report['prepared'] == 3 and len(report['requested']) == 2
                        and report.get('pause_resume') and report.get('stale_trigger_dropped')
                        and report.get('stop_active_while_paused'))
        Path(report_path).parent.mkdir(parents=True, exist_ok=True)
        Path(report_path).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        window.close()
        app.exit(0 if report['ok'] else 1)

    def safe(callback):
        def invoke():
            if finished:
                return
            try:
                callback()
            except Exception as error:
                finish(error)
        return invoke

    def feed(code, down):
        service.feed_event(code, down, device=1)

    def chord(trigger):
        feed(0x18, True)
        feed(trigger, True)
        feed(trigger, False)
        feed(0x18, False)

    @safe
    def begin():
        nonlocal phase, sounds, original_names
        marker = window.paths.root / 'hotkey-smoke.fixture'
        assert marker.is_file(), 'A dedicated hotkey-smoke.fixture is required; refusing to alter another profile'
        sounds = window.storage.sounds
        assert len(sounds) >= 2, 'Need two isolated effect fixtures'
        original_names = [(s['id'], s['name']) for s in sounds]
        # This profile is a disposable, explicitly marked copy. No real user's
        # bindings or mixer settings are changed by the acceptance test.
        for item, trigger in zip(sounds[:2], (0x4f, 0x50)):
            window.storage.update_sound(item['id'], item['name'], item['group'], hotkey={'prefixes': [0x18], 'trigger': trigger})
        window.storage.save_settings({'hotkeys_enabled': True, 'hotkeys_pause': {'prefixes': [0x18], 'trigger': 0x52},
                                      'hotkeys_stop': {'prefixes': [0x18], 'trigger': 0x51}, 'master_muted': True})
        window.settings.update(window.storage.settings)
        window.refresh_library()
        service.configure(window.storage.sounds, enabled=True, pause_binding=window.settings['hotkeys_pause'],
                          stop_binding=window.settings['hotkeys_stop'])
        phase = 'play'
        feed(0x11, True)  # W may remain held throughout the custom chord.
        feed(0x18, True)
        feed(0x4f, True)
        feed(0x4f, True)  # Hardware auto-repeat must not enqueue again.
        feed(0x4f, False)
        feed(0x50, True)
        feed(0x50, False)
        feed(0x18, False)
        feed(0x11, False)
        QTimer.singleShot(100, safe(check_requests))

    def check_requests():
        assert report['requested'] == [s['id'] for s in sounds[:2]], 'Hotkeys did not dispatch exactly once in order'
        changed()

    def changed():
        nonlocal phase
        if phase == 'play' and report['prepared'] == 2 and controller.active is None and not controller.pending:
            phase = 'pause'
            QTimer.singleShot(50, safe(begin_pause))

    def begin_pause():
        chord(0x52)
        QTimer.singleShot(100, safe(check_paused))

    def check_paused():
        assert window.settings['hotkeys_enabled'] is False, 'Global pause was not persisted/applied'
        chord(0x4f)
        QTimer.singleShot(100, safe(check_blocked))

    def check_blocked():
        assert len(report['requested']) == 2, 'Paused sound shortcut played'
        chord(0x52)
        QTimer.singleShot(100, safe(check_resumed))

    def check_resumed():
        nonlocal phase
        assert window.settings['hotkeys_enabled'] is True, 'Global resume failed'
        report['pause_resume'] = True
        feed(0x18, True)  # Keep the prefix held while pausing and stopping.
        window._set_hotkeys_enabled(False)
        phase = 'stop-play'
        for sound in (sounds[0], sounds[1]):
            controller.enqueue(PlaybackJob('sound', sound['name'], source=sound['path']))

    def playing(state):
        nonlocal phase
        if phase == 'stop-play' and state == QMediaPlayer.PlaybackState.PlayingState:
            phase = 'stop-command'
            QTimer.singleShot(30, safe(press_stop))

    def press_stop():
        assert window.settings['hotkeys_enabled'] is False, 'Expected paused sound shortcuts'
        assert controller.active is not None and controller.pending, 'No current clip/pending queue to stop'
        assert controller.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState, 'Clip stopped before the stop shortcut'
        chord(0x51)
        QTimer.singleShot(100, safe(check_stop_shortcut))

    def check_stop_shortcut():
        assert controller.active is None and not controller.pending, 'Stop shortcut failed to clear playback and queue'
        assert window.settings['hotkeys_enabled'] is False, 'Stop command changed shortcut enable state'
        report['stop_active_while_paused'] = True
        window._set_hotkeys_enabled(True)
        feed(0x18, True)
        feed(0x4f, True)
        controller.stop_all()  # Invalidates the already queued signal.
        feed(0x4f, False)
        feed(0x18, False)
        QTimer.singleShot(100, safe(check_stopped))

    def check_stopped():
        assert len(report['requested']) == 2 and controller.active is None and not controller.pending, 'Stale shortcut survived Stop All'
        assert [(s['id'], s['name']) for s in window.storage.sounds] == original_names, 'Editing a binding altered the library'
        report['stale_trigger_dropped'] = True
        report['bindings_persisted'] = all(s.get('hotkey') for s in window.storage.sounds[:2])
        # Validate the packaged Win32 registration as well. No binding remains
        # active during this brief idle lifecycle probe, and no OS key is sent.
        service.configure([], enabled=False, pause_binding=None)
        assert service.start() and service.listening, 'Native background keyboard registration failed'
        report['native_backend_registered'] = True
        service.close()
        assert not service._backend.running, 'Native keyboard listener did not stop'
        thread = service._backend._thread
        assert thread is None or not thread.is_alive(), 'Native message thread leaked'
        report['native_backend_stopped'] = True
        finish()

    def prepared(audio):
        report['prepared'] += 1

    def audio_buffer(buffer):
        if controller.output.volume() != 0 or not controller.output.isMuted():
            report['muted'] = False
            finish('Playback lost mute')
        if buffer.isValid():
            report['decoded_bytes'] += buffer.byteCount()

    service.soundRequested.connect(lambda identifier: report['requested'].append(identifier))
    controller.prepared.connect(prepared)
    controller.player.playbackStateChanged.connect(playing)
    controller.buffer_output.audioBufferReceived.connect(audio_buffer)
    controller.changed.connect(changed)
    controller.status.connect(lambda message: finish(message) if message.startswith(('无法播放', '播放器错误')) else None)
    QTimer.singleShot(30, begin)
    QTimer.singleShot(60000, lambda: finish('Hotkey acceptance timed out'))
