"""Opt-in live test: the HTTP repair button fixes an isolated, deliberately broken fixture.

Requires a logged-in Codex CLI. Uses model credits; never edits the engine or a
personal skill. Artifacts remain under .local-state/ for inspection.
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    fixture = ROOT / '.local-state' / ('repair-smoke-' + uuid.uuid4().hex[:8])
    # Inherit normal workspace permissions. Windows private temp directories may
    # not be readable by the unelevated Codex sandbox.
    fixture.mkdir(parents=True)
    for name in ('reel_skill_factory', 'prompts'):
        shutil.copytree(ROOT / name, fixture / name, ignore=shutil.ignore_patterns('__pycache__'))
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    git = shutil.which('git')
    if git:
        subprocess.run([git, 'init', '--quiet', str(fixture)], check=True, capture_output=True,
                       creationflags=flags, timeout=30)
    (fixture / 'repair_fixture.py').write_text('def add(a, b):\n    return a - b\n', encoding='utf-8')
    tests = fixture / 'tests'
    tests.mkdir()
    (tests / 'test_repair_fixture.py').write_text(
        'import unittest\nfrom repair_fixture import add\nclass TestAdd(unittest.TestCase):\n'
        '    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n', encoding='utf-8')
    (fixture / 'inbox').mkdir()
    config = fixture / 'config.local.json'
    config.write_text(json.dumps({'inbox_dir': str(fixture / 'inbox'),
                                 'library_dir': str(fixture.parent / (fixture.name + '-library'))}), encoding='utf-8')
    sys.path.insert(0, str(fixture))
    from reel_skill_factory import vault_server, worker
    worker.save_state({'REPAIRSMOKE': {'status': 'failed', 'error':
        'La prueba tests/test_repair_fixture.py falla: add(2,3) devuelve -1 en lugar de 5. '
        'Corrige repair_fixture.py y ejecuta unittest discover -s tests -p test_repair_fixture.py. '
        'Es un fixture aislado de prueba.'}})
    server, app = vault_server.make_server(config, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f'http://127.0.0.1:{app.port}'
        data = urllib.parse.urlencode({'token': app.token, 'item_id': 'REPAIRSMOKE', 'action': 'repair'}).encode()
        request = urllib.request.Request(url + '/action', data=data, headers={'Origin': url})
        with urllib.request.urlopen(request, timeout=10) as response:
            assert response.status == 200
        print(f'Reparación solicitada desde HTTP. Evidencia privada: {fixture}', flush=True)
        deadline = time.monotonic() + 1050
        while 'REPAIRSMOKE' in app.activity.busy and time.monotonic() < deadline:
            time.sleep(1)
        if 'REPAIRSMOKE' in app.activity.busy:
            raise RuntimeError('La reparación no terminó dentro del límite')
        print(app.activity.texts().get('REPAIRSMOKE'), flush=True)
        # Verify behavior independently of the agent's report and editable tests.
        check = subprocess.run([sys.executable, '-c',
                                'from repair_fixture import add; assert add(2,3)==5; assert add(-2,3)==1'],
                               cwd=fixture, capture_output=True, text=True, creationflags=flags, timeout=30)
        if check.returncode:
            print(check.stderr, file=sys.stderr)
            return 1
        print('PASS: botón HTTP, helper, Codex real, corrección y comprobación independiente.', flush=True)
        return 0
    finally:
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    raise SystemExit(main())
