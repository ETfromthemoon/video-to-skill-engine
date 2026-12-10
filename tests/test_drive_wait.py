import contextlib
import io
import json
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reel_skill_factory.core import load_config


class DriveWaitTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inbox = self.root / "inbox"
        self.config = self.root / "config.json"
        self.state = self.root / "state"
        self.record = self.state / "drive-wait.json"
        self.write_config()

    def write_config(self, **overrides):
        self.config.write_text(json.dumps({
            "inbox_dir": str(self.inbox), "library_dir": str(self.root / "library"), **overrides,
        }), encoding="utf-8")

    def run_cli(self, now, command="once"):
        output = io.StringIO()
        def process_config(config_path, options):
            load_config(config_path)
            return (0, 0)

        with patch("sys.argv", ["reel_skill_factory", "--config", str(self.config), command]), \
                patch("reel_skill_factory.worker.STATE_DIR", self.state), \
                patch("time.time", return_value=now), \
                patch("reel_skill_factory.worker.process_inbox", side_effect=process_config) as process, \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            with self.assertRaises(SystemExit) as result:
                runpy.run_module("reel_skill_factory", run_name="__main__")
        return result.exception.code, output.getvalue(), process

    def test_wait_preserves_first_absence_and_accepts_exact_limit(self):
        code, output, process = self.run_cli(1000)
        self.assertEqual(code, 0)
        self.assertIn(f"Esperando Drive: la carpeta {self.inbox} aún no está disponible; se reintenta en el próximo ciclo.", output)
        process.assert_not_called()
        original = self.record.read_bytes()
        code, _, process = self.run_cli(8200)
        self.assertEqual(code, 0)
        self.assertEqual(self.record.read_bytes(), original)
        process.assert_not_called()

    def test_expired_wait_fails_and_reports_start(self):
        self.run_cli(1000)
        code, output, process = self.run_cli(8201)
        self.assertEqual(code, 1)
        self.assertIn("desde 1970-01-01T00:16:40+00:00", output)
        process.assert_not_called()
        self.assertTrue(self.record.exists())

    def test_recovery_clears_record_and_processes_normally(self):
        self.run_cli(1000)
        self.assertTrue(self.record.exists())
        self.inbox.mkdir()
        code, _, process = self.run_cli(8201)
        self.assertEqual(code, 0)
        self.assertFalse(self.record.exists())
        process.assert_called_once()

    def test_invalid_library_fails_even_when_inbox_missing(self):
        self.write_config(library_dir="relative")
        code, output, process = self.run_cli(1000)
        self.assertEqual(code, 1)
        self.assertIn("library_dir", output)
        self.assertFalse(self.record.exists())
        process.assert_not_called()

    def test_vault_keeps_missing_inbox_error(self):
        code, output, _ = self.run_cli(1000, "vault")
        self.assertEqual(code, 1)
        self.assertIn("No existe la carpeta de Drive sincronizada", output)
        self.assertFalse(self.record.exists())

    def test_existing_file_is_not_treated_as_drive_wait(self):
        self.inbox.write_text("not a directory", encoding="utf-8")
        code, _, process = self.run_cli(1000)
        self.assertEqual(code, 1)
        self.assertFalse(self.record.exists())
        process.assert_not_called()
