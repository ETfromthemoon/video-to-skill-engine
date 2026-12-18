import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reel_skill_factory import lifecycle, plugins, worker
from reel_skill_factory.core import Config, WorkflowError
from reel_skill_factory.library import save_draft


class PrivateLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = Config(self.root, "base", 60, library_dir=self.root / "private")
        self.job = self.root / "jobs" / "ABC123"
        self.draft = self.config.library_dir / "drafts" / "ABC123"
        self.draft.mkdir(parents=True)
        self.skill = "---\nname: example\ndescription: A useful sample skill\n---\n\nDo the task.\n"
        (self.draft / "SKILL.md").write_text(self.skill, encoding="utf-8")
        (self.draft / "source.md").write_text("Source summary", encoding="utf-8")
        (self.draft / "metadata.json").write_text('{"slug":"example"}', encoding="utf-8")
        # Activation records lifecycle/version in the job state: keep it inside the temp folder.
        state_dir = self.root / ".local-state"
        for name, value in (("STATE_DIR", state_dir), ("STATE_PATH", state_dir / "results.sqlite3"),
                            ("LEGACY_STATE_PATH", state_dir / "results.json"), ("JOBS_DIR", self.root / "jobs")):
            patcher = patch.object(worker, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_evaluation_is_bound_to_local_skill_hash(self):
        def fake_run(command, **kwargs):
            if command[:2] == ["codex", "exec"]:
                workdir = Path(command[command.index("--cd") + 1])
                (workdir / "index.html").write_text("<h1>Done</h1>", encoding="utf-8")
                Path(command[command.index("--output-last-message") + 1]).write_text("Done", encoding="utf-8")
            return ""

        with patch.object(lifecycle, "_job", return_value=(self.job, self.draft)), \
             patch.object(lifecycle, "_judge", return_value={"verdict": "pass", "gaps": []}), \
             patch.object(lifecycle, "run", side_effect=fake_run):
            report_path = lifecycle.evaluate(self.config, "ABC123", "A" * 30, "B" * 30)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["revision"], hashlib.sha256(self.skill.encode()).hexdigest())
        self.assertEqual(report["files"], {"index.html": "<h1>Done</h1>"})

    def test_activation_requires_review_of_current_hash(self):
        with patch.object(lifecycle, "_job", return_value=(self.job, self.draft)):
            with self.assertRaisesRegex(WorkflowError, "demostración o prueba terminada"):
                lifecycle.activate(self.config, "ABC123", targets=[self.root / "agent"])
        self.assertFalse((self.config.library_dir / "approved").exists())

    def test_activation_approves_locally_and_installs_without_github(self):
        report = self.job / "evaluations" / "trial" / "report.json"
        lifecycle._write_json(report, {"status": "review", "revision": hashlib.sha256(self.skill.encode()).hexdigest(),
                                       "judgment": {"verdict": "pass"}})
        target_root = self.root / "agent"
        with patch.object(lifecycle, "_job", return_value=(self.job, self.draft)), \
             patch.object(lifecycle, "run") as command:
            installed = lifecycle.activate(self.config, "ABC123", targets=[target_root])
        command.assert_not_called()
        self.assertEqual(installed[0].read_text(encoding="utf-8"), self.skill)
        self.assertEqual((self.config.library_dir / "approved" / "example" / "SKILL.md").read_text(encoding="utf-8"), self.skill)
        self.assertNotIn("pr", json.loads((self.job / "activation.json").read_text(encoding="utf-8")))

    def test_automatic_demo_is_enough_for_one_click_human_approval(self):
        self.job.mkdir(parents=True)
        (self.job / "auto-demo.json").write_text(json.dumps({
            "status": "ready", "mode": "generated_demo",
            "revision": hashlib.sha256(self.skill.encode()).hexdigest(),
            "judgment": {"verdict": "pass", "summary": "Caso cubierto", "gaps": []},
        }), encoding="utf-8")
        with patch.object(lifecycle, "_job", return_value=(self.job, self.draft)):
            installed = lifecycle.activate(self.config, "ABC123", targets=[self.root / "agent"])
        self.assertEqual(installed[0].read_text(encoding="utf-8"), self.skill)
        activation = json.loads((self.job / "activation.json").read_text(encoding="utf-8"))
        self.assertEqual(activation["review_mode"], "generated_demo")

    def test_activation_accepts_custom_name_without_invalidating_reviewed_draft(self):
        self.job.mkdir(parents=True)
        revision = hashlib.sha256(self.skill.encode()).hexdigest()
        (self.job / "auto-demo.json").write_text(json.dumps({
            "status": "ready", "revision": revision,
            "judgment": {"verdict": "pass", "gaps": []},
        }), encoding="utf-8")
        target_root = self.root / "agent"
        with patch.object(lifecycle, "_job", return_value=(self.job, self.draft)):
            installed = lifecycle.activate(self.config, "ABC123", targets=[target_root], name="better-name")
        self.assertEqual(installed[0].parent.name, "better-name")
        self.assertTrue(installed[0].read_text(encoding="utf-8").startswith("---\nname: better-name\n"))
        self.assertEqual((self.draft / "SKILL.md").read_text(encoding="utf-8"), self.skill)
        self.assertEqual(json.loads((self.job / "activation.json").read_text(encoding="utf-8"))["revision"], revision)

    def test_rename_installed_updates_catalog_targets_and_manifest(self):
        self.job.mkdir(parents=True)
        revision = hashlib.sha256(self.skill.encode()).hexdigest()
        (self.job / "auto-demo.json").write_text(json.dumps({
            "status": "ready", "revision": revision, "judgment": {"verdict": "pass", "gaps": []},
        }), encoding="utf-8")
        target_root = self.root / "agent"
        with patch.object(lifecycle, "_job", return_value=(self.job, self.draft)), \
             patch.object(lifecycle, "JOBS_DIR", self.root / "jobs"):
            old = lifecycle.activate(self.config, "ABC123", targets=[target_root])[0]
            new = lifecycle.rename_installed(self.config, "ABC123", "better-name")[0]
        self.assertFalse(old.exists())
        self.assertEqual(new.parent.name, "better-name")
        self.assertTrue(new.read_text(encoding="utf-8").startswith("---\nname: better-name\n"))
        self.assertFalse((self.config.library_dir / "approved" / "example").exists())
        self.assertTrue((self.config.library_dir / "approved" / "better-name" / "SKILL.md").is_file())
        manifest = json.loads((self.config.library_dir / "installed-skills.json").read_text(encoding="utf-8"))
        self.assertNotIn(str(old), manifest)
        self.assertIn(str(new), manifest)
        self.assertEqual(json.loads((self.job / "activation.json").read_text(encoding="utf-8"))["name"], "better-name")

    def test_rename_rejects_collisions_and_preserves_local_edits(self):
        self.job.mkdir(parents=True)
        revision = hashlib.sha256(self.skill.encode()).hexdigest()
        (self.job / "auto-demo.json").write_text(json.dumps({
            "status": "ready", "revision": revision, "judgment": {"verdict": "pass", "gaps": []},
        }), encoding="utf-8")
        target_root = self.root / "agent"
        with patch.object(lifecycle, "_job", return_value=(self.job, self.draft)), \
             patch.object(lifecycle, "JOBS_DIR", self.root / "jobs"):
            old = lifecycle.activate(self.config, "ABC123", targets=[target_root])[0]
            collision = target_root / "occupied" / "SKILL.md"
            collision.parent.mkdir()
            collision.write_text("Another skill", encoding="utf-8")
            with self.assertRaisesRegex(WorkflowError, "Ya existe"):
                lifecycle.rename_installed(self.config, "ABC123", "occupied")
            old.write_text("Personal edit", encoding="utf-8")
            with self.assertRaisesRegex(WorkflowError, "modificada"):
                lifecycle.rename_installed(self.config, "ABC123", "better-name")
        self.assertEqual(old.read_text(encoding="utf-8"), "Personal edit")

    def test_motion_skill_needs_motion_evidence_for_clean_approval(self):
        self.job.mkdir(parents=True)
        revision = hashlib.sha256(self.skill.encode()).hexdigest()
        (self.job / "result.json").write_text(json.dumps({
            "source_map": {"thesis": "Animación de interfaz", "lessons": []}
        }), encoding="utf-8")
        (self.job / "auto-demo.json").write_text(json.dumps({
            "status": "ready", "revision": revision, "proof_kind": "interface_static",
            "judgment": {"verdict": "pass", "gaps": []},
        }), encoding="utf-8")
        with patch.object(lifecycle, "_job", return_value=(self.job, self.draft)):
            with self.assertRaisesRegex(WorkflowError, "vacíos"):
                lifecycle.activate(self.config, "ABC123", targets=[self.root / "agent"])
            lifecycle.activate(self.config, "ABC123", targets=[self.root / "agent"], accept_gaps=True)
        activation = json.loads((self.job / "activation.json").read_text(encoding="utf-8"))
        self.assertFalse(activation["motion_evidence"])

    def test_sync_uses_private_catalog_and_preserves_local_edits(self):
        approved = self.config.library_dir / "approved" / "example"
        approved.mkdir(parents=True)
        source = approved / "SKILL.md"
        source.write_text(self.skill, encoding="utf-8")
        target_root = self.root / "agent"
        installed = lifecycle.sync_approved(library_dir=self.config.library_dir, targets=[target_root])
        self.assertEqual(installed[0].read_text(encoding="utf-8"), self.skill)
        source.write_text(self.skill + "More\n", encoding="utf-8")
        lifecycle.sync_approved(library_dir=self.config.library_dir, targets=[target_root])
        self.assertIn("More", installed[0].read_text(encoding="utf-8"))
        installed[0].write_text("My edits", encoding="utf-8")
        with self.assertRaisesRegex(WorkflowError, "modificada"):
            lifecycle.sync_approved(library_dir=self.config.library_dir, targets=[target_root])

    def test_update_without_plugins_skips_plugin_path_checks(self):
        result = {"slug": "changed", "title": "New", "description": "Useful sample skill",
                  "instructions_md": "New steps.", "analysis": "Analysis", "evidence": [], "technical_sources": []}
        with patch.object(plugins, "_safe", side_effect=WorkflowError("Ruta enlazada no admitida: /var")) as safe:
            self.assertIsNone(plugins.approved_member_slug(self.config, "ABC123"))
            path = save_draft(self.config, "ABC123", "source", result, update=True)
            safe.assert_not_called()
        self.assertIn("New steps.", path.read_text(encoding="utf-8"))

    def test_correction_prefers_activation_over_draft(self):
        self.job.mkdir(parents=True)
        activation = self.job / "activation.json"
        metadata = self.draft / "metadata.json"
        for expected in ("example", "installed", "installed"):
            if expected == "installed":
                activation.write_text('{"name":"installed"}', encoding="utf-8")
            result = {"slug": "changed", "title": "New", "description": "Useful sample skill",
                      "instructions_md": "New steps.", "analysis": "Analysis", "evidence": [], "technical_sources": []}
            path = save_draft(self.config, "ABC123", "source", result, update=True)
            self.assertEqual(json.loads(metadata.read_text(encoding="utf-8"))["slug"], expected)
            self.assertEqual(path.read_text(encoding="utf-8").splitlines()[1], f"name: {expected}")
            if activation.exists():
                metadata.unlink()

    def test_save_draft_never_writes_to_shared_checkout(self):
        result = {"slug": "example", "title": "Example", "description": "A useful sample skill",
                  "instructions_md": "Do the task.", "analysis": "A detailed analysis of the source.",
                  "evidence": [], "technical_sources": []}
        fresh = save_draft(self.config, "NEW123", "source", result)
        self.assertTrue(fresh.is_file())
        self.assertEqual(json.loads((fresh.parent / "metadata.json").read_text(encoding="utf-8"))["slug"], "example")
        self.assertTrue((fresh.parent / "source.md").is_file())
        self.assertTrue((fresh.parent / "metadata.json").is_file())
        with self.assertRaisesRegex(WorkflowError, "borrador distinto"):
            save_draft(self.config, "ABC123", "source", result)
        new_path = save_draft(self.config, "ABC123", "source", result, update=True)
        self.assertTrue(new_path.is_relative_to(self.config.library_dir))
        self.assertFalse(new_path.is_relative_to(Path(__file__).resolve().parent.parent))


if __name__ == "__main__":
    unittest.main()
