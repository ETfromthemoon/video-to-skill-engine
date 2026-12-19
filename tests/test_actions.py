import hashlib
import io
import json
import tempfile
import unittest
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from reel_skill_factory import __main__ as cli, backends, worker
from reel_skill_factory.vault_server import VaultApp, WorkflowError


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(worker, "STATE_DIR", self.root))

    def call(self, name, raw):
        output = self.root / "answer"
        output.write_text("original")
        def runner(command, **kwargs):
            if name == "codex":
                self.assertIn("--json", command)
            return raw
        answer = backends.get_backend(name).run_trial(
            prompt="test", workspace=self.root, output_file=output, runner=runner)
        self.assertEqual(answer, "original")

    def test_error_usage(self):
        def fail(*args, **kwargs):
            self.call("codex", '{"type":"turn.completed","usage":{"input_tokens":7,"output_tokens":3}}')
            raise WorkflowError("failed")
        with patch.object(worker, "process_inbox", side_effect=fail):
            code, data = self.invoke()
        self.assertEqual(code, 1)
        self.assertEqual(data["usage"], dict(calls=1, input=7, cached_input=None, output=3, total=10))

    def test_missing_usage(self):
        def fail(*args, **kwargs):
            self.call("codex", "{}")
            raise WorkflowError("failed")
        with patch.object(worker, "process_inbox", side_effect=fail):
            _, data = self.invoke()
        self.assertEqual(data["usage"], dict(calls=1, input=None, cached_input=None, output=None, total=None))

    def invoke(self, *extra, feedback="Falta el paso visual", item="abc"):
        out = io.StringIO()
        argv = ["vault", "action", "correct", item, "--feedback", feedback, "--json", *extra]
        with (
            patch("sys.argv", argv),
            patch.object(cli, "load_config"),
            patch.object(cli, "configure_models") as configure,
            redirect_stdout(out),
        ):
            code = cli.main()
        if not code:
            configure.assert_called_once()
        return code, json.loads(out.getvalue())

    def test_success(self):
        with tempfile.TemporaryDirectory() as folder:
            skill = Path(folder) / "SKILL.md"
            record = {"status": "draft", "draft_path": str(skill)}

            def process(path, options):
                self.call("codex", 'noise\n{"usage":{"input_tokens":4,"cached_input_tokens":2,"output_tokens":1}}')
                self.call("claude", json.dumps(dict(result="original", usage=dict(
                    input_tokens=5, cache_read_input_tokens=1, output_tokens=2)), indent=2))
                print("Procesando")
                skill.write_bytes(b"nuevo\r\n")
                return 1, 0

            with (
                patch.object(worker, "process_inbox", side_effect=process),
                patch.object(worker, "load_state", return_value={"abc": record}),
            ):
                code, data = self.invoke()
            self.assertEqual(code, 0)
            self.assertEqual(
                data,
                dict(
                    ok=True,
                    action="correct",
                    usage=dict(calls=2, input=9, cached_input=3, output=3, total=12),
                    item_id="abc",
                    status="draft",
                    message="Borrador corregido. Revisa la nueva demostración.",
                    revision_sha256=hashlib.sha256(skill.read_bytes()).hexdigest(),
                ),
            )

    def test_invalid(self):
        with patch.object(worker, "process_inbox") as process:
            for kwargs in ({"feedback": "corto"}, {"feedback": "x" * 2001}, {"item": "../abc"}):
                code, data = self.invoke(**kwargs)
                self.assertEqual(code, 1)
                self.assertFalse(data["ok"])
            process.assert_not_called()

    def test_busy(self):
        with (
            patch.object(worker, "load_config", return_value=object()),
            patch.object(worker, "worker_lock", return_value=nullcontext(False)) as lock,
        ):
            code, data = self.invoke("--no-wait")
            lock.assert_called_once_with(skip_if_busy=True)
            self.assertEqual(code, 1)
            self.assertIn("ocupado", data["message"].lower())

    def test_messages(self):
        with patch.object(VaultApp, "__post_init__"):
            app = VaultApp(Path("config"))
        app.config = object()
        form = {"feedback": "Falta el paso visual"}
        record = {"retry_error": "Fallo /private/path password=abc123", "error": "otro", "status": "draft"}
        with (
            patch.object(worker, "process_inbox", side_effect=[(1, 0), (0, 1), (0, 1)]),
            patch.object(worker, "load_state", return_value={"abc": record}),
        ):
            self.assertEqual(
                app.run_action("correct", "abc", form.get), "Borrador corregido. Revisa la nueva demostración."
            )
            with self.assertRaises(WorkflowError) as error:
                app.run_action("correct", "abc", form.get)
            self.assertEqual(str(error.exception), record["retry_error"])
            code, data = self.invoke()
            self.assertEqual(code, 1)
            self.assertNotRegex(data["message"], "private|abc123")
            self.assertEqual(data["status"], "draft")
