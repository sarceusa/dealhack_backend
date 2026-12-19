"""Long CIM page titles (an appendix page's "(continued)" parts) shrink to fit their box instead of becoming a Major
"potential text overflow" finding the Principal Editor cannot fix."""
from django.test import SimpleTestCase

from collateral.pptx_builder import _heading, _text_height


def title_box(elements):
    return next(e for e in elements if e['name'].endswith(' title'))


class CimTitleFitTest(SimpleTestCase):
    def test_a_long_continued_title_shrinks_until_it_fits(self):
        title = 'Seller Interview — Additional Information About Operations and Staff (continued)'
        box = title_box(_heading('page 16 part 2', {'section': 'Appendix'}, title))
        self.assertLess(box['size'], 26)
        self.assertGreaterEqual(box['size'], 20)
        self.assertLessEqual(_text_height(box['text'], box['w'], box['size'], box.get('spacing', 1.2)), box['h'] + 0.05)

    def test_a_short_title_keeps_the_house_size(self):
        self.assertEqual(title_box(_heading('page 2', {'section': 'Company'}, 'Business Overview'))['size'], 26)
        self.assertEqual(title_box(_heading('page 2', None, 'Business Overview'))['size'], 26)
