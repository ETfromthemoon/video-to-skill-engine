"""Shared fixture for lifecycle tests: a private library, job folder and isolated state."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reel_skill_factory import lifecycle, worker
from reel_skill_factory.core import Config

ITEM = "ABC123"


def skill_text(body: str, name: str = "example") -> str:
    return f"---\nname: {name}\ndescription: A useful sample skill\n---\n\n{body}\n"


class LifecycleCase(unittest.TestCase):
    """Temp library + state; ``write_draft`` and ``approve`` drive the real lifecycle code."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = Config(self.root, "base", 60, library_dir=self.root / "private")
        self.jobs = self.root / ".local-state" / "jobs"
        self.job = self.jobs / ITEM
        self.job.mkdir(parents=True)
        self.draft = self.config.library_dir / "drafts" / ITEM
        self.targets = [self.root / "agent"]
        state_dir = self.root / ".local-state"
        for name, value in (("STATE_DIR", state_dir), ("STATE_PATH", state_dir / "results.sqlite3"),
                            ("LEGACY_STATE_PATH", state_dir / "results.json"), ("JOBS_DIR", self.jobs)):
            patcher = patch.object(worker, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(lifecycle, "JOBS_DIR", self.jobs)
        patcher.start()
        self.addCleanup(patcher.stop)
        worker.save_state({ITEM: {"status": "draft", "draft_path": str(self.draft / "SKILL.md")}})

    def write_draft(self, body: str, *, verdict: str = "pass") -> str:
        """Write a draft revision plus a passing automatic demo bound to its hash."""
        skill = skill_text(body)
        self.draft.mkdir(parents=True, exist_ok=True)
        (self.draft / "SKILL.md").write_text(skill, encoding="utf-8")
        (self.draft / "source.md").write_text(f"Fuente: {body}", encoding="utf-8")
        (self.draft / "metadata.json").write_text('{"slug":"example"}', encoding="utf-8")
        (self.job / "auto-demo.json").write_text(json.dumps({
            "status": "ready", "revision": hashlib.sha256(skill.encode()).hexdigest(),
            "judgment": {"verdict": verdict, "gaps": []}}), encoding="utf-8")
        return skill

    def approve(self, **kwargs) -> list[Path]:
        return lifecycle.activate(self.config, ITEM, targets=self.targets, **kwargs)

    def installed(self, name: str = "example") -> Path:
        return self.targets[0] / name / "SKILL.md"

    def activation(self) -> dict:
        return json.loads((self.job / "activation.json").read_text(encoding="utf-8"))

    def record(self) -> dict:
        return worker.load_state()[ITEM]
