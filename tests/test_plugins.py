import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reel_skill_factory import core, plugins, worker
from reel_skill_factory.core import Config, WorkflowError
from reel_skill_factory.library import save_draft

PLUGIN = "crececonia-diseno"


class PluginTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.config = Config(self.root, "base", 60, library_dir=self.root / "library")
        self.base = self.config.library_dir / "plugins" / PLUGIN
        for name, value in (("STATE_DIR", self.root / "state"),
                            ("STATE_PATH", self.root / "state" / "results.sqlite3"),
                            ("LEGACY_STATE_PATH", self.root / "state" / "results.json")):
            p = patch.object(worker, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(core, "_model_json", side_effect=self.model)
        self.model_mock = p.start()
        self.addCleanup(p.stop)

    @staticmethod
    def model(prompt, schema, output, workdir, payload, **kwargs):
        if prompt == "plugin_index.md":
            return {"description": "Orquesta diseño de interfaces", "instructions_md":
                    "Usa en orden: " + ", ".join(m["slug"] for m in payload["members"])}
        ids = [v["item_id"] for v in payload["source_videos"]]
        return {"slug": payload["existing"]["slug"], "description": "Diseño combinado",
                "instructions_md": "## Composición\nCombina jerarquía y contraste.",
                "sections": [{"title": "Composición", "source_item_ids": ids}],
                "removed": [{"text": "Repetición", "reason": "Duplicada en ambos vídeos"}]}

    def draft(self, item="A", slug="jerarquia", *, overlap=None, category=PLUGIN, body="Jerarquía"):
        folder = self.config.library_dir / "drafts" / item
        folder.mkdir(parents=True, exist_ok=True)
        text = f'---\nname: {slug}\ndescription: "Diseño"\n---\n\n{body}\n'
        (folder / "SKILL.md").write_text(text, encoding="utf-8")
        (folder / "source.md").write_text(f"Fuente: https://example.invalid/{item}\n", encoding="utf-8")
        metadata = {"item_id": item, "slug": slug, "title": slug, "classification": {
            "category": category, "source": "manual", "confidence": .9, "use_when": "Diseñar",
            "overlaps": overlap or [], "revision_sha256": hashlib.sha256(text.encode()).hexdigest()}}
        (folder / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
        return folder

    def approve(self):
        proposal = plugins.show(self.config, PLUGIN)
        return plugins.approve(self.config, PLUGIN, proposal["sha256"])

    def test_correction_preserves_approved_member(self):
        self.draft()
        plugins.propose(self.config, PLUGIN)
        self.approve()
        folder = self.draft(slug="wrong")
        result = {
            "slug": "changed", "title": "New", "description": "Useful sample skill",
            "instructions_md": "New steps.", "analysis": "Analysis", "evidence": [], "technical_sources": [],
        }
        with patch.object(worker, "JOBS_DIR", self.root / "jobs"):
            path = save_draft(self.config, "A", "source", result, update=True)
        self.assertEqual(result["slug"], "jerarquia")
        self.assertEqual(path.read_text("utf-8").splitlines()[1], "name: jerarquia")
        self.assertEqual(json.loads((folder / "metadata.json").read_text("utf-8"))["slug"], "jerarquia")
        proposal = plugins.propose(self.config, PLUGIN)
        self.assertEqual(proposal["removed_members"], [])
        self.assertEqual([m["slug"] for m in proposal["members"]], ["jerarquia"])

    def test_correction_preserves_secondary_merged_draft_slug(self):
        self.draft()
        self.draft("B", "contraste", overlap=[{"item_id": "A", "score": .9}])
        plugins.propose(self.config, PLUGIN)
        self.approve()
        result = {
            "slug": "changed", "title": "New", "description": "Useful sample skill",
            "instructions_md": "New steps.", "analysis": "Analysis", "evidence": [], "technical_sources": [],
        }
        with patch.object(worker, "JOBS_DIR", self.root / "jobs"):
            path = save_draft(self.config, "B", "source", result, update=True)
        self.assertEqual(path.read_text("utf-8").splitlines()[1], "name: contraste")
        proposal = plugins.propose(self.config, PLUGIN)
        self.assertEqual(proposal["removed_members"], [])
        self.assertEqual([m["slug"] for m in proposal["members"]], ["jerarquia"])

    def test_tree_manifests_and_bandeja(self):
        self.draft()
        proposal = plugins.propose(self.config, PLUGIN)
        self.assertEqual(proposal["version"], "1.0.0")
        folder = self.base / "proposal"
        for prefix in (".claude-plugin", ".codex-plugin"):
            data = json.loads((folder / prefix / "plugin.json").read_text(encoding="utf-8"))
            self.assertEqual(data["version"], "1.0.0")
            self.assertEqual(data["name"], PLUGIN)
        self.assertTrue((folder / "skills" / PLUGIN / "SKILL.md").is_file())
        self.assertTrue((folder / "skills" / "jerarquia" / "SKILL.md").is_file())
        with self.assertRaises(WorkflowError):
            plugins.propose(self.config, "bandeja")
        self.assertFalse((self.config.library_dir / "plugins" / "bandeja").exists())

    def test_accumulates_pending_and_new_member_bumps_minor(self):
        self.draft()
        plugins.propose(self.config, PLUGIN)
        self.draft("B", "contraste")
        proposal = plugins.propose(self.config, PLUGIN)
        self.assertEqual(len(proposal["members"]), 2)
        self.assertEqual(proposal["version"], "1.0.0")
        self.approve()
        self.draft("C", "color")
        proposal = plugins.propose(self.config, PLUGIN)
        self.assertEqual(proposal["version"], "1.1.0")
        self.assertEqual([m["contribution"] for m in proposal["members"]].count("unchanged"), 2)

    def test_correction_patch_and_explicit_major(self):
        self.draft()
        plugins.propose(self.config, PLUGIN)
        self.approve()
        self.draft(body="Jerarquía corregida")
        self.assertEqual(plugins.propose(self.config, PLUGIN)["version"], "1.0.1")
        self.assertEqual(plugins.propose(self.config, PLUGIN, major=True)["version"], "2.0.0")

    def test_merge_traceability_removed_and_reject(self):
        self.draft()
        plugins.propose(self.config, PLUGIN)
        self.approve()
        self.draft("B", "contraste", overlap=[{"item_id": "A", "score": .85}])
        proposal = plugins.propose(self.config, PLUGIN)
        member = proposal["members"][0]
        self.assertEqual(len(proposal["members"]), 1)
        self.assertEqual(proposal["version"], "1.1.0")
        self.assertEqual(member["contribution"], "merged")
        self.assertEqual(member["sections"][0]["source_item_ids"], ["A", "B"])
        self.assertTrue(member["removed"][0]["reason"])
        skill = (self.base / "proposal" / "skills" / member["slug"] / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("https://example.invalid/B", skill)
        rejected = plugins.reject_merge(self.config, PLUGIN, "B")
        self.assertEqual(len(rejected["members"]), 2)
        self.assertEqual(len(plugins.propose(self.config, PLUGIN)["members"]), 2)

    def test_bad_merge_output_does_not_replace_pending(self):
        self.draft()
        plugins.propose(self.config, PLUGIN)
        self.approve()
        self.draft("B", "contraste")
        old = plugins.propose(self.config, PLUGIN)
        self.draft("C", "color", overlap=[{"item_id": "A", "score": .9}])
        with patch.object(core, "_model_json", return_value={"slug": "bad"}), self.assertRaises(WorkflowError):
            plugins.propose(self.config, PLUGIN)
        self.assertEqual(plugins.show(self.config, PLUGIN)["sha256"], old["sha256"])

    def test_approve_cas_history_retry_and_marketplace(self):
        self.draft()
        first = plugins.propose(self.config, PLUGIN)
        with self.assertRaises(WorkflowError):
            plugins.approve(self.config, PLUGIN, "0" * 64)
        self.approve()
        plugins.approve(self.config, PLUGIN, first["sha256"])
        self.draft("B", "contraste")
        second = plugins.propose(self.config, PLUGIN)
        self.approve()
        history = self.base / "history" / "v1.0.0"
        self.assertEqual(json.loads((history / "plugin.lock.json").read_text())["version"], "1.0.0")
        before = (history / "plugin.lock.json").read_bytes()
        plugins.approve(self.config, PLUGIN, second["sha256"])
        self.assertEqual((history / "plugin.lock.json").read_bytes(), before)
        market = json.loads((self.config.library_dir / "plugins" / ".claude-plugin" / "marketplace.json").read_text())
        self.assertEqual(market["plugins"], [{"name": PLUGIN, "version": "1.1.0", "source": f"./{PLUGIN}"}])
        self.assertIsNone(plugins.show(self.config, PLUGIN))

    def test_archive_conflict_is_not_overwritten(self):
        self.draft()
        plugins.propose(self.config, PLUGIN)
        self.approve()
        history = self.base / "history" / "v1.0.0"
        history.mkdir(parents=True)
        (history / "plugin.lock.json").write_text('{"foreign":true}')
        self.draft("B", "contraste")
        plugins.propose(self.config, PLUGIN)
        with self.assertRaises(WorkflowError):
            self.approve()
        self.assertEqual((history / "plugin.lock.json").read_text(), '{"foreign":true}')

    def test_move_and_discard_exclude_sources(self):
        self.draft()
        self.draft("B", "contraste")
        plugins.propose(self.config, PLUGIN)
        plugins.move(self.config, "B", "crececonia-web")
        self.assertEqual([m["item_id"] for m in plugins.show(self.config, PLUGIN)["members"]], ["A"])
        self.assertEqual(plugins.show(self.config, "crececonia-web")["members"][0]["item_id"], "B")
        worker.save_state({"A": {"lifecycle": "discarded"}})
        plugins.propose(self.config, PLUGIN)
        self.assertIsNone(plugins.show(self.config, PLUGIN))

    def test_changed_skill_after_review_rejects_approval(self):
        self.draft()
        proposal = plugins.propose(self.config, PLUGIN)
        member = self.base / "proposal" / "skills" / "jerarquia" / "SKILL.md"
        member.write_text("tampered", encoding="utf-8")
        with self.assertRaises(WorkflowError):
            plugins.approve(self.config, PLUGIN, proposal["sha256"])

    def test_approval_resumes_after_partial_promotion_and_marketplace_failure(self):
        self.draft()
        plugins.propose(self.config, PLUGIN)
        self.approve()
        self.draft(body="Nueva jerarquía")
        proposal = plugins.propose(self.config, PLUGIN)
        original = plugins.atomic_write_bytes

        def fail_after_one_file(path, data):
            if path == self.base / ".codex-plugin" / "plugin.json":
                raise OSError("interrupted promotion")
            original(path, data)

        with patch.object(plugins, "atomic_write_bytes", side_effect=fail_after_one_file), self.assertRaises(OSError):
            self.approve()
        old = (self.base / "history" / "v1.0.0" / "plugin.lock.json").read_bytes()
        with patch.object(plugins, "_marketplace", side_effect=OSError("interrupted marketplace")), self.assertRaises(OSError):
            self.approve()
        plugins.approve(self.config, PLUGIN, proposal["sha256"])
        self.assertEqual((self.base / "history" / "v1.0.0" / "plugin.lock.json").read_bytes(), old)
        self.assertIsNone(plugins.show(self.config, PLUGIN))

    def test_discard_after_proposal_blocks_stale_approval(self):
        self.draft()
        proposal = plugins.propose(self.config, PLUGIN)
        worker.save_state({"A": {"lifecycle": "archived"}})
        with self.assertRaises(WorkflowError):
            plugins.approve(self.config, PLUGIN, proposal["sha256"])

    def test_merge_requires_sections_present_in_body(self):
        self.draft()
        plugins.propose(self.config, PLUGIN)
        self.approve()
        self.draft("B", "contraste", overlap=[{"item_id": "A", "score": .9}])

        def invalid(*args, **kwargs):
            answer = self.model(*args, **kwargs)
            answer["instructions_md"] = "Sin las secciones atribuidas a los vídeos."
            return answer

        with patch.object(core, "_model_json", side_effect=invalid), self.assertRaises(WorkflowError):
            plugins.propose(self.config, PLUGIN)

    def test_current_plugin_manual_edit_blocks_new_proposal(self):
        self.draft()
        plugins.propose(self.config, PLUGIN)
        self.approve()
        (self.base / "skills" / "jerarquia" / "SKILL.md").write_text("Edición manual", encoding="utf-8")
        self.draft("B", "contraste")
        with self.assertRaises(WorkflowError):
            plugins.propose(self.config, PLUGIN)

    def test_changed_approved_member_can_merge_with_another_current_member(self):
        self.draft()
        self.draft("B", "contraste")
        plugins.propose(self.config, PLUGIN)
        self.approve()
        self.draft(body="Ahora incluye contraste", overlap=[{"item_id": "B", "score": .9}])
        proposal = plugins.propose(self.config, PLUGIN)
        self.assertEqual(proposal["version"], "1.1.0")
        self.assertEqual(len(proposal["members"]), 1)
        self.assertEqual(proposal["members"][0]["contribution"], "merged")

    def test_new_source_merges_into_approved_synthesis(self):
        self.draft()
        self.draft("B", "contraste", overlap=[{"item_id": "A", "score": .9}])
        plugins.propose(self.config, PLUGIN)
        self.approve()
        approved = (self.base / "skills" / "jerarquia" / "SKILL.md").read_bytes().decode()
        self.model_mock.reset_mock()
        self.draft("C", "color", overlap=[{"item_id": "A", "score": .9}])
        plugins.propose(self.config, PLUGIN)
        merges = [call for call in self.model_mock.call_args_list if call.args[0] == "merge_skills.md"]
        self.assertEqual(len(merges), 1)
        self.assertEqual(merges[0].args[4]["existing"]["skill_md"], approved)

    def test_pending_overlap_is_independent_of_lexical_id_order(self):
        self.draft("Z", "jerarquia")
        plugins.propose(self.config, PLUGIN)
        self.draft("A", "contraste", overlap=[{"item_id": "Z", "score": .9}])
        proposal = plugins.propose(self.config, PLUGIN)
        self.assertEqual(len(proposal["members"]), 1)

    def test_approval_retries_after_partial_proposal_cleanup(self):
        self.draft()
        proposal = plugins.propose(self.config, PLUGIN)
        original = plugins._remove

        def fail_cleanup(folder, root):
            if folder == self.base / "proposal":
                (folder / "skills" / "jerarquia" / "SKILL.md").unlink()
                raise OSError("Windows cleanup interrupted")
            original(folder, root)

        with patch.object(plugins, "_remove", side_effect=fail_cleanup), self.assertRaises(OSError):
            self.approve()
        plugins.approve(self.config, PLUGIN, proposal["sha256"])
        self.assertIsNone(plugins.show(self.config, PLUGIN))
        self.assertFalse((self.base / "proposal").exists())

    def test_completed_approval_retry_validates_current_tree(self):
        self.draft()
        proposal = plugins.propose(self.config, PLUGIN)
        self.approve()
        (self.base / "skills" / "jerarquia" / "SKILL.md").write_text("manual")
        with self.assertRaises(WorkflowError):
            plugins.approve(self.config, PLUGIN, proposal["sha256"])

    def test_completed_approval_retry_preserves_newer_pending(self):
        self.draft()
        first = plugins.propose(self.config, PLUGIN)
        self.approve()
        self.draft("B", "contraste")
        second = plugins.propose(self.config, PLUGIN)
        plugins.approve(self.config, PLUGIN, first["sha256"])
        self.assertEqual(plugins.show(self.config, PLUGIN)["sha256"], second["sha256"])


class GroupingTests(unittest.TestCase):
    @staticmethod
    def source(item, **overlaps):
        return {"item_id": item, "sha256": "new", "classification": {
            "overlaps": [{"item_id": other, "score": score} for other, score in overlaps.items()]}}

    def grouped(self, sources, previous=()):
        return [[s["item_id"] for s in g] for g in plugins._groups(sources, list(previous), set())]

    def test_chain_does_not_merge_without_seed_overlap(self):
        self.assertEqual(self.grouped([self.source("A"), self.source("B", A=.9),
                                       self.source("C", B=.9)]), [["A", "B"], ["C"]])

    def test_threshold_and_explicit_member_disagreement(self):
        for score, expected in ((.8, [["A"], ["B"]]), (.85, [["A", "B"]]), (.9, [["A", "B"]])):
            with self.subTest(score=score):
                self.assertEqual(self.grouped([self.source("A"), self.source("B", A=score)]), expected)
        self.assertEqual(self.grouped([self.source("A"), self.source("B", A=.9),
                                       self.source("C", A=.95, B=.8)]), [["A", "B"], ["C"]])

    def test_best_seed_wins_over_best_other_member(self):
        sources = [self.source("A"), self.source("B", A=.9), self.source("C"),
                   self.source("D", A=.86, B=.99, C=.95)]
        self.assertEqual(self.grouped(sources), [["A", "B"], ["C", "D"]])

    def test_existing_correction_requires_destination_seed(self):
        previous = [{"source_videos": [{"item_id": i} for i in ids],
                     "source_revisions": {i: "old" if i == "C" else "new" for i in ids}}
                    for ids in (("A", "B"), ("C", "D"))]
        for overlaps in ({"B": .9}, {"A": .9, "B": .8}):
            with self.subTest(overlaps=overlaps):
                sources = [self.source("A"), self.source("B"), self.source("C", **overlaps), self.source("D")]
                self.assertEqual(self.grouped(sources, previous), [["A", "B"], ["C", "D"]])

    def test_approved_groups_are_preserved(self):
        previous = [{"source_videos": [{"item_id": "A"}, {"item_id": "B"}],
                     "source_revisions": {"A": "new", "B": "new"}}]
        self.assertEqual(self.grouped([self.source("A"), self.source("B")], previous), [["A", "B"]])
