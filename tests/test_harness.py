import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reel_skill_factory import backends, harness, lifecycle
from reel_skill_factory.core import Config, WorkflowError, load_config
from reel_skill_factory.setup_config import configure
from reel_skill_factory.vault import render_vault


class ProfileTests(unittest.TestCase):
    def test_each_harness_installs_where_it_discovers_skills(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(Path, "home", return_value=Path(temp)), \
             patch.dict("os.environ", {"XDG_CONFIG_HOME": str(Path(temp) / "xdg")}):
            home = Path(temp)
            self.assertEqual(harness.skill_dirs("claude"), [home / ".claude" / "skills"])
            self.assertIn(home / ".agents" / "skills", harness.skill_dirs("codex"))
            self.assertEqual(harness.skill_dirs("opencode"), [home / "xdg" / "opencode" / "skills"])
            override = (home / "mine",)
            self.assertEqual(harness.skill_dirs("claude", override), [home / "mine"])

    def test_invocation_hint_matches_each_harness(self):
        self.assertEqual(harness.invocation("codex", "mi-skill"), "$mi-skill")
        self.assertEqual(harness.invocation("claude", "mi-skill"), "/mi-skill")
        self.assertEqual(harness.invocation("opencode", "mi-skill"), "@mi-skill")
        self.assertEqual(harness.invocation("custom", "mi-skill", "usa {name}"), "usa mi-skill")

    def test_detects_installed_clis(self):
        with patch.object(harness.shutil, "which", side_effect=lambda name: "/bin/x" if name == "opencode" else None), \
             patch.object(harness, "codex_desktop_cli", return_value=None):
            self.assertEqual(harness.detect_harnesses(), ["opencode"])

    @unittest.skipUnless(sys.platform == "win32", "Codex Desktop's CLI folder only exists on Windows")
    def test_finds_codex_desktop_cli_outside_path(self):
        with tempfile.TemporaryDirectory() as temp:
            cli = Path(temp) / "OpenAI" / "Codex" / "bin" / "abc123" / "codex.exe"
            cli.parent.mkdir(parents=True)
            cli.write_bytes(b"")
            with patch.dict("os.environ", {"LOCALAPPDATA": temp}), \
                 patch.object(harness.shutil, "which", return_value=None):
                self.assertEqual(harness.find_executable("codex"), str(cli))
                self.assertIn("codex", harness.detect_harnesses())
                self.assertIsNone(harness.find_executable("claude"))

    def test_unknown_harness(self):
        with self.assertRaises(ValueError):
            harness.get_profile("vim")


class ConfigTests(unittest.TestCase):
    def write(self, folder, **extra):
        path = Path(folder) / "config.json"
        path.write_text(json.dumps({"inbox_dir": folder, **extra}), encoding="utf-8")
        return path

    def test_harness_fields(self):
        with tempfile.TemporaryDirectory() as temp:
            config = load_config(self.write(temp, harness="opencode", invocation_hint="@{name}",
                                            skill_dirs=[str(Path(temp) / "skills")]))
            self.assertEqual(config.harness, "opencode")
            self.assertEqual(config.skill_dirs, (Path(temp) / "skills",))
            self.assertEqual(load_config(self.write(temp, model_backend="claude")).harness, "claude")
            for bad in ({"harness": "custom"}, {"harness_command": "texto"}, {"skill_dirs": ["relativa"]},
                        {"invocation_hint": "sin marcador"}):
                with self.subTest(bad=bad), self.assertRaises(WorkflowError):
                    load_config(self.write(temp, **bad))
            custom = load_config(self.write(temp, harness="custom", harness_command=["mi-cli", "{prompt_file}"]))
            self.assertEqual(custom.harness_command, ("mi-cli", "{prompt_file}"))

    def test_configure_records_detected_or_requested_harness(self):
        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as inbox:
            path = Path(temp) / "config.local.json"
            with patch("reel_skill_factory.setup_config.detect_harnesses", return_value=["claude"]):
                configure(path, Path(inbox))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["harness"], "claude")
            configure(path, Path(inbox), harness="opencode")
            self.assertEqual(load_config(path).harness, "opencode")


class TemplateBackendTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.schema = self.folder / "schema.json"
        self.schema.write_text('{"type": "object"}', encoding="utf-8")

    def test_opencode_runs_with_readonly_project_config_and_parses_events(self):
        events = "\n".join([
            json.dumps({"type": "step_start"}),
            json.dumps({"type": "text", "part": {"text": "Listo:\n```json\n{\"status\": \"ok\"}\n```"}}),
            "línea que no es JSON",
        ])
        calls = []

        def runner(command, **kwargs):
            if command[-1] == "--version":
                return "2.0.1"
            calls.append((command, kwargs))
            return events

        backend = backends.get_backend("opencode")
        answer = backend.complete_json(prompt="P", schema_path=self.schema, output_file=self.folder / "o.json",
                                       workdir=self.folder, image_paths=[], search=False, runner=runner)
        self.assertEqual(json.loads(answer), {"status": "ok"})
        self.assertEqual(calls[0][0][:2], ["opencode", "run"])
        rules = json.loads((self.folder / "opencode.json").read_text(encoding="utf-8"))["permissions"]
        self.assertEqual(rules[0], {"action": "*", "resource": "*", "effect": "deny"})
        self.assertNotIn("webfetch", json.dumps(rules))
        self.assertIn("Responde SOLO", (self.folder / "prompt.md").read_text(encoding="utf-8"))

    def test_opencode_1x_gets_permission_object(self):
        self.assertEqual(backends.opencode_config_format("1.17.9"), "v1")
        self.assertEqual(backends.opencode_config_format("opencode 2.3.0"), "v2")
        self.assertEqual(backends.opencode_config_format(None), "v1")
        config = backends.opencode_readonly_config(search=False, config_format="v1")
        self.assertEqual(config["permission"]["bash"], "deny")
        self.assertEqual(config["permission"]["webfetch"], "deny")

    def test_error_events_are_not_mistaken_for_answers(self):
        stream = json.dumps({"type": "error", "error": {"name": "APIError",
                                                        "data": {"message": "model does not support chat"}}})
        with self.assertRaisesRegex(backends.HarnessReportedError, "does not support chat"):
            backends.answer_from_output(stream)

    def test_answer_after_retried_error_is_accepted(self):
        stream = "\n".join([
            json.dumps({"type": "error", "error": {"data": {"message": "Request too large"}}}),
            json.dumps({"type": "text", "part": {"text": '{"verdict": "pass"}'}}),
        ])
        self.assertEqual(json.loads(backends.answer_from_output(stream)), {"verdict": "pass"})

    def test_opencode_allows_web_only_for_search_stages(self):
        rules = json.dumps(backends.opencode_readonly_config(search=True))
        self.assertIn("websearch", rules)
        self.assertNotIn('"shell"', rules)

    def test_custom_command_placeholders_and_output_file(self):
        def runner(command, **kwargs):
            Path(command[command.index("--out") + 1]).write_text('{"verdict": "pass"}', encoding="utf-8")
            self.assertTrue(Path(command[1]).is_file())
            return "ruido"

        backend = backends.get_backend("custom", ["mi-cli", "{prompt_file}", "--out", "{output_file}"])
        answer = backend.complete_json(prompt="P", schema_path=self.schema, output_file=self.folder / "o.json",
                                       workdir=self.folder, image_paths=[], search=False, runner=runner)
        self.assertEqual(json.loads(answer), {"verdict": "pass"})

    def test_custom_without_command_is_rejected(self):
        with self.assertRaises(ValueError):
            backends.get_backend("custom")

    def test_template_backends_refuse_trials(self):
        with self.assertRaises(backends.TrialNotSupported):
            backends.get_backend("opencode").run_trial(prompt="P", workspace=self.folder,
                                                       output_file=self.folder / "a.txt", runner=lambda *a, **k: "")


class ModelSelectionTests(unittest.TestCase):
    def test_model_flag_per_harness(self):
        self.assertEqual(backends.get_backend("codex", model="gpt-x")._model_args(), ["-m", "gpt-x"])
        self.assertEqual(backends.get_backend("claude", model="opus")._model_args(), ["--model", "opus"])
        command = backends.get_backend("opencode", model="groq/llama").command
        self.assertEqual(command[-3:-1], ("-m", "groq/llama"))
        self.assertIn("--pure", command)
        self.assertNotIn("-m", backends.get_backend("opencode").command)

    def test_model_name_cannot_inject_flags(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "c.json"
            path.write_text(json.dumps({"inbox_dir": temp, "harness_model": "--dangerously"}), encoding="utf-8")
            with self.assertRaises(WorkflowError):
                load_config(path)


class TrialTests(unittest.TestCase):
    def test_claude_trial_can_only_read_and_write_files(self):
        with tempfile.TemporaryDirectory() as temp:
            calls = []

            def runner(command, **kwargs):
                calls.append((command, kwargs))
                return json.dumps({"is_error": False, "result": "Hecho"})

            answer = backends.ClaudeCodeBackend().run_trial(prompt="P", workspace=Path(temp),
                                                            output_file=Path(temp) / "a.txt", runner=runner)
            command, kwargs = calls[0]
            self.assertEqual(answer, "Hecho")
            self.assertEqual(kwargs["cwd"], Path(temp))
            self.assertEqual(command[command.index("--allowedTools") + 1], "Read,Write,Edit")
            self.assertIn("Bash", command[command.index("--disallowedTools") + 1])

    def test_evaluate_reports_unsupported_harness_clearly(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = Config(root, "base", 60, library_dir=root / "private", harness="opencode")
            job, draft = root / "jobs" / "X", root / "private" / "drafts" / "X"
            draft.mkdir(parents=True)
            (draft / "SKILL.md").write_text("---\nname: x\ndescription: d\n---\n\nHaz algo útil.\n", encoding="utf-8")
            with patch.object(lifecycle, "_job", return_value=(job, draft)), \
                 self.assertRaisesRegex(WorkflowError, "no está disponible"):
                lifecycle.evaluate(config, "X", "A" * 30, "B" * 30)
            report = json.loads(next((job / "evaluations").glob("*/report.json")).read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "failed")

    def test_install_targets_follow_configured_harness(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(Path, "home", return_value=Path(temp)):
            config = Config(Path(temp), "base", 60, harness="claude")
            self.assertEqual(lifecycle.install_targets(config), [Path(temp) / ".claude" / "skills"])
            self.assertEqual(lifecycle.install_targets(config, [Path("x")]), [Path("x")])


class VaultHintTests(unittest.TestCase):
    def test_vault_shows_harness_specific_invocation(self):
        with tempfile.TemporaryDirectory() as temp:
            html = render_vault({}, Path(temp) / "jobs", Path(temp), invocation="/{name}",
                                harness_label="Claude Code")
            self.assertNotIn("Codex", html)


if __name__ == "__main__":
    unittest.main()
