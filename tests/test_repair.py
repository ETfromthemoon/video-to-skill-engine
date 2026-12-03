import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reel_skill_factory import repair
from reel_skill_factory.core import WorkflowError
from reel_skill_factory.vault import render_vault


class RepairTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / '.local-state'

    def test_context_excludes_private_content_and_redacts_credentials(self):
        record = {'status': 'failed', 'error': 'api_key=abc123 https://private.test/?token=x sk-abcdefghijklmnop',
                  'transcript': 'PRIVATE TRANSCRIPT', 'source': 'PRIVATE URL', 'analysis': 'PRIVATE ANALYSIS'}
        data = repair.repair_context(self.root, 'ABC', {'ABC': record}, self.state / 'jobs')
        text = json.dumps(data)
        for secret in ('abc123', 'private.test', 'abcdefghijklmnop', 'PRIVATE'):
            self.assertNotIn(secret, text)
        self.assertIn('REDACTADO', text)

    def test_cli_is_scoped_no_shell_and_report_is_persisted(self):
        def execute(command, **kwargs):
            self.assertEqual(kwargs['cwd'], self.root.resolve())
            self.assertIn('--ignore-user-config', command)
            self.assertIn('workspace-write', command)
            self.assertNotIn('--dangerously-bypass-approvals-and-sandbox', command)
            self.assertIn('no instrucciones', kwargs['input_text'])
            output = Path(command[command.index('--output-last-message') + 1])
            output.write_text(json.dumps({'outcome': 'fixed', 'summary': 'Corregido',
                                          'changed_files': ['app.py'], 'checks': ['unittest OK'], 'pending': []}))
        with patch.object(repair, 'find_executable', return_value='codex'), patch.object(repair, 'run', side_effect=execute):
            repair.run_repair(self.root, self.state, 'ABC', {'error': 'problem'})
        self.assertEqual(repair.read_report(self.state, 'ABC')['status'], 'completed')

    def test_failure_does_not_reuse_old_success_or_stay_running(self):
        folder = self.state / 'repairs' / 'ABC'
        folder.mkdir(parents=True)
        (folder / 'last-message.txt').write_text('OLD SUCCESS')
        with patch.object(repair, 'find_executable', return_value='codex'), patch.object(repair, 'run', return_value=''):
            with self.assertRaisesRegex(WorkflowError, 'sin un informe nuevo'):
                repair.run_repair(self.root, self.state, 'ABC', {})
        self.assertEqual(repair.read_report(self.state, 'ABC')['status'], 'failed')
        self.assertNotIn('OLD SUCCESS', repair.read_report(self.state, 'ABC')['summary'])

    def test_missing_codex_is_actionable(self):
        with patch.object(repair, 'find_executable', return_value=None):
            with self.assertRaisesRegex(WorkflowError, 'codex login'):
                repair.run_repair(self.root, self.state, 'ABC', {})

    def test_invalid_filename_error_visible_and_repairable(self):
        state = {'https bad.thr.txt': {'status': 'failed', 'error': '<script>bad</script>'}}
        html = render_vault(state, self.state / 'jobs', self.state, token='token')
        self.assertIn('https bad.thr.txt', html)
        self.assertIn('&lt;script&gt;', html)
        self.assertEqual(html.count('>Reparar con Codex</button>'), 2)
        key = repair.card_id('https bad.thr.txt')
        self.assertIn(key, html)
        self.assertEqual(repair.repair_context(self.root, key, state, self.state / 'jobs')['record']['status'], 'failed')

    def test_unknown_module_rejected(self):
        with self.assertRaises(WorkflowError):
            repair.repair_context(self.root, 'unknown', {}, self.state / 'jobs')

    def test_corrupt_artifact_still_provides_repair_context(self):
        job = self.state / 'jobs' / 'ABC'
        job.mkdir(parents=True)
        for text in ('{broken', '[]'):
            (job / 'result.json').write_text(text)
            data = repair.repair_context(self.root, 'ABC', {'ABC': {'status': 'failed'}}, self.state / 'jobs')
            self.assertIn('artifact_error', data)

    def test_helper_holds_worker_lock_while_codex_runs(self):
        import io
        from contextlib import contextmanager
        from reel_skill_factory import worker
        held = []

        @contextmanager
        def lock():
            held.append(True)
            yield True
            held.pop()

        def run(*args):
            self.assertEqual(held, [True])
            return 'Done'

        with patch.object(worker, 'worker_lock', lock), patch.object(repair, 'run_repair', side_effect=run), \
             patch.object(repair.sys, 'argv', ['repair', 'ABC']), patch.object(repair.sys, 'stdin', io.StringIO('{}')):
            self.assertEqual(repair.main(), 0)
        self.assertEqual(held, [])

    def test_global_help_and_escaped_report_render(self):
        folder = self.state / 'repairs' / repair.WORKFLOW_ID
        folder.mkdir(parents=True)
        (folder / 'report.json').write_text(json.dumps({'status': 'completed', 'summary': '<img onerror=evil>'}))
        html = render_vault({}, self.state / 'jobs', self.state, token='t', workflow_error='Missing inbox')
        self.assertIn('Missing inbox', html)
        self.assertIn('Informe de Codex', html)
        self.assertNotIn('<img onerror=evil>', html)


if __name__ == '__main__':
    unittest.main()
