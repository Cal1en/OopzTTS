"""Prepare two synthetic, silent-output-only QA effects and a marked profile."""
import array
import json
import math
from pathlib import Path
import sys
import wave

from oopz_tts.models import AppPaths
from oopz_tts.storage import Storage

root = Path(sys.argv[1]).resolve()
if root.exists():
    raise SystemExit('Refusing to overwrite an existing QA profile')
root.mkdir(parents=True)
storage = Storage(AppPaths(root, portable='--portable' in sys.argv[2:]))
for index in (1, 2):
    fixture = root / f'tone-{index}.wav'
    with wave.open(str(fixture), 'wb') as output:
        output.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
        samples = array.array('h')
        for i in range(48000):
            value = int(2000 * math.sin(2 * math.pi * (330 + index * 110) * i / 48000))
            samples.extend((value, value))
        output.writeframes(samples.tobytes())
    storage.import_sound(fixture, name=f'快捷键验收{index}', group='QA')
    fixture.unlink()
storage.save_settings({'master_muted': True, 'offline_fallback': False})
(root / 'hotkey-smoke.fixture').write_text('Disposable QA profile; no live data.\n', encoding='utf-8')
print(json.dumps({'ok': True, 'sounds': len(storage.sounds)}))
