"""Plugin integration uses isolated libraries and model doubles only."""

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from reel_skill_factory import __main__ as cli, classify, core, worker
from reel_skill_factory.core import Config, WorkflowError
from reel_skill_factory.inputs import InboxItem


class PluginIntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = Config(self.root, "base", 60, library_dir=self.root / "library")
        self.state = {}
        for name, value in (("STATE_DIR", self.root / "state"),
                            ("STATE_PATH", self.root / "state" / "results.sqlite3"),
                            ("LEGACY_STATE_PATH", self.root / "state" / "results.json"),
                            ("JOBS_DIR", self.root / "jobs")):
            patcher = patch.object(worker, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.answer = {"category": "crececonia-diseno", "confidence": .9,
                       "use_when": "Diseñar UI", "techniques": [], "overlaps": []}

    def skill(self, item_id, *, category=None, approved=False, lifecycle=None):
        slug = item_id.lower()
        path = self.config.library_dir / ("approved" if approved else "drafts") / (slug if approved else item_id)
        path.mkdir(parents=True, exist_ok=True)
        skill = path / "SKILL.md"
        skill.write_text(f"---\nname: {slug}\ndescription: Useful UI method\n---\nUse {item_id}.\n", encoding="utf-8")
        metadata = {"item_id": item_id, "slug": slug, "title": item_id}
        if category:
            metadata["classification"] = {**self.answer, "category": category, "source": "manual"}
        if lifecycle:
            metadata["lifecycle"] = lifecycle
        (path / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
        self.state[item_id] = {"status": "draft", "draft_path": str(skill)}
        return skill

    def run_cli(self, *args):
        with patch.object(cli, "_load", return_value=self.config), \
             patch.object(cli, "read_catalog_state", return_value=self.state), \
             patch.object(cli, "worker_lock") as lock, \
             patch("sys.argv", ["engine", *args]), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(), 0)
            lock.return_value.__enter__.assert_called_once()
            return json.loads(output.getvalue())

    def test_classified_index_deduplicates_and_excludes_parked_or_stale(self):
        self.skill("ONE", category="crececonia-diseno", approved=True)
        self.skill("ONE", category="crececonia-web")
        self.skill("TWO", category="crececonia-diseno")
        self.state["TWO"]["lifecycle"] = "discarded"
        self.skill("THREE", category="crececonia-diseno", lifecycle="archived")
        stale = self.skill("FOUR", category="crececonia-diseno")
        meta = stale.parent / "metadata.json"
        value = json.loads(meta.read_text(encoding="utf-8"))
        value["classification"].update(source="model", revision_sha256="outdated")
        meta.write_text(json.dumps(value), encoding="utf-8")
        self.assertEqual(classify.classified_index(self.config, state=self.state), {
            "crececonia-web": [{"item_id": "ONE", "slug": "one", "title": "ONE"}]})

    def test_cli_all_accumulates_dry_run_context_without_writing(self):
        first = self.skill("ONE")
        second = self.skill("TWO")
        original = [p.with_name("metadata.json").read_bytes() for p in (first, second)]
        contexts = []
        def model(*args, **kwargs):
            contexts.append(copy.deepcopy(args[4]["classified_skills"]))
            return self.answer
        with patch.object(core, "_model_json", side_effect=model):
            result = self.run_cli("classify", "--all")
        self.assertEqual(len(result), 2)
        self.assertEqual(contexts[0], {})
        self.assertEqual(contexts[1]["crececonia-diseno"][0]["item_id"], "ONE")
        self.assertEqual([p.with_name("metadata.json").read_bytes() for p in (first, second)], original)

    def test_unclassified_draft_does_not_reuse_approved_classification(self):
        self.skill("ONE", category="crececonia-diseno", approved=True)
        self.skill("ONE")
        self.assertEqual(classify.classified_index(self.config, state={}), {})

    def test_set_category_supports_approved_only_member(self):
        approved = self.skill("ONE", category="crececonia-diseno", approved=True)
        result = classify.set_category(self.config, "ONE", "crececonia-web")
        self.assertEqual(result["category"], "crececonia-web")
        self.assertEqual(json.loads(approved.with_name("metadata.json").read_text(encoding="utf-8"))[
            "classification"]["source"], "manual")

    def test_set_category_updates_both_copies(self):
        approved = self.skill("ONE", category="crececonia-diseno", approved=True)
        draft = self.skill("ONE", category="crececonia-diseno")
        classify.set_category(self.config, "ONE", "crececonia-web")
        for skill in (draft, approved):
            classification = json.loads(skill.with_name("metadata.json").read_text(encoding="utf-8"))["classification"]
            self.assertEqual(classification["category"], "crececonia-web")
            self.assertEqual(classification["source"], "manual")

    def test_cli_all_skips_parked_videos(self):
        self.skill("ONE")
        self.state["ONE"]["lifecycle"] = "archived"
        with patch.object(core, "_model_json") as model:
            self.assertEqual(self.run_cli("classify", "--all", "--apply"), [])
        model.assert_not_called()

    def test_worker_passes_context_and_records_proposal_failure(self):
        from reel_skill_factory import plugins
        self.skill("OLDER", category="crececonia-diseno")
        skill = self.skill("NEW")
        item = InboxItem("NEW", "video source", "input.txt", None, "url", None)
        result = {"status": "skillable", "review_reason": "none", "analysis": "ok"}
        with patch.object(plugins, "propose", side_effect=WorkflowError("index unavailable")) as propose, \
             patch.object(worker, "inspect_video", return_value={"has_audio": False}), \
             patch.object(worker, "_analyze", return_value=({}, result)), \
             patch.object(worker, "_save_current"), patch.object(worker, "_write_json"), \
             patch.object(worker, "save_draft", return_value=skill), \
             patch.object(worker, "classify_skill", return_value=self.answer) as model, \
             patch.object(worker, "create_demo"):
            worker._process_item(item, self.config, self.state, worker.ProcessOptions())
        self.assertEqual(model.call_args.kwargs["existing"]["crececonia-diseno"][0]["item_id"], "OLDER")
        propose.assert_called_once_with(self.config, "crececonia-diseno")
        self.assertEqual(self.state["NEW"]["status"], "draft")
        self.assertEqual(self.state["NEW"]["plugin_error"], "index unavailable")

    def test_plugin_commands_dispatch_under_worker_lock(self):
        from reel_skill_factory import plugins
        doubles = {name: Mock(return_value={"ok": name})
                   for name in ("list_plugins", "propose", "show", "approve", "reject_merge", "move")}
        cases = ((["list"], "list_plugins", ()),
                 (["show", "crececonia-web"], "show", ("crececonia-web",)),
                 (["approve", "crececonia-web", "--sha256", "abc"], "approve", ("crececonia-web", "abc")),
                 (["reject-merge", "crececonia-web", "ONE"], "reject_merge", ("crececonia-web", "ONE")),
                 (["move", "ONE", "crececonia-web"], "move", ("ONE", "crececonia-web")))
        with patch.multiple(plugins, **doubles):
            for args, method, expected in cases:
                with self.subTest(args=args):
                    self.run_cli("plugins", *args)
                    doubles[method].assert_called_once_with(self.config, *expected)

    def test_plugins_propose_all_omits_bandeja_and_forwards_major(self):
        from reel_skill_factory import plugins
        with patch.object(plugins, "propose", return_value={"ok": True}) as propose:
            self.run_cli("plugins", "propose", "--all", "--major")
        self.assertEqual({call.args[1] for call in propose.call_args_list},
                         classify.categories() - {"bandeja"})
        self.assertTrue(all(call.kwargs == {"major": True} for call in propose.call_args_list))
