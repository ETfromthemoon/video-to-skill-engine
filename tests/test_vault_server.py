import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from reel_skill_factory import vault_server, worker


class VaultServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        inbox = root / "inbox"
        inbox.mkdir()
        state_dir = root / ".local-state"
        self.config_path = root / "config.json"
        self.config_path.write_text(json.dumps({"inbox_dir": str(inbox),
                                                "library_dir": str(root / "library")}), encoding="utf-8")
        for module in (worker, vault_server):
            for name, value in (("STATE_DIR", state_dir), ("JOBS_DIR", state_dir / "jobs")):
                if hasattr(module, name):
                    patcher = patch.object(module, name, value)
                    patcher.start()
                    self.addCleanup(patcher.stop)
        for name, value in (("STATE_PATH", state_dir / "results.sqlite3"),
                            ("LEGACY_STATE_PATH", state_dir / "results.json")):
            patcher = patch.object(worker, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        lock_patch = patch.object(vault_server, "worker_lock", self._no_lock)
        lock_patch.start()
        self.addCleanup(lock_patch.stop)
        self.server, self.app = vault_server.make_server(self.config_path, port=0)
        self.port = self.app.port
        self.host = f"127.0.0.1:{self.port}"
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    @staticmethod
    @contextmanager
    def _no_lock(**_kwargs):
        yield True

    def request(self, method, path, *, host=None, origin=None, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Host": host or self.host}
        if origin:
            headers["Origin"] = origin
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        response.read()
        connection.close()
        return response

    def post(self, **fields):
        data = {"token": self.app.token, "item_id": "ABC123", **fields}
        return self.request("POST", "/action", origin=f"http://{self.host}", body=urlencode(data))

    def wait_idle(self, item_id="ABC123"):
        for _ in range(100):
            if item_id not in self.app.activity.busy:
                return
            time.sleep(0.02)
        self.fail("la acción no terminó")

    def test_get_rejects_foreign_host_header(self):
        self.assertEqual(self.request("GET", "/").status, 200)
        self.assertEqual(self.request("GET", "/", host=f"localhost:{self.port}").status, 200)
        for path in ("/", "/health", "/frame/ABC123", "/demo/ABC123", "/motion/ABC123/0"):
            with self.subTest(path=path):
                self.assertEqual(self.request("GET", path, host=f"attacker.test:{self.port}").status, 403)

    def test_second_server_cannot_bind_same_port(self):
        with self.assertRaises(OSError):
            second, _ = vault_server.make_server(self.config_path, port=self.port)
            second.server_close()

    def test_health_returns_identity_without_rendering_vault(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(connection.close)
        with patch.object(vault_server, "render_vault") as render, \
             patch.object(vault_server, "load_state") as load:
            connection.request("GET", "/health")
            response = connection.getresponse()
            body = response.read()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.getheader("Content-Type"), "application/json")
            self.assertEqual(json.loads(body), {
                "app": "reel-skill-factory-vault", "pid": os.getpid(), "port": self.port,
            })
            render.assert_not_called()
            load.assert_not_called()

    def test_page_sends_security_headers(self):
        response = self.request("GET", "/")
        self.assertEqual(response.getheader("X-Content-Type-Options"), "nosniff")
        self.assertIn("frame-ancestors 'none'", response.getheader("Content-Security-Policy"))
        self.assertEqual(response.getheader("Cache-Control"), "no-store")

    def test_post_requires_same_origin_and_token(self):
        body = urlencode({"token": self.app.token, "item_id": "ABC123", "action": "demo"})
        self.assertEqual(self.request("POST", "/action", body=body).status, 403)
        self.assertEqual(self.request("POST", "/action", origin="http://attacker.test", body=body).status, 403)
        self.assertEqual(self.post(action="demo", token="wrong").status, 403)
        self.assertEqual(self.post(action="unknown").status, 403)
        self.assertEqual(self.post(action="demo", item_id="../etc").status, 403)

    def test_post_validates_fields(self):
        self.assertEqual(self.post(action="activate", skill_name="Bad Name").status, 400)
        self.assertEqual(self.post(action="correct", feedback="corto").status, 400)

    def test_repair_requires_token_origin_and_runs_with_project_context(self):
        self.assertEqual(self.post(action="repair", token="wrong").status, 403)
        worker.save_state({"ABC123": {"status": "failed", "error": "network failure"}})
        with patch.object(vault_server, "run_repair", return_value="Informe listo") as repair:
            self.assertEqual(self.post(action="repair").status, 303)
            self.wait_idle()
        self.assertEqual(repair.call_args.args[0], vault_server.ROOT)
        self.assertEqual(repair.call_args.args[3]["record"]["error"], "network failure")
        self.assertIn("Informe listo", self.app.activity.texts()["ABC123"])

    def test_config_and_state_errors_keep_repair_panel_accessible(self):
        self.app.config = None
        self.app.config_error = "Config no disponible"
        with patch.object(vault_server, "load_state", side_effect=worker.WorkflowError("DB rota")):
            self.assertEqual(self.request("GET", "/").status, 200)
            with patch.object(vault_server, "run_repair", return_value="Diagnóstico") as repair:
                self.assertEqual(self.post(action="repair", item_id="_workflow").status, 303)
                self.wait_idle("_workflow")
                self.assertEqual(repair.call_args.args[3]["workflow_error"], "DB rota")

    def test_activate_only_accepts_gaps_when_checkbox_is_sent(self):
        with patch.object(vault_server, "activate", return_value=[Path("x")]) as activate:
            self.assertEqual(self.post(action="activate", skill_name="mi-skill").status, 303)
            self.wait_idle()
            self.assertFalse(activate.call_args.kwargs["accept_gaps"])
            self.assertEqual(self.post(action="activate", skill_name="mi-skill", accept_gaps="1").status, 303)
            self.wait_idle()
            self.assertTrue(activate.call_args.kwargs["accept_gaps"])

    def test_actions_run_under_worker_lock(self):
        entered = []

        @contextmanager
        def tracking_lock(**_kwargs):
            entered.append(True)
            yield True

        with patch.object(vault_server, "worker_lock", tracking_lock), \
             patch.object(vault_server, "rename_installed", return_value=[Path("x")]):
            self.post(action="rename", skill_name="otro-nombre")
            self.wait_idle()
        self.assertEqual(entered, [True])

    def test_lifecycle_actions_require_origin_and_token(self):
        for action in ("discard", "archive", "restore", "uninstall", "reinstall"):
            with self.subTest(action=action):
                body = urlencode({"token": self.app.token, "item_id": "ABC123", "action": action})
                self.assertEqual(self.request("POST", "/action", body=body).status, 403)
                self.assertEqual(self.post(action=action, token="wrong").status, 403)

    def test_lifecycle_actions_run_under_worker_lock(self):
        entered = []

        @contextmanager
        def tracking_lock(**_kwargs):
            entered.append(True)
            yield True

        with patch.object(vault_server, "worker_lock", tracking_lock), \
             patch.object(vault_server.transitions, "discard", return_value="discarded") as discard, \
             patch.object(vault_server.transitions, "uninstall", return_value=[]) as uninstall, \
             patch.object(vault_server.transitions, "reinstall", return_value=[Path("x")]):
            self.assertEqual(self.post(action="discard").status, 303)
            self.wait_idle()
            self.assertIn("descartada", self.app.activity.texts()["ABC123"])
            self.post(action="uninstall", force="1")
            self.wait_idle()
            self.post(action="reinstall")
            self.wait_idle()
        discard.assert_called_once_with("ABC123")
        self.assertTrue(uninstall.call_args.kwargs["force"])
        self.assertEqual(entered, [True, True, True])

    def test_plugin_actions_require_host_origin_and_csrf(self):
        for action in ("plugin-approve", "plugin-reject-merge", "plugin-move"):
            with self.subTest(action=action):
                fields = {"token": self.app.token, "item_id": "ABC123", "action": action,
                          "plugin_id": "crececonia-diseno", "sha256": "a" * 64, "category": "bandeja"}
                body = urlencode(fields)
                self.assertEqual(self.request("POST", "/action", body=body).status, 403)
                self.assertEqual(self.request("POST", "/action", origin="http://attacker.test", body=body).status, 403)
                self.assertEqual(self.request("POST", "/action", host="attacker.test",
                                               origin="http://attacker.test", body=body).status, 403)
                self.assertEqual(self.post(**{**fields, "token": "wrong"}).status, 403)

    def test_plugin_actions_validate_fields_before_dispatch(self):
        for fields in ({"action": "plugin-approve", "plugin_id": "crececonia-diseno", "sha256": "wrong"},
                       {"action": "plugin-approve", "plugin_id": "../other", "sha256": "a" * 64},
                       {"action": "plugin-approve", "plugin_id": "bandeja", "sha256": "a" * 64},
                       {"action": "plugin-reject-merge", "plugin_id": "unknown"},
                       {"action": "plugin-move", "category": "unknown"}):
            with self.subTest(fields=fields):
                self.assertEqual(self.post(**fields).status, 400)

    def test_plugin_actions_use_worker_lock_and_forward_cas_move_and_discard(self):
        entered = []

        @contextmanager
        def tracking_lock(**_kwargs):
            entered.append(True)
            yield True

        with patch.object(vault_server, "worker_lock", tracking_lock), \
             patch.object(vault_server, "plugins", create=True) as plugins, \
             patch.object(vault_server.transitions, "discard", return_value="discarded") as discard:
            self.assertEqual(self.post(action="plugin-approve", item_id="crececonia-diseno",
                                       plugin_id="crececonia-diseno", sha256="a" * 64).status, 303)
            self.wait_idle("crececonia-diseno")
            plugins.approve.assert_called_once_with(self.app.config, "crececonia-diseno", "a" * 64)
            self.assertEqual(self.post(action="plugin-reject-merge", plugin_id="crececonia-diseno").status, 303)
            self.wait_idle()
            plugins.reject_merge.assert_called_once_with(self.app.config, "crececonia-diseno", "ABC123")
            self.assertEqual(self.post(action="plugin-move", category="bandeja").status, 303)
            self.wait_idle()
            plugins.move.assert_called_once_with(self.app.config, "ABC123", "bandeja")
            self.assertEqual(self.post(action="discard", plugin_id="crececonia-diseno").status, 303)
            self.wait_idle()
            discard.assert_called_once_with("ABC123")
            plugins.propose.assert_called_once_with(self.app.config, "crececonia-diseno")
        self.assertEqual(entered, [True, True, True, True])

    def test_correction_forwards_intent_and_rejects_oversized_intent(self):
        self.assertEqual(self.post(action="correct", feedback="Falta el paso visual", intent="x" * 501).status, 400)
        with patch("reel_skill_factory.worker.process_inbox", return_value=(1, 0)) as process:
            self.assertEqual(self.post(action="correct", feedback="Falta el paso visual",
                                       intent=" Rediseñar paneles ").status, 303)
            self.wait_idle()
            self.assertEqual(process.call_args.args[1].task_intent, "Rediseñar paneles")
            self.post(action="correct", feedback="Falta el paso visual", intent="")
            self.wait_idle()
            self.assertIsNone(process.call_args.args[1].task_intent)

    def test_activate_forwards_overwrite_confirmation(self):
        with patch.object(vault_server, "activate", return_value=[Path("x")]) as activate:
            self.post(action="activate", skill_name="mi-skill", overwrite_local="1")
            self.wait_idle()
        self.assertTrue(activate.call_args.kwargs["overwrite_local"])

    def test_rename_message_uses_harness_invocation(self):
        with patch.object(vault_server, "rename_installed", return_value=[Path("x")]), \
             patch.object(vault_server, "presentation", return_value=("/{name}", "Claude Code")):
            self.post(action="rename", skill_name="otro-nombre")
            self.wait_idle()
        message = self.app.activity.texts()["ABC123"]
        self.assertIn("/otro-nombre", message)
        self.assertNotIn("$otro-nombre", message)

    def test_concurrent_action_on_same_item_is_rejected(self):
        release = threading.Event()

        def slow_activate(*_args, **_kwargs):
            release.wait(5)
            return [Path("x")]

        with patch.object(vault_server, "activate", side_effect=slow_activate):
            self.assertEqual(self.post(action="activate", skill_name="mi-skill").status, 303)
            self.assertEqual(self.post(action="activate", skill_name="mi-skill").status, 409)
            release.set()
            self.wait_idle()
        self.assertIn("instalada", self.app.activity.texts()["ABC123"])


    def test_unexpected_exception_releases_busy_item(self):
        with patch.object(vault_server, "activate", side_effect=KeyError("raro")):
            self.assertEqual(self.post(action="activate", skill_name="mi-skill").status, 303)
            self.wait_idle()
        self.assertIn("KeyError", self.app.activity.texts()["ABC123"])
        with patch.object(vault_server, "activate", return_value=[Path("x")]):
            self.assertEqual(self.post(action="activate", skill_name="mi-skill").status, 303)
            self.wait_idle()


class ActivityLogTests(unittest.TestCase):
    def test_log_is_bounded_and_marks_interrupted_runs(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "activity.json"
            log = vault_server.ActivityLog(path)
            with patch.object(vault_server, "MAX_ACTIVITY_ENTRIES", 3):
                for index in range(5):
                    log.start(f"item{index}", "trabajando")
                    log.finish(f"item{index}", "listo")
                log.start("running", "a medias")
            self.assertLessEqual(len(json.loads(path.read_text(encoding="utf-8"))), 3)
            reloaded = vault_server.ActivityLog(path)
            self.assertIn("Interrumpido", reloaded.texts()["running"])
            self.assertTrue(reloaded.start("running", "otra vez"))


if __name__ == "__main__":
    unittest.main()
