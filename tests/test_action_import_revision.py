import hashlib
import io
import json
import tempfile
import unittest
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from reel_skill_factory import __main__ as cli, actions, brand, library, plugins, worker


class ImportRevisionTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = SimpleNamespace(library_dir=root, editorial=(None,))
        folder = library.draft_dir(self.config, "abc")
        folder.mkdir(parents=True)
        self.skill = folder / "SKILL.md"
        self.meta = folder / "metadata.json"
        self.old = b"---\nname: ejemplo\n---\nantes\n"
        self.sha = hashlib.sha256(self.old).hexdigest()
        self.skill.write_bytes(self.old)
        self.meta.write_text(json.dumps(dict(slug="ejemplo", title="Titulo", sha256=self.sha,
                                             classification={"source": "auto"})), encoding="utf8")
        self.file = root / "privado.md"
        self.new = self.old.replace(b"antes", b"despues")
        self.file.write_bytes(b"\xef\xbb\xbf" + self.new.replace(b"\n", b"\r\n"))
        self.record = dict(status="needs_review", draft_path=str(self.skill), task_intent="editar")
        self.jobs = root / "jobs"
        self.enterContext(patch.object(worker, "JOBS_DIR", self.jobs))
        self.enterContext(patch.object(worker, "_vault_config", {}))
        def mock(obj, key, value=None):
            return self.enterContext(patch.object(obj, key, return_value=value))
        mock(worker, "load_config", self.config)
        mock(worker, "configure_models")
        self.lock = mock(worker, "worker_lock", nullcontext(True))
        mock(worker, "load_state", {"abc": self.record})
        self.save = mock(worker, "save_state")
        mock(worker, "classified_index", {})
        self.classify = mock(worker, "classify_skill", {"category": "video"})
        self.propose = mock(plugins, "propose")

    def invoke(self, code=0, item="abc", sha=None):
        out = io.StringIO()
        args = ["vault", "action", "import-revision", item, "--skill-file", str(self.file),
                "--expected-revision", sha or self.sha, "--origin", "Recursos"]
        with patch("sys.argv", args), redirect_stdout(out):
            self.assertEqual(cli.main(), code)
        data = json.loads(out.getvalue())
        self.assertEqual(data["ok"], code == 0)
        self.assertEqual(data["action"], "import-revision")
        return data

    def test_name_quotes_and_spaces(self):
        for value in ("' ejemplo '", '"ejemplo"', "ejemplo"):
            with self.subTest(value=value):
                text = f"---\nname:  {value}  \n---\ntexto\n"
                self.file.write_text(text, encoding="utf8")
                self.assertEqual(actions._reviewed_text(self.file, "ejemplo", self.config), text)

    def test_invalid_frontmatter(self):
        for text, error in (
            ("---\nname: ejemplo\n--\n", "Falta el frontmatter"),
            ("--- \nname: ejemplo\n---\n", "Falta el frontmatter"),
            ("---\nname:\n---\nname: ejemplo", "Falta name"),
        ):
            self.file.write_text(text, encoding="utf8")
            with self.subTest(text=text), self.assertRaisesRegex(worker.WorkflowError, error):
                actions._reviewed_text(self.file, "ejemplo", self.config)

    def test_import(self):
        data = self.invoke()
        self.lock.assert_called_once_with(wait=True)
        self.assertEqual(self.skill.read_bytes(), self.new)
        archive, = self.jobs.glob("abc/history/*/SKILL.md")
        self.assertEqual(archive.read_bytes(), self.old)
        meta = json.loads(self.meta.read_bytes())
        self.assertEqual((meta["slug"], meta["title"]), ("ejemplo", "Titulo"))
        self.assertNotIn("classification", meta)
        self.assertEqual(meta["sha256"], hashlib.sha256(self.new).hexdigest())
        self.assertEqual(data["revision_sha256"], meta["sha256"])
        self.assertEqual(data["previous_revision_sha256"], self.sha)
        self.assertEqual(meta["imported"]["previous_sha256"], self.sha)
        self.assertEqual(meta["imported"]["origin"], "Recursos")
        self.assertTrue(meta["imported"]["at"])
        self.save.assert_called_once_with({"abc": dict(status="draft", draft_path=str(self.skill), task_intent="editar")})
        self.propose.assert_called_once_with(self.config, "video")
        self.assertEqual(data["plugin"], "video")

    def approved_member(self):
        lock = self.config.library_dir / "plugins" / "crececonia-diseno" / "plugin.lock.json"
        lock.parent.mkdir(parents=True)
        library.write_json(lock, {"members": [{"slug": "original", "source_videos": [{"item_id": "abc"}]}]})

    def test_approved_name_restores_slug(self):
        self.approved_member()
        reviewed = self.new.replace(b"ejemplo", b"original")
        self.file.write_bytes(reviewed)
        self.invoke()
        self.assertEqual(self.skill.read_bytes(), reviewed)
        self.assertEqual(json.loads(self.meta.read_bytes())["slug"], "original")

    def test_approved_member_rejects_draft_name(self):
        self.approved_member()
        before = self.meta.read_bytes()
        self.assertIn("name", self.invoke(1)["message"])
        self.assertEqual(self.skill.read_bytes(), self.old)
        self.assertEqual(self.meta.read_bytes(), before)
        self.save.assert_not_called()

    def test_rejections(self):
        before = self.meta.read_bytes()
        self.assertIn("cambió", self.invoke(1, sha="0"*64)["message"])
        self.assertIsNone(self.invoke(1, item="../privado")["item_id"])
        self.record["status"] = "approved"
        self.invoke(1)
        self.record["status"] = "draft"
        for content in (self.new.replace(b"ejemplo", b"otro"), b"name: ejemplo", self.new+b"x"*205000, b"\xff"):
            self.file.write_bytes(content)
            self.invoke(1)
        self.file.unlink()
        self.assertNotIn("privado", self.invoke(1)["message"])
        self.assertEqual(self.skill.read_bytes(), self.old)
        self.assertEqual(self.meta.read_bytes(), before)
        self.assertFalse(self.jobs.exists())
        self.save.assert_not_called()
        self.propose.assert_not_called()

    def test_clean_unchanged(self):
        with patch.object(brand, "clean", return_value=self.old.decode()):
            self.assertEqual(self.invoke()["message"], "Sin cambios")
        self.assertFalse(self.jobs.exists())
        self.save.assert_not_called()
        self.classify.assert_not_called()

    def test_manual_and_bandeja(self):
        meta = json.loads(self.meta.read_bytes())
        meta["classification"] = {"source": "manual", "category": "bandeja"}
        library.write_json(self.meta, meta)
        self.classify.return_value = meta["classification"]
        self.assertIsNone(self.invoke()["plugin"])
        self.assertEqual(json.loads(self.meta.read_bytes())["classification"], meta["classification"])
        self.propose.assert_not_called()

    def test_classification_error(self):
        self.classify.side_effect = ValueError("error /privado/path")
        self.assertIn("omitida", self.invoke()["plugin_error"])
        self.propose.assert_not_called()

    def test_proposal_error(self):
        self.propose.side_effect = ValueError("error /privado/path")
        self.assertIn("omitida", self.invoke()["plugin_error"])
        self.assertEqual(self.skill.read_bytes(), self.new)
