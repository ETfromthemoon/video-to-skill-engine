import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]+\])?==([^\s;\\#]+)$")


def read_pins(path):
    pins = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        requirement = line.split("#", 1)[0].strip().removesuffix("\\").strip()
        match = PIN.fullmatch(requirement)
        if match:
            name, version = match.groups()
            name = re.sub(r"[-_.]+", "-", name).lower()
            pins.setdefault(name, []).append(version)
    return pins


class DependencyPinsTests(unittest.TestCase):
    def test_direct_pins_match_lock(self):
        requirements = read_pins(ROOT / "requirements.txt")
        locked = read_pins(ROOT / "requirements.lock")
        self.assertTrue(requirements, "No se encontraron dependencias fijadas")
        for name, versions in requirements.items():
            with self.subTest(package=name):
                self.assertEqual(len(versions), 1, f"Pin directo duplicado: {name}")
                self.assertEqual(locked.get(name), versions, f"Pin desalineado: {name}")


if __name__ == "__main__":
    unittest.main()
