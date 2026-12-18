"""Fail if the runner cannot render the Chinese labels used by installed journeys."""
import json
from pathlib import Path
import re
import subprocess
import sys

paths = [Path('web/src/i18n.tsx'), Path('web/src/locales/direction.ts'),
         Path('tests/browser/direction_flow.mjs'), Path('tests/browser/work_learning_flow.mjs')]
chars = sorted(set(re.findall(r'[\u3400-\u9fff]', ''.join(p.read_text(encoding='utf-8') for p in paths))))
if not chars:
    raise RuntimeError('No Chinese labels found')
missing = [f'U+{ord(c):04X}' for c in chars if not subprocess.check_output(
    ['fc-list', f':charset={ord(c):x}', 'family'], text=True).strip()]
print(json.dumps({'characters': len(chars), 'missing': missing}))
sys.exit(bool(missing))
