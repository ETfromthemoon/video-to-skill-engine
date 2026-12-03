import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from reel_skill_factory import backends, core, state_store, worker
from reel_skill_factory.core import (TransientError, WorkflowError, _check_evidence, configure_models,
                                     load_config, normalize_source_url)
from reel_skill_factory.fsutil import atomic_write_text


class StateStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "results.sqlite3"

    def test_round_trip_and_delete(self):
        state_store.save_state(self.db, {"a": {"status": "draft"}, "b": {"status": "failed"}})
        state_store.save_state(self.db, {"a": {"status": "draft", "x": "ñ"}})
        self.assertEqual(state_store.load_state(self.db), {"a": {"status": "draft", "x": "ñ"}})

    def test_legacy_json_is_migrated_once(self):
        legacy = Path(self.temp.name) / "results.json"
        legacy.write_text(json.dumps({"ABC": {"status": "draft"}}), encoding="utf-8")
        self.assertEqual(state_store.load_state(self.db, legacy), {"ABC": {"status": "draft"}})
        self.assertFalse(legacy.exists())
        self.assertTrue(legacy.with_name("results.json.migrated").exists())

    def test_corrupt_legacy_state_is_reported(self):
        legacy = Path(self.temp.name) / "results.json"
        legacy.write_text("{roto", encoding="utf-8")
        with self.assertRaises(state_store.StateError):
            state_store.load_state(self.db, legacy)

    def test_interrupted_old_migration_recovers_without_overwriting_new_records(self):
        legacy = Path(self.temp.name) / "results.json"
        claimed = legacy.with_name("results.json.migrating")
        claimed.write_text(json.dumps({"a": {"status": "draft"}, "b": {"status": "failed"}}))
        state_store.save_state(self.db, {"a": {"status": "approved"}, "new": {"status": "draft"}})
        state = state_store.load_state(self.db, legacy)
        self.assertEqual(state["a"]["status"], "approved")
        self.assertIn("b", state)
        self.assertIn("new", state)
        self.assertTrue(legacy.with_name("results.json.migrated").is_file())

    def test_interruption_rolls_back_and_retry_keeps_source(self):
        legacy = Path(self.temp.name) / "results.json"
        legacy.write_text(json.dumps({"a": {"status": "draft"}}))
        real_import = state_store._import_legacy

        def interrupted(connection, source):
            real_import(connection, source)
            raise RuntimeError("power loss before commit")

        with patch.object(state_store, "_import_legacy", side_effect=interrupted):
            with self.assertRaises(RuntimeError):
                state_store.load_state(self.db, legacy)
        self.assertTrue(legacy.is_file())
        self.assertEqual(state_store.load_state(self.db), {})
        self.assertEqual(state_store.load_state(self.db, legacy), {"a": {"status": "draft"}})

    def test_committed_migration_not_replayed_when_archive_fails(self):
        legacy = Path(self.temp.name) / "results.json"
        legacy.write_text(json.dumps({"a": {"status": "draft"}}))
        with patch.object(Path, "rename", side_effect=PermissionError("locked")):
            with self.assertRaises(state_store.StateError):
                state_store.load_state(self.db, legacy)
        state_store.save_state(self.db, {})
        self.assertEqual(state_store.load_state(self.db, legacy), {})
        self.assertTrue(legacy.with_name("results.json.migrated").is_file())

    def test_concurrent_migration_returns_complete_state(self):
        legacy = Path(self.temp.name) / "results.json"
        expected = {str(i): {"status": "draft"} for i in range(30)}
        legacy.write_text(json.dumps(expected))
        results, errors = [], []

        def read():
            try:
                results.append(state_store.load_state(self.db, legacy))
            except Exception as exc:
                errors.append(str(exc))

        threads = [threading.Thread(target=read) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(results, [expected] * 4)

    def test_update_record_merges_and_drops_none(self):
        state_store.save_state(self.db, {"a": {"status": "failed", "error": "x"}})
        record = state_store.update_record(self.db, "a", {"status": "draft", "error": None})
        self.assertEqual(record, {"status": "draft"})
        self.assertEqual(state_store.load_state(self.db)["a"], {"status": "draft"})


class AtomicWriteTests(unittest.TestCase):
    def test_concurrent_writers_never_collide(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "shared.json"
            errors = []

            def write(value):
                try:
                    for _ in range(20):
                        atomic_write_text(target, value)
                except OSError as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=write, args=(str(i) * 50,)) for i in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(errors, [])
            self.assertEqual(len(set(target.read_text(encoding="utf-8"))), 1)
            self.assertEqual([p.name for p in Path(temp).iterdir()], ["shared.json"])


class RetryPolicyTests(unittest.TestCase):
    def test_transient_failures_back_off_then_stop(self):
        record = {}
        for attempt in range(1, worker.MAX_AUTO_RETRIES + 1):
            record = worker._failure_record(record, TransientError("rate limit"))
            self.assertEqual(record["attempts"], attempt)
        self.assertNotIn("next_retry_at", record)
        self.assertFalse(worker.is_auto_retry_due(record, now=time.time() + 10**9))

    def test_retry_is_due_only_after_delay(self):
        record = worker._failure_record({}, TransientError("timeout"))
        self.assertFalse(worker.is_auto_retry_due(record))
        self.assertTrue(worker.is_auto_retry_due(record, now=record["next_retry_at"] + 1))
        self.assertEqual(worker.retry_delay(2), 2 * worker.retry_delay(1))

    def test_permanent_failures_are_not_retried(self):
        record = worker._failure_record({}, WorkflowError("formato inválido"))
        self.assertFalse(record["transient"])
        self.assertFalse(worker.is_auto_retry_due(record, now=time.time() + 10**9))


class RunClassificationTests(unittest.TestCase):
    def fake(self, returncode, stderr):
        return subprocess.CompletedProcess([], returncode, stdout="", stderr=stderr)

    def test_rate_limit_is_transient(self):
        with patch.object(core, "_run_process", return_value=self.fake(1, "Error: 429 rate limit")):
            with self.assertRaises(TransientError):
                core.run(["codex"])

    def test_other_errors_are_permanent(self):
        with patch.object(core, "_run_process", return_value=self.fake(2, "invalid schema")):
            with self.assertRaises(WorkflowError) as caught:
                core.run(["codex"])
        self.assertNotIsInstance(caught.exception, TransientError)

    def test_timeout_is_transient_and_missing_tool_is_not(self):
        with patch.object(core, "_run_process", side_effect=subprocess.TimeoutExpired("codex", 1)):
            with self.assertRaises(TransientError):
                core.run(["codex"])
        with patch.object(core, "_run_process", side_effect=FileNotFoundError()):
            with self.assertRaises(WorkflowError) as caught:
                core.run(["codex"])
        self.assertNotIsInstance(caught.exception, TransientError)


class ProcessTreeTests(unittest.TestCase):
    def test_timeout_kills_grandchildren(self):
        with tempfile.TemporaryDirectory() as temp:
            marker = Path(temp) / "alive.txt"
            # parent spawns a long-lived child; the timeout must kill both.
            child = ("import time, pathlib; time.sleep(3); "
                     f"pathlib.Path({str(marker)!r}).write_text('vivo')")
            parent = ("import subprocess, sys, time; "
                      f"subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(60)")
            started = time.monotonic()
            with self.assertRaises(TransientError):
                core.run([sys.executable, "-c", parent], timeout=1)
            self.assertLess(time.monotonic() - started, 20)
            time.sleep(4)
            self.assertFalse(marker.exists(), "el proceso nieto sobrevivió al tiempo agotado")

    def test_resolves_windows_cmd_wrappers(self):
        with patch.object(core.shutil, "which", return_value=r"C:\npm\tool.cmd"):
            self.assertEqual(core._resolve_executable(["tool", "-x"], None), [r"C:\npm\tool.cmd", "-x"])
        self.assertEqual(core._resolve_executable([r"C:\abs\tool.exe"], None), [r"C:\abs\tool.exe"])


class SourceUrlTests(unittest.TestCase):
    def test_supported_platforms(self):
        cases = {
            "https://www.youtube.com/shorts/abcdefghijk?feature=share": "yt-abcdefghijk",
            "https://youtu.be/abcdefghijk": "yt-abcdefghijk",
            "https://www.youtube.com/watch?v=abcdefghijk&t=3": "yt-abcdefghijk",
            "https://www.tiktok.com/@user.name/video/7234567890123456789": "tt-7234567890123456789",
            "https://www.instagram.com/reel/ABC_1/?igsh=x": "ABC_1",
        }
        for url, item_id in cases.items():
            with self.subTest(url=url):
                self.assertEqual(normalize_source_url(url)[1], item_id)

    def test_unknown_or_spoofed_hosts_are_rejected(self):
        for url in ("https://youtube.com.evil.test/watch?v=abcdefghijk", "https://vimeo.com/123",
                    "http://youtu.be/abcdefghijk", "https://www.youtube.com/watch?v=short",
                    "https://user@www.tiktok.com/@a/video/12345678901"):
            with self.subTest(url=url), self.assertRaises(WorkflowError):
                normalize_source_url(url)


class EvidenceTests(unittest.TestCase):
    def test_returns_normalized_copy_without_mutating_input(self):
        evidence = [{"timestamp": "00:05", "modality": "audio", "finding": "Paso uno"}]
        normalized = _check_evidence(evidence, "[00:05] Paso uno", None)
        self.assertEqual(evidence[0]["timestamp"], "00:05")
        self.assertEqual(normalized[0]["timestamp"], "[00:05]")

    def test_requires_exact_timestamp_mark(self):
        evidence = [{"timestamp": "[00:05]", "modality": "audio", "finding": "Paso"}]
        with self.assertRaises(WorkflowError):
            _check_evidence(evidence, "[01:00:05] Paso uno", None)


class ConfigFieldTests(unittest.TestCase):
    def write(self, folder, **extra):
        path = Path(folder) / "config.json"
        path.write_text(json.dumps({"inbox_dir": folder, **extra}), encoding="utf-8")
        return path

    def test_new_fields_are_validated(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(load_config(self.write(temp, model_backend="claude")).model_backend, "claude")
            for bad in ({"model_backend": "gpt"}, {"model_cache": "yes"}, {"poll_seconds": True},
                        {"visual_max_frames": 200}):
                with self.subTest(bad=bad), self.assertRaises(WorkflowError):
                    load_config(self.write(temp, **bad))


class BackendTests(unittest.TestCase):
    def test_extract_json_object(self):
        self.assertEqual(backends.extract_json_object('Hola ```json\n{"a": 1}\n``` fin'), '{"a": 1}')
        self.assertEqual(backends.extract_json_object('texto {"a": {"b": 2}} más'), '{"a": {"b": 2}}')
        with self.assertRaises(ValueError):
            backends.extract_json_object("sin json")

    def test_unknown_backend(self):
        with self.assertRaises(ValueError):
            backends.get_backend("otro")

    def test_claude_backend_parses_print_mode_envelope(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            schema = folder / "schema.json"
            schema.write_text('{"type": "object"}', encoding="utf-8")
            image = folder / "frame.png"
            image.write_bytes(b"png")
            calls = []

            def runner(command, **kwargs):
                calls.append((command, kwargs))
                return json.dumps({"is_error": False, "result": 'Listo: {"status": "ok"}'})

            raw = backends.ClaudeCodeBackend().complete_json(
                prompt="P", schema_path=schema, output_file=folder / "out.json", workdir=folder,
                image_paths=[image], search=False, runner=runner)
            self.assertEqual(json.loads(raw), {"status": "ok"})
            command, kwargs = calls[0]
            self.assertEqual(command[:4], ["claude", "-p", "--output-format", "json"])
            self.assertIn("Read", command[command.index("--allowedTools") + 1])
            self.assertNotIn("WebSearch", command[command.index("--allowedTools") + 1])
            self.assertIn("frames/001.png", kwargs["input_text"])
            self.assertTrue((folder / "frames" / "001.png").is_file())

    def test_claude_backend_surfaces_errors(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            schema = folder / "schema.json"
            schema.write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                backends.ClaudeCodeBackend().complete_json(
                    prompt="P", schema_path=schema, output_file=folder / "o.json", workdir=folder,
                    image_paths=[], search=True,
                    runner=lambda *a, **k: json.dumps({"is_error": True, "result": "sin cuota"}))

    def test_model_json_uses_cache_and_records_metrics(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            calls = []

            def fake_run(command, **kwargs):
                calls.append(command)
                Path(command[command.index("--output-last-message") + 1]).write_text(
                    json.dumps({"status": "ok"}), encoding="utf-8")
                return ""

            original = dict(core._ACTIVE)
            self.addCleanup(core._ACTIVE.update, original)
            configure_models(SimpleNamespace(model_backend="codex", model_cache=True))
            with patch.object(core, "MODEL_CACHE_DIR", folder / "cache"), \
                 patch.object(core, "run", side_effect=fake_run):
                def call(payload, **kwargs):
                    return core._model_json("source_map.md", "source_map_schema.json", "a.json", folder,
                                            payload, search=False, **kwargs)
                first = call({"x": 1})
                second = call({"x": 1})
                call({"x": 2})
            self.assertEqual(first, second)
            self.assertEqual(len(calls), 2)
            metrics = [json.loads(line) for line in (folder / "metrics.jsonl").read_text().splitlines()]
            self.assertEqual([m["cached"] for m in metrics], [False, True, False])

    def _cache_env(self, folder, fake_run):
        original = dict(core._ACTIVE)
        self.addCleanup(core._ACTIVE.update, original)
        configure_models(SimpleNamespace(model_backend="codex", model_cache=True))
        return (patch.object(core, "MODEL_CACHE_DIR", folder / "cache"),
                patch.object(core, "run", side_effect=fake_run))

    @staticmethod
    def _answer(command, **_kwargs):
        Path(command[command.index("--output-last-message") + 1]).write_text('{"ok": 1}', encoding="utf-8")
        return ""

    def test_web_search_stages_are_never_cached(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            cache_dir, runner = self._cache_env(folder, self._answer)
            with cache_dir, runner as run:
                for _ in range(2):
                    core._model_json("create_skill.md", "skill_schema.json", "g.json", folder, {}, search=True)
            self.assertEqual(run.call_count, 2)

    def test_rejected_generation_discards_its_cache_entries(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            cache_dir, runner = self._cache_env(folder, self._answer)
            with cache_dir, runner, self.assertRaises(WorkflowError):
                core.generate("v", {"transcripcion": "[00:01] hola", "duracion_seg": 1}, folder)
            self.assertEqual(list((folder / "cache").glob("*.json")), [])

    def test_permanent_download_errors_are_not_transient(self):
        fake = subprocess.CompletedProcess([], 1, stdout="", stderr="ERROR: Video unavailable. Connection reset")
        with patch.object(core, "_run_process", return_value=fake), self.assertRaises(WorkflowError) as caught:
            core.run(["yt-dlp"])
        self.assertNotIsInstance(caught.exception, TransientError)


if __name__ == "__main__":
    unittest.main()
