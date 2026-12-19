import hashlib
import io
import json
import tempfile
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from reel_skill_factory import __main__ as cli, backends, demo, library, plugins, worker


class TestActionTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(worker, "STATE_DIR", root / "state"))
        self.config = SimpleNamespace(library_dir=root, editorial=(None,))
        folder = library.draft_dir(self.config, "abc")
        folder.mkdir(parents=True)
        self.skill = folder / "SKILL.md"
        self.skill.write_bytes(b"skill\r\n")
        self.job = root / "jobs/abc"
        self.job.mkdir(parents=True)
        (self.job / "result.json").write_text('{"fidelity_review":{"verdict":"pass"}}')
        self.record = dict(status="draft")
        self.enterContext(patch.object(worker, "JOBS_DIR", self.job.parent))
        self.lock = self.enterContext(patch.object(worker, "worker_lock", return_value=nullcontext()))
        for key, value in [("load_config", self.config), ("configure_models", None),
                           ("load_state", {"abc": self.record}), ("save_state", None)]:
            self.enterContext(patch.object(worker, key, return_value=value))
        self.model = self.enterContext(patch.object(demo, "_model_json"))

    def invoke(self, *args, item="abc", code=0):
        out = io.StringIO()
        with patch("sys.argv", ["vault", "action", "test", item, *args]), redirect_stdout(out):
            self.assertEqual(cli.main(), code)
        result = json.loads(out.getvalue())
        self.assertEqual(result["ok"], code == 0)
        self.assertEqual(result["action"], "test")
        return result

    def generate(self, kind="document", verdict="pass", html=""):
        text = "A detailed demonstration example"
        self.model.side_effect = [
            dict(scenario=text, expected=text, sample_output_md=text, sample_input_md="brief",
                 proof_kind=kind, preview_html=html, motion_stages=[], checklist=["step"], limitations=[]),
            dict(verdict=verdict, summary="summary", gaps=[], evidence=[])]

    def test_usage_log(self):
        self.generate()
        answers = self.model.side_effect
        def model(*args, **kwargs):
            output = self.job / "answer"
            output.write_text("{}")
            backends.get_backend("codex").complete_json(
                prompt="", schema_path=self.skill, output_file=output, workdir=self.job,
                image_paths=[], search=False, runner=lambda *a, **k:
                '{"type":"turn.completed","usage":{"input_tokens":8,"cached_input_tokens":0,"output_tokens":3}}')
            return next(answers)
        self.model.side_effect = model
        result = self.invoke()
        self.assertEqual(result["usage"], dict(calls=2, input=16, cached_input=0, output=6, total=22))
        path = worker.STATE_DIR / "usage.jsonl"
        first = path.read_text("utf8")
        self.assertTrue(first.endswith("\n"))
        entry = json.loads(first)
        self.assertEqual(datetime.fromisoformat(entry.pop("at")).utcoffset(), timedelta(0))
        self.assertEqual(entry, dict(item_id="abc", action="test", ok=True, usage=result["usage"]))
        self.invoke(item="missing", code=1)
        previous, failure = path.read_text("utf8").splitlines()
        self.assertEqual(previous, first.rstrip())
        self.assertFalse(json.loads(failure)["ok"])
        self.assertFalse((worker.STATE_DIR / "vault-activity.json").exists())

    def test_usage_write_failure(self):
        self.generate()
        (worker.STATE_DIR / "usage.jsonl").mkdir(parents=True)
        with redirect_stderr(io.StringIO()) as err:
            result = self.invoke()
        self.assertIn("usage", result)
        self.assertIn("usage.jsonl", err.getvalue())

    def test_pass_and_history(self):
        self.generate()
        sha = hashlib.sha256(self.skill.read_bytes()).hexdigest()
        result = self.invoke("--expected-revision", sha, "--json")
        self.lock.assert_called_once_with(wait=True)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["tested"], "draft")
        self.assertEqual(result["fidelity_verdict"], "pass")
        self.assertEqual(result["revision_sha256"], sha)
        self.assertEqual(result["demo"]["steps"], ["step"])
        rev = demo.skill_revision(self.skill)
        self.assertEqual(result["normalized_revision"], rev)
        self.assertEqual((self.job / f"demos/{rev[:16]}.json").read_bytes(),
                         (self.job / "auto-demo.json").read_bytes())
        self.skill.write_bytes(b"second")
        self.generate(verdict="review")
        self.assertEqual(self.invoke()["status"], "needs_review")
        self.assertEqual([d["revision"] for d in demo.read_demo_history(self.job)],
                         [rev, demo.skill_revision(self.skill)])

    def test_file(self):
        file = self.job / "member.md"
        raw = b"\xef\xbb\xbfmember\r\n"
        file.write_bytes(raw)
        auto = self.job / "auto-demo.json"
        auto.write_bytes(b"draft")
        for status in ("approved", "needs_review"):
            self.record["status"] = status
            self.generate()
            response = self.invoke("--skill-file", str(file), "--json")
            self.assertEqual(response["tested"], "file")
            self.assertIsNone(response["fidelity_verdict"])
            self.assertEqual(response["revision_sha256"], hashlib.sha256(raw).hexdigest())
            rev = hashlib.sha256(b"member\n").hexdigest()
            self.assertEqual(response["normalized_revision"], rev)
            self.assertTrue((self.job / f"demos/{rev[:16]}.json").is_file())
            self.assertEqual(self.record, {"status": status})
            self.assertEqual(auto.read_bytes(), b"draft")
            for call in self.model.call_args_list[-2:]:
                self.assertEqual(call.args[4]["skill"], "member\n")
        worker.save_state.assert_not_called()
        self.lock.assert_called_with(wait=True)

    def test_merged(self):
        ids = ["xyz", "abc"]
        for source in ids:
            folder = self.job.parent / source
            folder.mkdir(exist_ok=True)
            (folder / "result.json").write_text(json.dumps({"source_map": {"lessons": [
                {"id": "L1", "lesson": source}]}}))
        category = next(c["id"] for c in plugins.taxonomy()["categories"] if c["id"] != "bandeja")
        root = self.config.library_dir / "plugins" / category
        root.mkdir(parents=True)
        (root / "plugin.lock.json").write_text(json.dumps({"members": [
            {"source_videos": [{"item_id": s} for s in ids]}]}))
        self.generate()
        self.invoke("--skill-file", str(self.skill))
        lessons = self.model.call_args.args[4]["source_map"]["lessons"]
        self.assertEqual([lesson["id"] for lesson in lessons], ["xyz:L1", "abc:L1"])

    def test_file_errors(self):
        args = ("--skill-file", str(self.skill))
        with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit) as error:
            self.invoke(*args, "--expected-revision", "0"*64)
        self.assertEqual(error.exception.code, 2)
        self.invoke(*args, item="missing", code=1)
        for raw in (b"\xff", b"x" * (200 * 1024 + 1)):
            self.skill.write_bytes(raw)
            self.invoke(*args, code=1)
        self.skill.write_bytes(b"skill")
        self.record["lifecycle"] = "discarded"
        self.invoke(*args, code=1)
        self.model.assert_not_called()

    def test_visual(self):
        for kind in ("interface_motion", "interface_static"):
            self.generate(kind, html="<html><script></script></html>")
            result = self.invoke()
            self.assertEqual(result["status"], "needs_review")
            self.assertIn("falta prueba visual", result["gaps"])
        self.generate("interface_static", html="<html>Example</html>")
        self.assertEqual(self.invoke()["status"], "passed")

    def test_errors(self):
        self.assertIn("cambió", self.invoke("--expected-revision", "0"*64, code=1)["message"])
        self.invoke(item="missing", code=1)
        self.record["status"] = "approved"
        self.invoke(code=1)
        self.model.assert_not_called()
        self.record["status"] = "draft"
        self.model.side_effect = RuntimeError("/private/file")
        self.assertNotIn("/private", self.invoke(code=1)["message"])
