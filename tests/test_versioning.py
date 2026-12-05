import json
import unittest
from unittest.mock import patch

from lifecycle_support import ITEM, LifecycleCase

from reel_skill_factory import lifecycle
from reel_skill_factory.core import WorkflowError


class SkillVersioningTests(LifecycleCase):
    def test_first_approval_is_version_one_and_marks_the_item_active(self):
        self.write_draft("Paso uno.")
        self.approve()
        self.assertEqual(self.activation()["version"], 1)
        record = self.record()
        self.assertEqual((record["version"], record["lifecycle"], record["active"]), (1, "active", True))
        metadata = json.loads((self.config.library_dir / "approved" / "example" / "metadata.json")
                              .read_text(encoding="utf-8"))
        self.assertEqual(metadata["version"], 1)

    def test_approving_an_improved_draft_creates_a_new_version_and_keeps_history(self):
        first = self.write_draft("Paso uno.")
        self.approve(name="mi-skill")
        second = self.write_draft("Paso uno mejorado y paso dos.")
        paths = self.approve()
        self.assertEqual(paths, [self.installed("mi-skill")])
        installed = self.installed("mi-skill").read_text(encoding="utf-8")
        self.assertIn("paso dos", installed)
        self.assertTrue(installed.startswith("---\nname: mi-skill\n"))
        self.assertEqual(self.activation()["version"], 2)
        self.assertEqual(self.record()["version"], 2)
        history = self.config.library_dir / "history" / ITEM / "v1"
        self.assertEqual((history / "SKILL.md").read_text(encoding="utf-8"),
                         first.replace("name: example", "name: mi-skill"))
        self.assertEqual(json.loads((history / "activation.json").read_text(encoding="utf-8"))["version"], 1)
        self.assertEqual(self.activation()["previous_versions"][0]["version"], 1)
        approved = self.config.library_dir / "approved" / "mi-skill"
        self.assertEqual(sorted(p.name for p in approved.iterdir()), ["SKILL.md", "metadata.json", "source.md"])
        self.assertIn("paso dos", (approved / "source.md").read_text(encoding="utf-8"))
        self.assertNotEqual(first, second)

    def test_hand_edited_install_is_not_overwritten_without_confirmation(self):
        self.write_draft("Paso uno.")
        self.approve()
        self.installed().write_text("Mi versión editada a mano", encoding="utf-8")
        self.write_draft("Versión regenerada.")
        with self.assertRaisesRegex(WorkflowError, "Editaste a mano"):
            self.approve()
        self.assertEqual(self.installed().read_text(encoding="utf-8"), "Mi versión editada a mano")
        self.assertEqual(self.activation()["version"], 1)
        self.assertFalse((self.config.library_dir / "history").exists())

        self.approve(overwrite_local=True)
        self.assertIn("Versión regenerada", self.installed().read_text(encoding="utf-8"))
        edits = self.config.library_dir / "history" / ITEM / "v1" / "local-edits"
        self.assertEqual((edits / "0-SKILL.md").read_text(encoding="utf-8"), "Mi versión editada a mano")
        self.assertEqual(json.loads((edits / "index.json").read_text(encoding="utf-8")),
                         {"0-SKILL.md": str(self.installed())})

    def test_same_revision_and_renames_are_rejected_on_promotion(self):
        self.write_draft("Paso uno.")
        self.approve()
        with self.assertRaisesRegex(WorkflowError, "ya está instalada"):
            self.approve()
        self.write_draft("Paso dos.")
        with self.assertRaisesRegex(WorkflowError, "rename"):
            self.approve(name="otro-nombre")
        self.assertEqual(self.activation()["version"], 1)

    def test_promotion_interrupted_while_writing_targets_can_be_retried(self):
        self.write_draft("Paso uno.")
        self.targets = [self.root / "agent", self.root / "agent2"]
        self.approve()
        self.write_draft("Paso dos.")
        real_write = lifecycle.write_text
        failures = []

        def flaky(path, content):
            if path == self.targets[1] / "example" / "SKILL.md" and not failures:
                failures.append(path)
                raise OSError("archivo bloqueado")
            real_write(path, content)

        with patch.object(lifecycle, "write_text", side_effect=flaky):
            with self.assertRaises(OSError):
                self.approve()
            self.assertEqual(self.activation()["version"], 1)
            self.approve()  # the first copy already has v2 content: not a manual edit
        self.assertEqual(self.activation()["version"], 2)
        for root in self.targets:
            self.assertIn("Paso dos", (root / "example" / "SKILL.md").read_text(encoding="utf-8"))
        history = self.config.library_dir / "history" / ITEM / "v1" / "SKILL.md"
        self.assertIn("Paso uno", history.read_text(encoding="utf-8"))

    def test_tampered_activation_paths_are_refused(self):
        self.write_draft("Paso uno.")
        self.approve()
        victim = self.root / "otra-cosa.txt"
        victim.write_text("no tocar", encoding="utf-8")
        activation = self.activation()
        activation["installed"].append(str(victim))
        (self.job / "activation.json").write_text(json.dumps(activation), encoding="utf-8")
        self.write_draft("Paso dos.")
        with self.assertRaisesRegex(WorkflowError, "rutas inesperadas"):
            self.approve(overwrite_local=True)
        self.assertEqual(victim.read_text(encoding="utf-8"), "no tocar")

    def test_new_version_still_requires_a_passing_review_or_accepted_gaps(self):
        self.write_draft("Paso uno.")
        self.approve()
        self.write_draft("Versión con vacíos.", verdict="review")
        with self.assertRaisesRegex(WorkflowError, "vacíos"):
            self.approve()
        self.approve(accept_gaps=True)
        self.assertTrue(self.activation()["accepted_gaps"])


if __name__ == "__main__":
    unittest.main()
