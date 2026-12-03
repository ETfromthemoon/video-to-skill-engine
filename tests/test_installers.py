import re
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


class PowerShellNativeArgumentTests(unittest.TestCase):
    def test_inline_python_has_no_double_quotes(self):
        """Windows PowerShell 5.1 strips double quotes from native arguments, so
        python -c 'print("x")' arrives as print(x) and fails. This silently broke Python
        detection and the free-disk check in setup.ps1."""
        inline = re.compile(r"-c'?,?\s*'([^']*)'")
        for script in [ROOT / "setup.ps1", *sorted((ROOT / "scripts").glob("*.ps1"))]:
            for code in inline.findall(script.read_text(encoding="utf-8-sig")):
                with self.subTest(script=script.name, code=code[:40]):
                    self.assertNotIn('"', code)


if __name__ == "__main__":
    unittest.main()
