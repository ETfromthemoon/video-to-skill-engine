import hashlib
import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from lifecycle_support import ITEM, LifecycleCase

from reel_skill_factory import worker
from reel_skill_factory.vault import presentation, render_vault, write_vault


def card_titles(html: str) -> list[str]:
    return re.findall(r'<span class="card-title">([^<]*)</span>', html)


class VaultListTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.jobs = self.root / "jobs"

    def test_cards_are_sorted_newest_first(self):
        state = {"AAA": {"status": "failed", "filename": "viejo", "created_at": 100.0},
                 "ZZZ": {"status": "failed", "filename": "medio", "created_at": 200.0},
                 "MMM": {"status": "failed", "filename": "nuevo", "created_at": 300.0}}
        self.assertEqual(card_titles(render_vault(state, self.jobs, self.root)), ["nuevo", "medio", "viejo"])

    def test_pending_counter_counts_items_waiting_for_the_user(self):
        state = {"A": {"status": "draft"}, "B": {"status": "needs_review"}, "C": {"status": "processing"},
                 "D": {"status": "draft", "lifecycle": "discarded"}, "E": {"status": "failed"}}
        html = render_vault(state, self.jobs, self.root, token="t")
        self.assertIn("2 pendientes de revisión", html)
        self.assertIn("Nada pendiente", render_vault({"C": {"status": "processing"}}, self.jobs, self.root))

    def test_parked_items_move_to_their_own_section_with_restore_buttons(self):
        state = {"A": {"status": "draft", "filename": "visible"},
                 "B": {"status": "draft", "filename": "descartado", "lifecycle": "discarded"},
                 "C": {"status": "failed", "filename": "archivado", "lifecycle": "archived"}}
        html = render_vault(state, self.jobs, self.root, token="t")
        main, parked = html.split('<details class="parked">')
        self.assertIn("visible", main)
        self.assertNotIn("descartado", main)
        self.assertIn("Descartadas y archivadas (2)", parked)
        self.assertIn('value="restore"', parked)
        self.assertIn('value="discard"', main)

    def test_static_vault_uses_the_configured_harness_invocation(self):
        config = SimpleNamespace(harness="claude", invocation_hint=None)
        self.assertEqual(presentation(config), ("/{name}", "Claude Code"))
        self.assertEqual(presentation(SimpleNamespace(harness="codex", invocation_hint="usa {name}"))[0], "usa {name}")
        self.assertEqual(presentation(None), ("${name}", "Codex"))
        self.assertIn("Nada pendiente", write_vault({}, self.jobs, self.root, config=config).read_text(encoding="utf-8"))

    def test_intent_and_correction_field_are_shown(self):
        html = render_vault({"A": {"status": "needs_review", "task_intent": "Rediseñar <paneles>"}},
                            self.jobs, self.root, token="t")
        self.assertIn("Rediseñar &lt;paneles&gt;", html)
        self.assertIn('name="intent"', html)


class InstalledSkillVaultTests(LifecycleCase):
    def render(self, **kwargs) -> str:
        return render_vault(worker.load_state(), self.jobs, self.root / ".local-state", token="t", **kwargs)

    def test_active_skill_shows_real_installed_content_and_harness_invocation(self):
        self.write_draft("Paso uno.")
        self.approve()
        self.installed().write_text("---\nname: example\ndescription: x\n---\n\nEditado <a mano>\n", encoding="utf-8")
        html = self.render(invocation="/{name}", harness_label="Claude Code")
        self.assertIn("Activa · v1", html)
        self.assertIn("<code>/example</code>", html)
        self.assertNotIn("$example", html)
        self.assertIn("Ver SKILL.md instalado", html)
        self.assertIn("Editado &lt;a mano&gt;", html)
        self.assertIn("Editaste a mano", html)
        self.assertIn('value="uninstall"', html)
        self.assertIn('name="force"', html)
        self.assertIn("Mejorar esta skill", html)

    def test_regenerated_draft_of_active_skill_offers_the_next_version(self):
        self.write_draft("Paso uno.")
        self.approve()
        self.installed().write_text("Editado", encoding="utf-8")
        self.write_draft("Paso uno y dos.")
        html = self.render()
        self.assertIn("nueva versión por revisar", html)
        self.assertIn("Aprobar e instalar v2", html)
        self.assertIn('name="overwrite_local"', html)
        self.assertIn('type="hidden" name="skill_name" value="example"', html)
        self.assertIn("1 pendiente de revisión", html)
        self.assertEqual(html.count('<details class="card" open>'), 1)

    def test_unreadable_installed_file_does_not_break_the_page(self):
        self.write_draft("Paso uno.")
        self.approve()
        self.installed().write_bytes(b"\xff\xfe no es utf-8")
        activation = self.activation()
        activation["version"] = "basura"
        (self.job / "activation.json").write_text(json.dumps(activation), encoding="utf-8")
        html = self.render()
        self.assertIn("Activa · v1", html)
        self.assertIn("Editaste a mano", html)

    def test_uninstalled_skill_offers_reinstall(self):
        from reel_skill_factory import transitions
        self.write_draft("Paso uno.")
        self.approve()
        transitions.uninstall(self.config, ITEM)
        html = self.render()
        self.assertIn("Desinstalada", html)
        self.assertIn('value="reinstall"', html)
        self.assertNotIn("Para usarla en", html)

    def test_revision_hash_matches_activation(self):
        skill = self.write_draft("Paso uno.")
        self.approve()
        self.assertEqual(self.activation()["revision"], hashlib.sha256(skill.encode()).hexdigest())
        self.assertNotIn("nueva versión", self.render())
        self.assertEqual(json.loads((self.job / "activation.json").read_text(encoding="utf-8"))["version"], 1)


if __name__ == "__main__":
    unittest.main()
