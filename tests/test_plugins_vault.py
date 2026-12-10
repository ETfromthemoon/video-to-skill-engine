import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reel_skill_factory import vault
from reel_skill_factory.core import Config


class PluginVaultTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = Config(self.root, "base", 60, library_dir=self.root / "library")
        self.plugin = "crececonia-diseno"
        self.proposal = {
            "plugin": self.plugin, "base_version": "1.0.0", "version": "1.1.0", "sha256": "a" * 64,
            "source_videos": [{"item_id": "VIDEO2", "source": "https://example.test/<video>"}],
            "index_diff": "-Antes\n+Después <script>índice</script>",
            "members": [
                {"item_id": "VIDEO1", "slug": "existing", "contribution": "unchanged", "confidence": .9},
                {"item_id": "VIDEO2", "slug": "merged", "contribution": "merged", "confidence": .85,
                 "merge_item_ids": ["VIDEO2"],
                 "source_videos": [{"item_id": "VIDEO1", "source": "origen <uno>"},
                                   {"item_id": "VIDEO2", "source": "origen <dos>"}],
                 "diff": "-viejo\n+nuevo <script>fusión</script>",
                 "sections": [{"title": "Jerarquía <visual>", "source_item_ids": ["VIDEO1", "VIDEO2"]}],
                 "removed": [{"text": "Regla <antigua>", "reason": "Duplicada <razón>"}]},
                {"item_id": "VIDEO3", "slug": "new", "contribution": "new", "confidence": .95},
            ],
        }

    def render(self, *, token="token"):
        with patch.object(vault, "plugins", create=True) as plugins:
            plugins.list_plugins.return_value = [
                {"id": self.plugin, "version": "1.0.0", "pending_proposal": True},
                {"id": "crececonia-web", "version": None, "pending_proposal": False},
            ]
            plugins.show.return_value = self.proposal
            return vault.render_vault({}, self.root / "jobs", self.root, token=token, config=self.config)

    def test_pending_card_shows_versions_members_confidence_diffs_and_source_per_section(self):
        html = self.render()
        for text in ("Plugins", "v1.0.0 → v1.1.0 (propuesta)", "Nuevos", "Fusionados", "Sin cambios",
                     "85%", "Diff del índice", "Diff de fusión", "VIDEO1", "VIDEO2", "Jerarquía &lt;visual&gt;",
                     "origen &lt;uno&gt;", "origen &lt;dos&gt;", "Regla &lt;antigua&gt;", "Duplicada &lt;razón&gt;"):
            self.assertIn(text, html)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;índice&lt;/script&gt;", html)
        self.assertIn("&lt;script&gt;fusión&lt;/script&gt;", html)

    def test_forms_bind_approval_hash_and_include_member_controls(self):
        html = self.render()
        for label in ("Aprobar versión", "Mover skill a…", "Rechazar fusión", "Descartar vídeo"):
            self.assertIn(label, html)
        self.assertIn('name="sha256" value="' + "a" * 64 + '"', html)
        self.assertIn('name="plugin_id" value="crececonia-diseno"', html)
        self.assertIn('name="category"', html)
        self.assertIn('value="bandeja"', html)
        self.assertIn('value="plugin-approve"', html)
        self.assertIn('value="plugin-reject-merge"', html)
        self.assertIn('value="plugin-move"', html)
        self.assertEqual(html.count('value="plugin-reject-merge"'), 1)

    def test_static_card_has_no_plugin_action_forms(self):
        html = self.render(token=None)
        self.assertIn("v1.0.0 → v1.1.0 (propuesta)", html)
        self.assertNotIn('value="plugin-approve"', html)
        self.assertNotIn('value="plugin-move"', html)

    def test_no_config_keeps_existing_render_contract(self):
        html = vault.render_vault({}, self.root / "jobs", self.root)
        self.assertIn("Aún no hay videos procesados.", html)

