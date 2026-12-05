import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

from lifecycle_support import ITEM, LifecycleCase

from reel_skill_factory import __main__ as cli
from reel_skill_factory import lifecycle, state_store, transitions, worker
from reel_skill_factory.core import WorkflowError


class TransitionTests(LifecycleCase):
    def approved_folder(self) -> Path:
        return self.config.library_dir / "approved" / "example"

    def test_discard_archive_and_restore_a_draft(self):
        self.assertEqual(transitions.discard(ITEM), "discarded")
        self.assertEqual((self.record()["lifecycle"], self.record()["active"]), ("discarded", False))
        self.assertEqual(transitions.archive(ITEM), "archived")
        with self.assertRaisesRegex(WorkflowError, "No se puede descartar"):
            transitions.discard(ITEM)
        self.assertEqual(transitions.restore(ITEM), "review")
        self.assertEqual(self.record()["status"], "draft")

    def test_discarded_draft_cannot_be_approved(self):
        self.write_draft("Paso uno.")
        transitions.discard(ITEM)
        with self.assertRaisesRegex(WorkflowError, "descartada"):
            lifecycle.activate(self.config, ITEM, targets=self.targets)

    def test_busy_items_and_active_skills_cannot_be_discarded(self):
        worker.update_record(ITEM, {"status": "processing"})
        with self.assertRaisesRegex(WorkflowError, "procesando"):
            transitions.discard(ITEM)
        worker.update_record(ITEM, {"status": "draft"})
        self.write_draft("Paso uno.")
        self.approve()
        with self.assertRaisesRegex(WorkflowError, "activa"):
            transitions.discard(ITEM)
        with self.assertRaisesRegex(WorkflowError, "activa"):
            transitions.archive(ITEM)

    def test_uninstall_removes_harness_copy_and_keeps_a_private_copy(self):
        self.write_draft("Paso uno.")
        self.approve()
        removed = transitions.uninstall(self.config, ITEM)
        self.assertEqual(removed, [self.installed()])
        self.assertFalse(self.installed().parent.exists())
        self.assertFalse(self.approved_folder().exists())
        parked = transitions.uninstalled_dir(self.config) / "example" / "SKILL.md"
        self.assertTrue(parked.is_file())
        manifest = json.loads((self.config.library_dir / "installed-skills.json").read_text(encoding="utf-8"))
        self.assertNotIn(str(self.installed()), manifest)
        self.assertEqual((self.record()["lifecycle"], self.record()["active"]), ("uninstalled", False))
        # sync-skills only reads library/approved, so it must not bring it back.
        self.assertEqual(lifecycle.sync_approved(library_dir=self.config.library_dir, targets=self.targets), [])

        self.assertEqual(transitions.reinstall(self.config, ITEM), [self.installed()])
        self.assertTrue(self.installed().is_file())
        self.assertTrue((self.approved_folder() / "SKILL.md").is_file())
        self.assertEqual((self.record()["lifecycle"], self.record()["active"]), ("active", True))
        self.assertNotIn("uninstalled_at", self.activation())

    def test_uninstall_refuses_hand_edits_unless_forced_and_saves_them(self):
        self.write_draft("Paso uno.")
        self.approve()
        self.installed().write_text("Edición personal", encoding="utf-8")
        with self.assertRaisesRegex(WorkflowError, "Editaste a mano"):
            transitions.uninstall(self.config, ITEM)
        self.assertEqual(self.installed().read_text(encoding="utf-8"), "Edición personal")
        transitions.uninstall(self.config, ITEM, force=True)
        saved = list((self.config.library_dir / "history" / ITEM).glob("v1-desinstalada-*/local-edits/0-SKILL.md"))
        self.assertEqual([path.read_text(encoding="utf-8") for path in saved], ["Edición personal"])
        self.assertFalse(self.installed().exists())

    def test_interrupted_uninstall_and_reinstall_can_be_retried(self):
        self.write_draft("Paso uno.")
        self.approve()
        with patch.object(transitions, "_move_folder", side_effect=OSError("bloqueado")):
            with self.assertRaises(OSError):
                transitions.uninstall(self.config, ITEM)
        self.assertFalse(self.installed().exists())
        self.assertEqual(self.record()["lifecycle"], "active")
        transitions.uninstall(self.config, ITEM)
        self.assertEqual(self.record()["lifecycle"], "uninstalled")

        with patch.object(transitions, "_move_folder", side_effect=OSError("bloqueado")):
            with self.assertRaises(OSError):
                transitions.reinstall(self.config, ITEM)
        self.assertTrue(self.installed().is_file())  # our own copy, written before the move
        transitions.reinstall(self.config, ITEM)
        self.assertEqual(self.record()["lifecycle"], "active")
        self.assertTrue((self.approved_folder() / "SKILL.md").is_file())

    def test_non_utf8_hand_edit_counts_as_edited_and_is_kept_byte_for_byte(self):
        self.write_draft("Paso uno.")
        self.approve()
        self.installed().write_bytes(b"\xff\xfe edici\xf3n latin-1")
        with self.assertRaisesRegex(WorkflowError, "Editaste a mano"):
            transitions.uninstall(self.config, ITEM)
        transitions.uninstall(self.config, ITEM, force=True)
        saved = next((self.config.library_dir / "history" / ITEM).glob("*/local-edits/0-SKILL.md"))
        self.assertEqual(saved.read_bytes(), b"\xff\xfe edici\xf3n latin-1")

    def test_reinstall_refuses_to_overwrite_a_foreign_skill(self):
        self.write_draft("Paso uno.")
        self.approve()
        transitions.uninstall(self.config, ITEM)
        self.installed().parent.mkdir(parents=True)
        self.installed().write_text("Otra skill", encoding="utf-8")
        with self.assertRaisesRegex(WorkflowError, "Ya existe"):
            transitions.reinstall(self.config, ITEM)
        self.assertEqual(self.installed().read_text(encoding="utf-8"), "Otra skill")

    def test_restore_of_an_archived_uninstalled_skill_returns_to_uninstalled(self):
        self.write_draft("Paso uno.")
        self.approve()
        transitions.uninstall(self.config, ITEM)
        transitions.archive(ITEM)
        self.assertEqual(transitions.restore(ITEM), "uninstalled")

    def test_worker_never_reprocesses_parked_items(self):
        transitions.discard(ITEM)
        inbox = self.root / "inbox"
        inbox.mkdir()
        link = inbox / "reel.txt"
        link.write_text("https://www.instagram.com/reel/ABC123/", encoding="utf-8")
        import os
        os.utime(link, (0, 0))
        config = type("Cfg", (), {"inbox_dir": inbox, "whisper_model": "base", "review_whisper_model": None,
                                  "library_dir": self.config.library_dir})()
        with patch.object(worker, "load_config", return_value=config), \
             patch.object(worker, "_process_item") as process:
            self.assertEqual(worker.process_inbox(self.root / "c.json"), (0, 0))
            process.assert_not_called()
            with patch("sys.stderr"):
                result = worker.process_inbox(self.root / "c.json", worker.ProcessOptions(target_id=ITEM))
            self.assertEqual(result, (0, 1))
            process.assert_not_called()
        self.assertIn("restáuralo", self.record()["retry_error"])
        self.assertEqual(self.record()["lifecycle"], "discarded")

    def test_legacy_activated_items_are_reconciled_as_active(self):
        self.write_draft("Paso uno.")
        self.approve()
        state = {ITEM: {"status": "draft"}, "OTHER": {"status": "draft"}}
        self.assertTrue(worker.reconcile_lifecycles(state))
        self.assertEqual(state[ITEM], {"status": "draft", "lifecycle": "active", "active": True, "version": 1})
        self.assertNotIn("lifecycle", state["OTHER"])
        self.assertFalse(worker.reconcile_lifecycles(state))


