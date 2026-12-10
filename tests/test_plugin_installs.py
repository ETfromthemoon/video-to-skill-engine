import hashlib
import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from reel_skill_factory import plugin_installs
from reel_skill_factory.core import Config, WorkflowError
from reel_skill_factory.plugin_installs import install_plugin


PLUGIN = "crececonia-diseno"


class PluginInstallTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = Config(self.root / "inbox", "base", 60, library_dir=self.root / "library")
        self.source = self.config.library_dir / "plugins" / PLUGIN
        self.codex = self.root / "codex-marketplace"
        self.claude = self.root / "claude-marketplace"
        self.settings = self.root / "codex-config.toml"
        self.approved()

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

    def approved(self, version="1.0.0", body="Original instructions"):
        index = "---\nname: crececonia-diseno\ndescription: Design tools\n---\nUse example.\n"
        member = f"---\nname: example\ndescription: Example\n---\n{body}\n"
        self.write(self.source / "skills" / PLUGIN / "SKILL.md", index)
        self.write(self.source / "skills" / "example" / "SKILL.md", member)
        self.write(self.source / "CHANGELOG.md", f"# {version}\n")
        self.write(self.source / ".claude-plugin" / "plugin.json", json.dumps({
            "name": PLUGIN, "version": version, "description": "Design", "author": {"name": "CrececonIA"}}))
        self.write(self.source / ".codex-plugin" / "plugin.json", json.dumps({
            "name": PLUGIN, "version": version, "description": "Design", "skills": "./skills/"}))
        self.write(self.source / "plugin.lock.json", json.dumps({
            "plugin": PLUGIN, "version": version,
            "members": [{"item_id": "ABC", "slug": "example", "sha256": hashlib.sha256(member.encode()).hexdigest(),
                         "source_videos": ["https://example.test/video"], "contribution": "new"}],
            "index_sha256": hashlib.sha256(index.encode()).hexdigest()}))

    def install(self, **kwargs):
        return install_plugin(self.config, PLUGIN, codex_marketplace=self.codex, codex_config=self.settings,
                              claude_marketplace_root=self.claude, **kwargs)

    def member(self, root):
        return root / PLUGIN / "skills" / "example" / "SKILL.md"

    def test_explicit_destinations_required(self):
        with self.assertRaises(TypeError):
            install_plugin(self.config, PLUGIN)
        self.assertFalse(self.codex.exists())

    def test_copies_only_approved_tree_and_registers_local_manifests(self):
        self.write(self.source / "proposal" / "SKILL.md", "pending")
        self.write(self.source / "history" / "v0.1.0" / "SKILL.md", "old")
        self.install()
        for root in (self.codex, self.claude):
            self.assertEqual(self.member(root).read_bytes(), self.member(self.config.library_dir / "plugins").read_bytes())
            self.assertFalse((root / PLUGIN / "proposal").exists())
            self.assertFalse((root / PLUGIN / "history").exists())
            manifest = json.loads((root / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["name"], "crececonia")
            self.assertEqual(manifest["plugins"], [{"name": PLUGIN, "version": "1.0.0", "source": f"./{PLUGIN}"}])
            for agent in ("claude", "codex"):
                plugin = json.loads((root / PLUGIN / f".{agent}-plugin" / "plugin.json").read_text(encoding="utf-8"))
                self.assertEqual(plugin["version"], "1.0.0")
        settings = tomllib.loads(self.settings.read_text(encoding="utf-8"))
        self.assertTrue(settings["plugins"][f"{PLUGIN}@crececonia"]["enabled"])

    def test_bandeja_never_installed(self):
        with self.assertRaises(WorkflowError):
            install_plugin(self.config, "bandeja", codex_marketplace=self.codex, codex_config=self.settings,
                           claude_marketplace_root=self.claude)
        self.assertFalse(self.codex.exists())

    def test_edited_file_blocks_all_destinations_before_writing(self):
        self.install()
        before = self.member(self.codex).read_bytes()
        self.write(self.member(self.claude), "Manual change")
        self.approved("1.0.1", "Corrected")
        with self.assertRaisesRegex(WorkflowError, "overwrite-local"):
            self.install()
        self.assertEqual(self.member(self.codex).read_bytes(), before)
        self.assertEqual(self.member(self.claude).read_text(encoding="utf-8"), "Manual change")

    def test_explicit_overwrite_preserves_manual_bytes(self):
        self.install()
        self.member(self.claude).write_bytes(b"manual\x00\xff")
        self.approved("1.0.1", "Corrected")
        self.install(overwrite_local=True)
        self.assertIn("Corrected", self.member(self.claude).read_text(encoding="utf-8"))
        backups = list((self.source / "history" / "local-edits").rglob("*"))
        self.assertTrue(any(path.is_file() and path.read_bytes() == b"manual\x00\xff" for path in backups))

    def test_preserves_unrelated_settings_and_marketplace_entries(self):
        self.write(self.settings, '# keep my comment\nmodel = "custom"\n[features]\nexample = true\n')
        other = {"name": "other", "version": "9.1.0", "source": "./other"}
        self.write(self.claude / ".claude-plugin" / "marketplace.json", json.dumps({
            "name": "crececonia", "owner": {"name": "CrececonIA"}, "plugins": [other], "custom": "keep"}))
        self.install()
        self.assertTrue(self.settings.read_text(encoding="utf-8").startswith('# keep my comment\nmodel = "custom"'))
        manifest = json.loads((self.claude / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        self.assertIn(other, manifest["plugins"])
        self.assertEqual(manifest["custom"], "keep")

    def test_manual_config_and_manifest_changes_protected(self):
        for target in ("settings", "manifest"):
            with self.subTest(target=target):
                self.install(overwrite_local=True)
                if target == "settings":
                    self.write(self.settings, self.settings.read_text(encoding="utf-8").replace("enabled = true", "enabled = false"))
                else:
                    path = self.claude / ".claude-plugin" / "marketplace.json"
                    data = json.loads(path.read_text(encoding="utf-8"))
                    data["plugins"][0]["source"] = "./manual"
                    self.write(path, json.dumps(data))
                with self.assertRaisesRegex(WorkflowError, "overwrite-local"):
                    self.install()

    def test_unmanaged_collision_is_not_adopted(self):
        self.write(self.member(self.codex), "Somebody else's skill")
        with self.assertRaisesRegex(WorkflowError, "overwrite-local"):
            self.install()
        self.assertFalse(self.claude.exists())

    def test_invalid_source_hash_or_manifest_never_installs(self):
        self.write(self.source / "skills" / "example" / "SKILL.md", "Modified approved copy")
        with self.assertRaises(WorkflowError):
            self.install()
        self.assertFalse(self.codex.exists())
        self.approved()
        path = self.source / ".codex-plugin" / "plugin.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["version"] = "9.9.9"
        self.write(path, json.dumps(data))
        with self.assertRaises(WorkflowError):
            self.install()
        self.assertFalse(self.codex.exists())

    def test_malformed_config_rejected_before_any_copy(self):
        self.write(self.settings, "[unclosed")
        with self.assertRaises(WorkflowError):
            self.install()
        self.assertFalse(self.codex.exists())

    def test_unedited_reinstall_is_idempotent(self):
        self.install()
        before = self.settings.read_bytes()
        self.install()
        self.assertEqual(self.settings.read_bytes(), before)

    def test_retry_after_interrupted_copy_recognises_its_own_files(self):
        real_write = plugin_installs.atomic_write_bytes

        def fail_second_target(path, data):
            if path.is_relative_to(self.claude):
                raise OSError("Interrupted copy")
            real_write(path, data)

        with patch.object(plugin_installs, "atomic_write_bytes", side_effect=fail_second_target), self.assertRaises(OSError):
            self.install()
        self.assertTrue(self.member(self.codex).is_file())
        self.install()
        self.assertEqual(self.member(self.codex).read_bytes(), self.member(self.claude).read_bytes())

    def test_retired_member_removed_only_if_unmodified(self):
        self.install()
        lock_path = self.source / "plugin.lock.json"
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        lock["members"] = []
        self.write(lock_path, json.dumps(lock))
        self.write(self.member(self.claude), "Keep my edit")
        with self.assertRaises(WorkflowError):
            self.install()
        self.assertTrue(self.member(self.codex).is_file())
        self.install(overwrite_local=True)
        self.assertFalse(self.member(self.codex).exists())
        self.assertFalse(self.member(self.claude).exists())

    def test_config_cannot_be_a_marketplace_ancestor(self):
        self.settings = self.codex
        with self.assertRaises(WorkflowError):
            self.install()
        self.assertFalse(self.codex.exists())
        self.assertFalse(self.claude.exists())

    def test_config_cannot_overlap_either_marketplace_manifest_or_plugin_tree(self):
        relative_paths = (Path(".claude-plugin/marketplace.json"), Path(".claude-plugin"),
                          Path(".claude-plugin/marketplace.json/settings.toml"), Path(PLUGIN),
                          Path(PLUGIN) / "settings.toml")
        for agent in ("codex", "claude"):
            for number, relative in enumerate(relative_paths):
                with self.subTest(agent=agent, relative=str(relative)):
                    self.codex = self.root / f"codex-{agent}-{number}"
                    self.claude = self.root / f"claude-{agent}-{number}"
                    target = self.codex if agent == "codex" else self.claude
                    self.settings = target / relative
                    with self.assertRaisesRegex(WorkflowError, "solaparse"):
                        self.install()
                    self.assertFalse(self.codex.exists())
                    self.assertFalse(self.claude.exists())

    def test_distinct_settings_inside_marketplace_root_are_allowed(self):
        self.settings = self.codex / "settings.toml"
        self.install()
        settings = tomllib.loads(self.settings.read_text(encoding="utf-8"))
        self.assertTrue(settings["plugins"][f"{PLUGIN}@crececonia"]["enabled"])
        manifest = json.loads((self.codex / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["plugins"][0]["name"], PLUGIN)

    def test_dotdot_destination_cannot_enter_private_library(self):
        intermediate = self.root / "intermediate"
        intermediate.mkdir()
        self.codex = intermediate / ".." / "library" / "inside"
        with self.assertRaises(WorkflowError):
            self.install()
        self.assertFalse((self.config.library_dir / "inside").exists())

    def test_symlink_destination_rejected(self):
        outside = self.root / "outside"
        outside.mkdir()
        try:
            self.codex.symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("Symlinks unavailable for this Windows user")
        with self.assertRaises(WorkflowError):
            self.install(overwrite_local=True)
        self.assertEqual(list(outside.iterdir()), [])
