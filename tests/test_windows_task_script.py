from pathlib import Path
import unittest


class WindowsTaskScriptTests(unittest.TestCase):
    def test_server_detection_uses_health_and_preserves_launch(self):
        script = (Path(__file__).resolve().parents[1] / "scripts" / "run-windows-task.ps1").read_text(
            encoding="utf-8")
        self.assertIn("http://127.0.0.1:8766/health", script)
        self.assertIn("Invoke-WebRequest -UseBasicParsing -TimeoutSec 3", script)
        self.assertIn("reel-skill-factory-vault", script)
        self.assertNotIn("Get-NetTCPConnection", script)
        self.assertIn("-m reel_skill_factory vault --serve", script)
