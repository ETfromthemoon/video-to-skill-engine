import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class PowerShellEncodingTests(unittest.TestCase):
    def test_windows_scripts_have_utf8_bom(self):
        """Windows PowerShell 5.1 reads BOM-less scripts as ANSI: "Bóveda" becomes "BÃ³veda",
        which corrupts messages and even the desktop shortcut name."""
        for script in [ROOT / "setup.ps1", *sorted((ROOT / "scripts").glob("*.ps1"))]:
            with self.subTest(script=script.name):
                self.assertTrue(script.read_bytes().startswith(b"\xef\xbb\xbf"), f"{script.name} sin BOM UTF-8")


if __name__ == "__main__":
    unittest.main()