class StateColumnsTests(unittest.TestCase):
    def test_old_database_gains_lifecycle_columns_without_losing_rows(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "results.sqlite3"
            with closing(sqlite3.connect(db)) as connection:
                connection.execute("CREATE TABLE jobs (item_id TEXT PRIMARY KEY, record TEXT NOT NULL, "
                                   "updated REAL NOT NULL DEFAULT (julianday('now')))")
                connection.execute("INSERT INTO jobs(item_id, record) VALUES (?, ?)",
                                   ("A", json.dumps({"status": "draft", "lifecycle": "active", "active": True})))
                connection.execute("INSERT INTO jobs(item_id, record) VALUES (?, ?)",
                                   ("B", json.dumps({"status": "failed"})))
                connection.commit()
            self.assertEqual(state_store.load_state(db)["B"], {"status": "failed"})
            self.assertEqual(state_store.active_items(db), ["A"])
            with closing(sqlite3.connect(db)) as connection:
                columns = {row[1] for row in connection.execute("PRAGMA table_info(jobs)")}
                rows = dict(connection.execute("SELECT item_id, lifecycle FROM jobs").fetchall())
            self.assertTrue({"lifecycle", "active"} <= columns)
            self.assertEqual(rows, {"A": "active", "B": None})
            # Opening again is a no-op, and writes keep the columns in sync with the record.
            state_store.update_record(db, "B", {"lifecycle": "discarded"})
            state_store.update_record(db, "A", {"lifecycle": "uninstalled", "active": False})
            self.assertEqual(state_store.active_items(db), [])
            with closing(sqlite3.connect(db)) as connection:
                rows = dict(connection.execute("SELECT item_id, lifecycle FROM jobs").fetchall())
            self.assertEqual(rows, {"A": "uninstalled", "B": "discarded"})

    def test_unknown_lifecycle_values_are_not_mirrored(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "results.sqlite3"
            state_store.save_state(db, {"A": {"lifecycle": "nonsense", "active": "yes"}})
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(connection.execute("SELECT lifecycle, active FROM jobs").fetchone(), (None, 0))


class CliTransitionTests(unittest.TestCase):
    @staticmethod
    @contextmanager
    def _lock(**_kwargs):
        yield True

    def run_cli(self, *argv: str) -> int:
        with patch.object(sys, "argv", ["reel-skill-factory", *argv]), patch.object(cli, "worker_lock", self._lock):
            return cli.main()

    def test_state_commands_call_transitions_under_the_worker_lock(self):
        for command in ("discard", "archive", "restore"):
            with self.subTest(command=command), \
                 patch.object(transitions, command, return_value="archived") as action, \
                 patch("builtins.print"):
                self.assertEqual(self.run_cli(command, ITEM), 0)
                action.assert_called_once_with(ITEM)

    def test_uninstall_force_and_activate_overwrite_flags_reach_the_lifecycle(self):
        with patch.object(cli, "_load", return_value="cfg"), \
             patch.object(transitions, "uninstall", return_value=[]) as uninstall, \
             patch.object(cli, "activate", return_value=[]) as activate:
            self.run_cli("uninstall", ITEM, "--force")
            self.run_cli("activate", ITEM, "--overwrite-local")
        uninstall.assert_called_once_with("cfg", ITEM, force=True)
        self.assertTrue(activate.call_args.kwargs["overwrite_local"])

    def test_retry_intent_reaches_the_worker(self):
        with patch.object(cli, "process_inbox", return_value=(1, 0)) as process:
            self.run_cli("retry", ITEM, "--refresh-draft", "--feedback", "Falta el paso visual",
                         "--intent", "Rediseñar paneles existentes")
        self.assertEqual(process.call_args.args[1].task_intent, "Rediseñar paneles existentes")


if __name__ == "__main__":
    unittest.main()
