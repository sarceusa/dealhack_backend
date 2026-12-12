"""The block kinds are defined twice (Python and the React client): they must say the same thing."""
import re
import unittest
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from . import blocks

CLIENT_FILE = Path(settings.BASE_DIR).parent / 'legacy_react_client' / 'src' / 'lib' / 'blockKinds.js'


@unittest.skipUnless(CLIENT_FILE.is_file(), 'the React client is not in this checkout')
class BlockKindsMirrorTest(SimpleTestCase):
    def client_list(self, name):
        match = re.search(rf'export const {name} = \[([^\]]*)\]', CLIENT_FILE.read_text(encoding='utf-8'))
        self.assertIsNotNone(match, f'{name} not found in {CLIENT_FILE.name}')
        return tuple(re.findall(r"'([a-z]+)'", match.group(1)))

    def test_the_client_lists_the_same_kinds(self):
        for name in ('BLOCK_KINDS', 'ANSWERABLE_KINDS', 'TABULAR_KINDS', 'CAPTION_OPTIONAL_KINDS'):
            with self.subTest(name):
                self.assertEqual(self.client_list(name), getattr(blocks, name))
