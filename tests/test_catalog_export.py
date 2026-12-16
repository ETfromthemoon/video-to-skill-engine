import contextlib
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reel_skill_factory.catalog_export import export_catalog
from reel_skill_factory.core import WorkflowError


class CatalogExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name).resolve()
        self.root = base / "engine"
        self.state = self.root / ".local-state"
        self.job = self.state / "jobs" / "video-example"
        self.job.mkdir(parents=True)
        self.library = base / "library"
        self.skill = self.library / "drafts" / "video-example" / "SKILL.md"
        self.skill.parent.mkdir(parents=True)
        self.skill.write_bytes(b"---\r\nname: example\r\n---\r\nApply the method.\r\n")
        (self.skill.parent / "source.md").write_text("Source evidence", encoding="utf-8")
        self.config = self.root / "config.local.json"
        self.config.write_text(json.dumps({"library_dir": str(self.library), "inbox_dir": "not-mounted"}))
        self.record = {"status": "draft", "draft_path": str(self.skill)}
        self.write(self.state / "results.json", {"video-example": self.record})
        self.normalized = hashlib.sha256(self.skill.read_text(encoding="utf-8").encode()).hexdigest()
        self.write(self.job / "result.json", {"title": "Una técnica", "fidelity_review": {"verdict": "pass"},
                                              "evidence": [{"modality": "visual"}]})
        self.write(self.job / "auto-demo.json", {"status": "ready", "revision": self.normalized,
                    "proof_kind": "interface_motion", "judgment": {"verdict": "review"}})

    def write(self, path, value):
        path.write_text(json.dumps(value), encoding="utf-8")

    def snapshot(self):
        return {str(p): (p.read_bytes(), p.stat().st_mtime_ns) for p in Path(self.temp.name).rglob("*") if p.is_file()}

    def export(self):
        return export_catalog(self.root, self.config)

    def test_legacy_export_does_not_mutate_or_migrate_and_hashes_exact_bytes(self):
        before = self.snapshot()
        result = self.export()
        self.assertEqual(result["schema_version"], 1)
        entry = result["entries"][0]
        self.assertEqual(entry["title"], "Una técnica")
        self.assertEqual(entry["revision_sha256"], hashlib.sha256(self.skill.read_bytes()).hexdigest())
        self.assertTrue(entry["evidence"]["demo_matches_revision"])
        self.assertEqual(entry["evidence"]["demo_verdict"], "review")
        self.assertEqual(entry["approval"]["status"], "not_approved")
        self.assertEqual(entry["paths"]["source"], str((self.skill.parent / "source.md").resolve()))
        self.assertEqual(self.snapshot(), before)

    def test_sqlite_is_read_only_and_takes_precedence(self):
        db = self.state / "results.sqlite3"
        with contextlib.closing(sqlite3.connect(db)) as connection:
            connection.execute("CREATE TABLE jobs (item_id TEXT PRIMARY KEY, record TEXT)")
            connection.execute("INSERT INTO jobs VALUES (?, ?)", ("video-example", json.dumps(self.record)))
            connection.execute("CREATE TABLE migrations (name TEXT PRIMARY KEY)")
            connection.execute("INSERT INTO migrations VALUES ('legacy-json-v1')")
            connection.commit()
        self.write(self.state / "results.json", {"obsolete": {"status": "failed"}})
        before = self.snapshot()
        self.assertEqual([e["source_id"] for e in self.export()["entries"]], ["video-example"])
        self.assertEqual(self.snapshot(), before)

    def test_pending_migration_merges_in_memory_preserving_newer_database_rows(self):
        (self.state / "results.json").rename(self.state / "results.json.migrating")
        db = self.state / "results.sqlite3"
        with contextlib.closing(sqlite3.connect(db)) as connection:
            connection.execute("CREATE TABLE jobs (item_id TEXT PRIMARY KEY, record TEXT)")
            connection.commit()
        before = self.snapshot()
        self.assertEqual(len(self.export()["entries"]), 1)
        self.assertEqual(self.snapshot(), before)
        with contextlib.closing(sqlite3.connect(db)) as connection:
            connection.execute("INSERT INTO jobs VALUES (?, ?)", ("video-example", json.dumps({"status": "processing"})))
            connection.commit()
        self.assertEqual(self.export()["entries"][0]["status"], "processing")

    def test_legacy_interrupted_migration_is_not_renamed(self):
        (self.state / "results.json").rename(self.state / "results.json.migrating")
        before = self.snapshot()
        self.assertEqual(len(self.export()["entries"]), 1)
        self.assertEqual(self.snapshot(), before)

    def test_absent_state_creates_no_files(self):
        with tempfile.TemporaryDirectory() as empty:
            root = Path(empty)
            self.assertEqual(export_catalog(root, root / "config.local.json"), {"schema_version": 1, "entries": []})
            self.assertEqual(list(root.iterdir()), [])

    def test_failed_input_and_traversal_ids_never_open_job_paths(self):
        self.write(self.state / "results.json", {"../escape": {"status": "failed"},
                                                "https   www.thr.txt": {"status": "failed"}})
        for entry in self.export()["entries"]:
            self.assertEqual(entry["status"], "failed")
            self.assertIsNone(entry["revision_sha256"])
            self.assertTrue(all(path is None for path in entry["paths"].values()))

    def test_outside_library_path_is_not_exported(self):
        self.record["draft_path"] = str(self.config)
        self.write(self.state / "results.json", {"video-example": self.record})
        entry = self.export()["entries"][0]
        self.assertIsNone(entry["paths"]["skill"])
        self.assertIn("draft_missing_or_outside_library", entry["warnings"])

    def test_corrupt_artifact_is_visible_and_stale_demo_not_current(self):
        (self.job / "result.json").write_text("broken")
        self.skill.write_text("Changed skill", encoding="utf-8")
        entry = self.export()["entries"][0]
        self.assertIn("unreadable:result.json", entry["warnings"])
        self.assertFalse(entry["evidence"]["demo_matches_revision"])

    def test_approval_does_not_replace_the_draft_or_imply_demo_pass(self):
        approved = self.library / "approved" / "renamed" / "SKILL.md"
        approved.parent.mkdir(parents=True)
        approved.write_text("Approved renamed skill", encoding="utf-8")
        self.write(self.job / "activation.json", {"approved": str(approved), "revision": self.normalized,
                   "sha256": hashlib.sha256(approved.read_bytes()).hexdigest(), "accepted_gaps": True})
        entry = self.export()["entries"][0]
        self.assertEqual(entry["status"], "draft")
        self.assertEqual(entry["paths"]["skill"], str(self.skill.resolve()))
        self.assertEqual(entry["approval"]["status"], "verified")
        self.assertTrue(entry["approval"]["matches_draft"])
        self.assertEqual(entry["evidence"]["demo_verdict"], "review")
        approved.write_text("Edited since approval", encoding="utf-8")
        self.assertEqual(self.export()["entries"][0]["approval"]["status"], "unverified")

    def test_corrupt_state_fails_instead_of_returning_empty_catalog(self):
        (self.state / "results.json").write_text("broken")
        with self.assertRaises(WorkflowError):
            self.export()

    def test_cli_emits_only_json_without_models_or_state_mutation(self):
        from reel_skill_factory import __main__ as cli
        output = io.StringIO()
        with patch.object(cli, "ROOT", self.root), patch.object(cli, "configure_models") as models, \
             patch("sys.argv", ["engine", "--config", str(self.config), "export-catalog", "--json"]), \
             contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(), 0)
        self.assertEqual(json.loads(output.getvalue())["schema_version"], 1)
        models.assert_not_called()

    def test_v1_bytes_unchanged_and_v2_adds_classification(self):
        from reel_skill_factory import __main__ as cli
        def run(*args):
            output = io.StringIO()
            with patch.object(cli, "ROOT", self.root), patch("sys.argv", ["engine", "--config", str(self.config),
                                                              "export-catalog", *args]), contextlib.redirect_stdout(output):
                self.assertEqual(cli.main(), 0)
            return output.getvalue().encode()
        baseline = run()
        self.write(self.skill.parent / "metadata.json", {"classification": {"category": "crececonia-web",
                   "confidence": .9, "revision_sha256": hashlib.sha256(self.skill.read_bytes()).hexdigest()}})
        self.assertEqual(run(), baseline)
        self.assertEqual(run("--schema-version", "1"), baseline)
        upgraded = json.loads(run("--schema-version", "2"))
        self.assertEqual(upgraded["schema_version"], 2)
        self.assertEqual(upgraded["entries"][0]["classification"]["category"], "crececonia-web")
        self.assertEqual({k: v for k, v in upgraded["entries"][0].items() if k != "classification"},
                         json.loads(baseline)["entries"][0])

    def test_v2_plugins_are_read_only_and_do_not_change_v1(self):
        before_v1 = self.export()
        plugin = self.library / "plugins" / "crececonia-web"
        (plugin / "proposal").mkdir(parents=True)
        self.write(plugin / "plugin.lock.json", {"plugin": "crececonia-web", "version": "1.0.0",
                   "members": [{"item_id": "video-example", "slug": "example", "sha256": "abc",
                                "source_videos": [{"item_id": "video-example", "source": "Local test video"}],
                                "contribution": "new"}], "index_sha256": "xyz"})
        self.write(plugin / "proposal" / "proposal.json", {"version": "1.1.0"})
        before = self.snapshot()
        plugins = export_catalog(self.root, self.config, schema_version=2)["plugins"]
        self.assertIn({"id": "crececonia-web", "version": "1.0.0", "members": ["video-example"],
                       "pending_proposal": True}, plugins)
        self.assertNotIn("bandeja", [plugin["id"] for plugin in plugins])
        self.assertEqual(self.export(), before_v1)
        self.assertEqual(self.snapshot(), before)
