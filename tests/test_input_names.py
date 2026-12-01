import os
import tempfile
import time
import unittest
from pathlib import Path

from reel_skill_factory.inputs import read_inbox_item, rename_input


class InputNameTests(unittest.TestCase):
    def test_rename_preserves_video_identity_extension_and_content(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / 'VID_001.mp4'
            source.write_bytes(b'original video')
            os.utime(source, (time.time() - 60,) * 2)
            before = read_inbox_item(source)
            target = rename_input(source, 'Formulario: errores / y confirmación?', before.item_id)
            self.assertTrue(target.name.startswith('Formulario errores y confirmación - '))
            self.assertEqual(target.suffix, '.mp4')
            self.assertEqual(target.read_bytes(), b'original video')
            self.assertFalse(source.exists())
            self.assertEqual(read_inbox_item(target).item_id, before.item_id)
            self.assertEqual(rename_input(target, 'Formulario: errores / y confirmación?', before.item_id), target)

    def test_existing_destination_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / 'old.mov'
            source.write_bytes(b'one')
            target = rename_input(source, 'Nombre', 'id')
            source.write_bytes(b'two')
            self.assertEqual(rename_input(source, 'Nombre', 'id'), source)
            self.assertEqual(target.read_bytes(), b'one')
            self.assertEqual(source.read_bytes(), b'two')

    def test_reel_link_keeps_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / 'link.txt'
            source.write_text('https://www.instagram.com/reel/ABC123/')
            os.utime(source, (time.time() - 60,) * 2)
            before = read_inbox_item(source)
            target = rename_input(source, 'Mejorar jerarquía', before.item_id)
            self.assertEqual(target.suffix, '.txt')
            self.assertEqual(read_inbox_item(target).item_id, before.item_id)
