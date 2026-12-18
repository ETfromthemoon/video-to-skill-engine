import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reel_skill_factory import core, library


class BrandTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "brand.json"
        self.data = dict(schema_version=1, name="Editorial", prompt="Usa tú", cleanup=dict(
            remove_lines_starting_with=["Bio:"], replacements={"voz": "tono"},
            keep_phrases=[], strip_hashes=True, strip_source_ids=True))
        self.path.write_text(json.dumps(self.data), encoding="utf8")
        self.enterContext(patch.dict(core._ACTIVE))

    def test_generation_and_draft(self):
        for enabled in (False, True):
            path = self.root / "config.json"
            fields = {"brand_profile": str(self.path)} if enabled else {}
            path.write_text(json.dumps(dict(inbox_dir=str(self.root), library_dir=str(self.root.parent / "lib"),
                                            **fields)), encoding="utf8")
            cfg = core.load_config(path)
            self.assertEqual(cfg.brand_profile, self.path if enabled else None)
            core.configure_models(cfg)
            mapping = {"lessons": [1], "promised_count": None}
            skill = {"status": "skillable"}
            with (patch.object(core, "_model_json", side_effect=[mapping, skill, {"verdict": "review"},
                                                                  skill.copy(), {"verdict": "pass"}]) as model,
                  patch.object(core, "validate_source_map"), patch.object(core, "validate_generation"),
                  patch.object(core, "validate_fidelity")):
                core._generate("url", {"transcripcion": "texto"}, self.root, source_type="video",
                               visual=None, task_intent=None, revision_feedback="corrige")
            for i, call in enumerate(model.call_args_list):
                payload = call.args[4]
                if enabled and i in (1, 3):
                    self.assertEqual(payload["brand_profile"], "Usa tú")
                else:
                    self.assertNotIn("brand_profile", payload)
            result = dict(slug="voz", title="X", description="X", instructions_md="voz", analysis="", evidence=[], technical_sources=[])
            cfg = core.Config(self.root, "base", 60, library_dir=self.root, brand_profile=cfg.brand_profile)
            saved = library.save_draft(cfg, str(enabled), "url", result)
            expected = core.skill_markdown("voz", result)
            self.assertEqual(saved.read_bytes(), (expected.replace("\nvoz\n", "\ntono\n") if enabled else expected).encode())

    def test_invalid(self):
        for raw in (None, b"{", b"\xff", b" " * 65537, b"{}", json.dumps(dict(self.data, schema_version=True)).encode(),
                    json.dumps(dict(self.data, prompt="a"*8001)).encode()):
            self.path.unlink(missing_ok=True)
            if raw is not None:
                self.path.write_bytes(raw)
            with self.assertLogs(level="WARNING"):
                core.configure_models(core.Config(self.root, "base", 60, brand_profile=self.path))
            self.assertIsNone(core._ACTIVE.get("brand_profile"))

    def test_keep_phrases(self):
        from reel_skill_factory import brand
        self.data["cleanup"].update(
            replacements={"pull": "enganche", "hook": "gancho"},
            keep_phrases=["pull request", "pull requests", "git pull", "git hook", "pre-commit hook"])
        self.path.write_text(json.dumps(self.data), encoding="utf8")
        profile = brand.load_profile(self.path)
        self.assertEqual(brand.clean("Abre un pull request y configura el git hook; el hook importa.\n", profile),
                         "Abre un pull request y configura el git hook; el gancho importa.\n")
        self.assertEqual(brand.clean("GIT pull requests, pre-commit hook, legit hook, pull requester", profile),
                         "GIT pull requests, pre-commit hook, legit gancho, enganche requester")

    def test_keep_phrases_required(self):
        from reel_skill_factory import brand
        rules = self.data["cleanup"]
        del rules["keep_phrases"]
        for extra in ({}, {"keep_phrases": "hook"}, {"keep_phrases": [1]}, {"keep_phrases": [" "]}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                brand._parse(json.dumps(dict(self.data, cleanup=rules | extra)).encode())

    def test_punctuation_after_removal(self):
        from reel_skill_factory import brand
        text = f"Provienen de la fuente `DfNJTUJIh_x`, revisión `{'a' * 64}`. Sigue.\nSin cambios ,."
        self.assertEqual(brand.clean(text, brand.load_profile(self.path)),
                         "Provienen del reel de origen. Sigue.\nSin cambios ,.")

    def test_clean(self):
        from reel_skill_factory import brand
        profile = brand.load_profile(self.path)
        self.assertIsNotNone(profile)
        code = "```py\r\nvoz\r\n```\r\n~~~\r\nBio: yo\r\n~~~\r\n    voz\r\n\tvoz\r\n"
        plain = "la fuente informativa del caso y el reel conversando."
        before = '  voz Voz voces `voz` «voz» "voz"\r\n\r\n> Bio: yo\r\n\r\n'
        ids = "reel `abcdefghijk`, fuente Abcdefghij1 y de la fuente abcDefghijk."
        self.assertEqual(brand.clean(code + before + ids + " revisión: " + "a"*40 + "\r\n" + plain, profile),
                         code + '  tono Voz voces `voz` «voz» "voz"\r\n\r\n'
                         "reel de origen, el reel de origen y del reel de origen.\r\n" + plain)
