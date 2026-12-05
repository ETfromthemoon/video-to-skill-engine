import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from reel_skill_factory import worker
from reel_skill_factory.core import WorkflowError
from reel_skill_factory.inputs import clean_task_intent, read_inbox_item, task_intent_from_text
from reel_skill_factory.worker import ProcessOptions

URL = "https://www.instagram.com/reel/ABC123/"


class IntentParsingTests(unittest.TestCase):
    def test_second_line_of_the_link_file_is_the_intent(self):
        self.assertEqual(task_intent_from_text(f"{URL}\n  Rediseñar paneles\nde administración \n", URL),
                         "Rediseñar paneles de administración")

    def test_files_with_only_a_link_or_text_before_it_have_no_intent(self):
        self.assertIsNone(task_intent_from_text(URL, URL))
        self.assertIsNone(task_intent_from_text(f"Mira este reel\n{URL}\n", URL))
        self.assertIsNone(task_intent_from_text(f"{URL}\nhttps://example.com/otro\n", URL))

    def test_intent_is_normalized_and_bounded(self):
        self.assertEqual(clean_task_intent("  hola\tmundo\x07 "), "hola mundo")
        self.assertIsNone(clean_task_intent("ok"))
        with self.assertRaisesRegex(WorkflowError, "500"):
            clean_task_intent("x" * 501)

    def test_inbox_item_carries_the_intent(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "reel.txt"
            path.write_text(f"{URL}\nQuiero transformar formularios largos\n", encoding="utf-8")
            os.utime(path, (time.time() - 60, time.time() - 60))
            item = read_inbox_item(path)
        self.assertEqual(item.task_intent, "Quiero transformar formularios largos")
        self.assertEqual(item.source, URL)


class IntentReachesGenerationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.inbox = self.root / "inbox"
        self.inbox.mkdir()
        state_dir = self.root / ".local-state"
        self.jobs = state_dir / "jobs"
        self.config = SimpleNamespace(inbox_dir=self.inbox, whisper_model="base",
                                      review_whisper_model=None, library_dir=self.root / "library")
        for name, value in (("STATE_DIR", state_dir), ("STATE_PATH", state_dir / "results.sqlite3"),
                            ("JOBS_DIR", self.jobs), ("LEGACY_STATE_PATH", state_dir / "results.json")):
            patcher = patch.object(worker, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        frame = self.root / "frame.jpg"
        frame.write_bytes(b"frame")
        visual = {"frames": [{"timestamp": "[00:00]", "seconds": 0, "image": str(frame), "ocr_text": ""}],
                  "has_audio": True, "duration_seconds": 15, "media_path": None, "captions": None}
        for target, value in (("load_config", self.config), ("inspect_video", visual)):
            patcher = patch.object(worker, target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def link(self, text: str) -> None:
        path = self.inbox / "reel.txt"
        path.write_text(text, encoding="utf-8")
        os.utime(path, (time.time() - 60, time.time() - 60))

    @staticmethod
    def transcript() -> dict:
        return {"transcripcion": "[00:00] Explica el método", "duracion_seg": 15, "n_segmentos": 1,
                "fuente": "whisper"}

    @staticmethod
    def result() -> dict:
        return {"status": "not_skillable", "review_reason": "none", "analysis": "Sin método reutilizable.",
                "title": "", "slug": "", "description": "", "instructions_md": "", "evidence": [],
                "technical_sources": []}

    def test_txt_intent_is_sent_to_the_prompt_and_persisted(self):
        self.link(f"{URL}\nRediseñar paneles existentes\n")
        with patch.object(worker, "transcribe", return_value=self.transcript()), \
             patch.object(worker, "generate", return_value=self.result()) as generate:
            self.assertEqual(worker.process_inbox(self.root / "c.json"), (1, 0))
        self.assertEqual(generate.call_args.kwargs["task_intent"], "Rediseñar paneles existentes")
        record = worker.load_state()["ABC123"]
        self.assertEqual(record["task_intent"], "Rediseñar paneles existentes")
        self.assertIsInstance(record["created_at"], float)

    def test_vault_correction_intent_overrides_and_lifecycle_keys_survive_refresh(self):
        self.link(f"{URL}\nIntención original\n")
        job = self.jobs / "ABC123"
        job.mkdir(parents=True)
        (job / "result.json").write_text(json.dumps(self.result()), encoding="utf-8")
        (job / "analysis.md").write_text("Previo", encoding="utf-8")
        worker._save_transcript(job, self.transcript(), "base")
        worker.save_state({"ABC123": {"status": "needs_review", "task_intent": "Intención original",
                                      "lifecycle": "active", "active": True, "version": 3,
                                      "created_at": 123.0}})
        with patch.object(worker, "generate", return_value=self.result()) as generate:
            worker.process_inbox(self.root / "c.json", ProcessOptions(
                target_id="ABC123", refresh_draft=True, feedback="Enfócate en tablas densas",
                task_intent="  Mejorar tablas de datos  "))
        self.assertEqual(generate.call_args.kwargs["task_intent"], "Mejorar tablas de datos")
        record = worker.load_state()["ABC123"]
        self.assertEqual((record["task_intent"], record["lifecycle"], record["active"], record["version"],
                          record["created_at"]), ("Mejorar tablas de datos", "active", True, 3, 123.0))

    def test_saved_intent_is_reused_when_no_new_one_arrives(self):
        self.link(URL)
        worker.save_state({"ABC123": {"status": "failed", "task_intent": "Intención guardada"}})
        with patch.object(worker, "transcribe", return_value=self.transcript()), \
             patch.object(worker, "generate", return_value=self.result()) as generate:
            worker.process_inbox(self.root / "c.json", ProcessOptions(target_id="ABC123"))
        self.assertEqual(generate.call_args.kwargs["task_intent"], "Intención guardada")

    def test_intent_requires_a_target(self):
        with self.assertRaisesRegex(WorkflowError, "ID de video"):
            worker.process_inbox(self.root / "c.json", ProcessOptions(task_intent="Rediseñar paneles"))


if __name__ == "__main__":
    unittest.main()
