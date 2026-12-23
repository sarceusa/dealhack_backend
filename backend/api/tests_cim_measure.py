"""Text is measured with the slides' real font (D88), so a layout knows whether its text fits."""
from django.test import SimpleTestCase

from collateral.measure import _face, line_count, text_width, use_font


class MeasureTest(SimpleTestCase):
    def tearDown(self):
        use_font('Calibri')

    def test_a_font_is_found_and_widths_differ_by_character_and_font(self):
        self.assertIsNotNone(_face('Calibri'))
        self.assertGreater(text_width('WWWW', 12), text_width('iiii', 12) * 3)
        calibri = text_width('Recurring revenue', 12)
        use_font('Arial')
        self.assertGreater(text_width('Recurring revenue', 12), calibri)

    def test_lines_break_at_words_and_long_addresses_inside(self):
        self.assertEqual(line_count('one two three', 10, 12), 1)
        self.assertEqual(line_count('one\ntwo', 10, 12), 2)
        self.assertEqual(line_count('word ' * 40, text_width('word ' * 10, 12), 12), 4)
        self.assertGreaterEqual(line_count('https://' + 'a' * 120, 2, 12), 3)
