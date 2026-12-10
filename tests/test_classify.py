import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from reel_skill_factory import __main__ as cli, core, worker
from reel_skill_factory.classify import classify_skill, set_category
from reel_skill_factory.core import Config, WorkflowError
from reel_skill_factory.library import save_draft


class ClassificationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name, value in (("STATE_DIR", self.root / "state"),
                            ("STATE_PATH", self.root / "state" / "results.sqlite3"),
                            ("LEGACY_STATE_PATH", self.root / "state" / "results.json"),
                            ("JOBS_DIR", self.root / "jobs")):
            patcher = patch.object(worker, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.config = Config(self.root, "base", 60, library_dir=self.root / "library")
        self.draft = self.config.library_dir / "drafts" / "ABC123"
        self.draft.mkdir(parents=True)
        self.skill = self.draft / "SKILL.md"
        self.skill.write_text("---\nname: sample\n---\nDiseña una interfaz.\n", encoding="utf-8")
        self.meta = self.draft / "metadata.json"
        self.meta.write_text('{"slug":"sample"}', encoding="utf-8")
        self.job = self.root / "jobs" / "ABC123"
        self.job.mkdir(parents=True)
        self.answer = {"category": "crececonia-diseno", "confidence": 0.91,
                       "use_when": "Diseñar UI", "techniques": ["jerarquía"], "overlaps": []}

    def metadata(self):
        return json.loads(self.meta.read_text(encoding="utf-8"))

    def test_fixture_never_renders_vault_into_repository_state(self):
        with patch.object(worker, "write_vault") as render:
            worker._refresh_vault({})
        self.assertTrue(render.call_args.args[2].is_relative_to(self.root))

    def test_valid_low_confidence_and_unknown_category(self):
        for category, confidence, expected in (("crececonia-diseno", .91, "crececonia-diseno"),
                                                ("crececonia-diseno", .4, "bandeja"),
                                                ("inventada", .91, "bandeja")):
            with self.subTest(category=category, confidence=confidence), \
                 patch.object(core, "_model_json", return_value={**self.answer, "category": category,
                                                                    "confidence": confidence}) as model:
                result = classify_skill(self.config, "ABC123", self.job, task_intent="mejorar panel", force=True)
            self.assertEqual(result["category"], expected)
            self.assertEqual(self.metadata()["classification"], result)
            self.assertEqual(result["source"], "model")
            self.assertEqual(result["revision_sha256"], hashlib.sha256(self.skill.read_bytes()).hexdigest())
            self.assertEqual(model.call_args.args[:3], ("classify_skill.md", "classify_skill_schema.json", "classification.json"))
            self.assertEqual(model.call_args.args[4]["task_intent"], "mejorar panel")

    def test_manual_is_never_overwritten(self):
        manual = set_category(self.config, "ABC123", "crececonia-web")
        with patch.object(core, "_model_json") as model:
            self.assertEqual(classify_skill(self.config, "ABC123", self.job), manual)
        model.assert_not_called()
        self.assertEqual(manual["source"], "manual")

    def test_set_category_rejects_unknown(self):
        with self.assertRaises(WorkflowError):
            set_category(self.config, "ABC123", "inventada")

    def test_cli_set_category_rejects_unknown(self):
        with patch.object(cli, "_load", return_value=self.config), patch.object(cli, "worker_lock"), \
             patch("sys.argv", ["engine", "set-category", "ABC123", "inventada"]), \
             self.assertRaises(WorkflowError):
            cli.main()

    def test_save_draft_preserves_current_and_manual_but_invalidates_stale_model(self):
        result = {"slug": "sample", "title": "Sample", "description": "Useful", "analysis": "Analysis",
                  "instructions_md": "Use hierarchy.", "evidence": [], "technical_sources": []}
        path = save_draft(self.config, "ABC123", "source", result, update=True)
        revision = hashlib.sha256(path.read_bytes()).hexdigest()
        self.meta.write_text(json.dumps({**self.metadata(), "classification": {
            **self.answer, "revision_sha256": revision, "source": "model"}}), encoding="utf-8")
        save_draft(self.config, "ABC123", "source", result, update=True)
        self.assertEqual(self.metadata()["classification"]["category"], "crececonia-diseno")
        result["instructions_md"] = "Different instructions."
        save_draft(self.config, "ABC123", "source", result, update=True)
        self.assertNotIn("classification", self.metadata())
        set_category(self.config, "ABC123", "bandeja")
        result["instructions_md"] = "Another revision."
        save_draft(self.config, "ABC123", "source", result, update=True)
        self.assertEqual(self.metadata()["classification"]["source"], "manual")

    def test_cli_all_dry_run_does_not_write(self):
        state = {"ABC123": {"status": "draft", "draft_path": str(self.skill)}}
        with patch.object(cli, "_load", return_value=self.config), patch.object(cli, "read_catalog_state", return_value=state), \
             patch.object(cli, "worker_lock"), patch.object(core, "_model_json", return_value=self.answer), \
             patch("sys.argv", ["engine", "classify", "--all"]), redirect_stdout(io.StringIO()) as output:
            before = self.meta.read_bytes()
            self.assertEqual(cli.main(), 0)
        self.assertEqual(self.meta.read_bytes(), before)
        self.assertEqual(json.loads(output.getvalue())[0]["classification"]["category"], "crececonia-diseno")

    def test_cli_all_prefers_draft_and_classifies_once(self):
        approved = self.config.library_dir / "approved" / "sample"
        approved.mkdir(parents=True)
        (approved / "SKILL.md").write_text("Approved copy", encoding="utf-8")
        (approved / "metadata.json").write_text('{"item_id":"ABC123","slug":"sample"}', encoding="utf-8")
        state = {"ABC123": {"status": "draft", "draft_path": str(self.skill)}}
        with patch.object(cli, "_load", return_value=self.config), patch.object(cli, "read_catalog_state", return_value=state), \
             patch.object(cli, "worker_lock"), patch.object(core, "_model_json", return_value=self.answer) as model, \
             patch("sys.argv", ["engine", "classify", "--all", "--apply"]), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(), 0)
        approved_meta = json.loads((approved / "metadata.json").read_text(encoding="utf-8"))
        self.assertNotIn("classification", approved_meta)
        model.assert_called_once()
        self.assertEqual(model.call_args.args[4]["skill_md"], self.skill.read_text(encoding="utf-8"))
        self.assertEqual(len(json.loads(output.getvalue())), 1)
        self.assertEqual(self.metadata()["classification"]["category"], "crececonia-diseno")

    def test_worker_classification_error_keeps_draft(self):
        from reel_skill_factory.inputs import InboxItem
        item = InboxItem("ABC123", "source", "input.txt", None, "url", None)
        state = {}
        result = {"status": "skillable", "review_reason": "none", "analysis": "ok", "title": "Sample"}
        with patch.object(worker, "inspect_video", return_value={"has_audio": False, "duration_seconds": 1,
                        "captions": None, "media_path": None}), \
             patch.object(worker, "_analyze", return_value=({"transcripcion": "", "duracion_seg": 1,
                          "n_segmentos": 0, "fuente": "test"}, result)), \
             patch.object(worker, "save_draft", return_value=self.skill), \
             patch.object(worker, "classify_skill", side_effect=RuntimeError("backend failed")), \
             patch.object(worker, "create_demo"), patch.object(worker, "read_inbox_item", return_value=None), \
             patch.object(worker, "JOBS_DIR", self.root / "jobs"), \
             patch.object(worker, "STATE_PATH", self.root / "state.sqlite3"):
            worker._process_item(item, self.config, state, worker.ProcessOptions())
        self.assertEqual(state["ABC123"]["status"], "draft")
        self.assertEqual(self.metadata()["classification"]["status"], "error")

    def test_vault_card_shows_category_and_confidence(self):
        from reel_skill_factory.vault import render_vault
        set_category(self.config, "ABC123", "crececonia-web")
        html = render_vault({"ABC123": {"status": "draft", "draft_path": str(self.skill)}},
                            self.root / "jobs", self.root)
        self.assertIn("crececonia-web", html)
        self.assertIn("confianza 100%", html)

    def test_cli_all_context_contains_each_item_once(self):
        approved = self.config.library_dir / "approved" / "sample"
        approved.mkdir(parents=True)
        (approved / "SKILL.md").write_text("Approved copy", encoding="utf-8")
        (approved / "metadata.json").write_text('{"item_id":"ABC123","slug":"sample"}', encoding="utf-8")
        other = self.config.library_dir / "drafts" / "ZZZ"
        other.mkdir(parents=True)
        (other / "SKILL.md").write_text("Other skill", encoding="utf-8")
        contexts = []

        def model(*args, **kwargs):
            contexts.append(json.loads(json.dumps(args[4]["classified_skills"])))
            return self.answer

        for apply in (False, True):
            contexts.clear()
            with self.subTest(apply=apply), patch.object(cli, "_load", return_value=self.config), \
                 patch.object(cli, "read_catalog_state", return_value={}), patch.object(cli, "worker_lock"), \
                 patch.object(core, "_model_json", side_effect=model) as mocked, \
                 patch("sys.argv", ["engine", "classify", "--all"] + (["--apply"] if apply else [])), \
                 redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(), 0)
            self.assertEqual(mocked.call_count, 2)
            entries = [item for members in contexts[-1].values() for item in members]
            self.assertEqual([item["item_id"] for item in entries], ["ABC123"])
