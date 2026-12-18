import unittest


class LockContractTests(unittest.TestCase):
    def test_editorial_vector(self):
        from reel_skill_factory.plugins import canonical_json_sha256

        # El repo editorial comparte este vector. Ambos deben cambiar a la vez.
        lock = {"plugin": "crececonia-diseno", "version": "1.0.0",
                "members": [{"slug": "rediseño-tarjetas", "item_id": "AbC_12-xyZ9",
                             "sha256": "0" * 64, "merge_item_ids": []}], "título": "Diseño «web»"}
        self.assertEqual(canonical_json_sha256(lock),
                         "21e12c369d70338bf80542bafe22f66c66c51b9e8b5adf6cf63416919f27e108")
