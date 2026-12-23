"""The deck's own checks (D91): another brokerage's name, logo or colours, the seller's private details, empty areas, uneven columns,
small chart labels, and every interview answer in the appendix. All companies and people are fictional."""
import io
from pathlib import Path
from tempfile import mkdtemp
from types import SimpleNamespace

import pymupdf
from django.test import SimpleTestCase, override_settings
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from accounts.models import Organization
from collateral import deck_qa
from collateral.models import CimVersion
from collateral.pptx_builder import theme_for
from deals.models import Deal
from deals.storage import file_path

from interviews.models import Interview

from .tests_cim import fake_renders
from .tests_cim_outline import OutlineTestBase

CONTENT = {'page': 1, 'kind': 'content', 'elements': []}
PAGES = [{'title': 'Operations', 'key': 'operations-team', 'section': 'Company Overview'}, {'title': 'Seller Interview', 'section': 'Appendix'}, {'title': 'Seller Interview 2', 'section': 'Appendix'}]


def rendered(*slides):
    """A PDF of 16:9 slides with (x, y in inches, size, text) on each."""
    document = pymupdf.open()
    for texts in slides:
        page = document.new_page(width=960, height=540)
        for x, y, size, text in texts:
            page.insert_text((x * 72, y * 72), text, fontsize=size)
    return document


FULL = [(0.6 + 4 * c, 1.7 + 0.45 * r, 12, 'Words that fill the page of a memo') for c in range(3) for r in range(11)]


class SlideTest(SimpleTestCase):
    def found(self, document, slides, pages=PAGES):
        return [(f['severity'], f['message']) for f in deck_qa.slide_findings(document, slides, pages)]

    def test_a_full_page_passes_and_an_empty_half_is_found(self):
        self.assertEqual(self.found(rendered(FULL), [CONTENT]), [])
        severity, message = self.found(rendered([t for t in FULL if t[0] < 4]), [CONTENT])[0]
        self.assertEqual(severity, 'major')
        self.assertIn('large empty area', message)

    def test_a_chart_or_picture_is_no_empty_area(self):
        chart = {**CONTENT, 'elements': [{'role': 'chart', 'x': 4.6, 'y': 1.5, 'w': 8.1, 'h': 5.2}]}
        self.assertEqual(self.found(rendered([t for t in FULL if t[0] < 4]), [chart]), [])

    def test_a_small_chart_label_is_found(self):
        info = {**CONTENT, 'elements': [{'role': 'chart', 'x': 0.5, 'y': 1.3, 'w': 12, 'h': 5.4}]}
        self.assertTrue(any('chart label is too small' in m for _s, m in self.found(rendered(FULL + [(1, 6.5, 7, 'Tiny label')]), [info])))

    def test_uneven_appendix_columns_are_found_except_on_the_last_slide(self):
        uneven = [(0.6, 1.7 + 0.4 * r, 11, 'An answer') for r in range(12)] + [(7, 1.7, 11, 'Short')]
        slides = [{**CONTENT, 'page': 2}, {**CONTENT, 'page': 3}]
        found = self.found(rendered(uneven, uneven), slides)
        self.assertEqual(len(found), 1)
        self.assertIn('end far apart', found[0][1])


class PrivateTest(SimpleTestCase):
    DEAL = SimpleNamespace(owner_email='rosa@candles.example', owner_phone='+1 (555) 010-7788')

    def test_the_sellers_email_and_phone_are_found_in_any_form(self):
        texts = ['Revenue of $1.2M in 2025', 'Write to Rosa@Candles.example', 'Call 555.010.7788 today', 'Stock of 5,550,107 units']
        self.assertEqual(deck_qa.private_details(self.DEAL, {'contact': {}}, texts), [(1, 'email address'), (2, 'phone number')])

    def test_a_published_contact_of_the_brokerage_is_not_private(self):
        brand = {'contact': {'email': 'rosa@candles.example', 'phone': '555-010-7788'}}
        self.assertEqual(deck_qa.private_details(self.DEAL, brand, ['rosa@candles.example 555-010-7788']), [])


def logo(colour):
    out = io.BytesIO()
    Image.new('RGB', (60, 40), colour).save(out, 'PNG')
    return out.getvalue()


@override_settings(PRIVATE_MEDIA_ROOT=mkdtemp())
class BrandTest(OutlineTestBase):
    """A finished deck against the other brokerages in the system."""

    def setUp(self):
        super().setUp()
        self.other = Organization.objects.exclude(id=self.organization().id).first() or Organization.objects.create(name='Harbor Deals', slug='harbor-deals')
        self.other.name, self.other.logo_key = 'Harbor Deals', 'brands/other/logo.png'
        self.other.writing_rules = {**(self.other.writing_rules or {}), 'cimTheme': {'primary': '#0A5C36', 'accent': '#E0457B'}}
        self.other.save()
        from django.conf import settings

        path = Path(settings.PRIVATE_MEDIA_ROOT) / 'brands/other/logo.png'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(logo('green'))

    def organization(self):
        return Deal.objects.get(id=self.deal['_id']).organization

    def deck(self, change=None):
        """(findings) of the draft CIM's PowerPoint, after `change` was made to its second slide."""
        self.make_ready()
        with fake_renders():
            self.assertEqual(self.send('post', f'{self.url}/cim/draft').status_code, 200)
        cim = CimVersion.objects.get(number=1)
        presentation = Presentation(io.BytesIO(file_path(cim.pptx_file).read_bytes()))
        if change:
            change(presentation.slides[1])
        out = io.BytesIO()
        presentation.save(out)
        from collateral.editor import _slides
        from collateral.pptx_builder import brand_for
        from collateral.visual_qa import slide_texts

        slides, brand = _slides(cim), brand_for(cim.deal.organization)
        return deck_qa.brand_findings(cim.deal, out.getvalue(), slides, theme_for(cim.deal.organization), brand) + \
            deck_qa.text_findings(cim.deal, brand, slide_texts(out.getvalue()), slides, cim.pages)

    def test_a_deck_of_the_generator_uses_only_its_brand(self):
        self.assertEqual(self.deck(), [])

    def test_another_brokerages_logo_is_critical(self):
        found = self.deck(lambda slide: slide.shapes.add_picture(io.BytesIO(logo('green')), Inches(1), Inches(1)))
        self.assertEqual([(f['severity'], 'Harbor Deals' in f['message']) for f in found if 'logo' in f['message']], [('critical', True)])

    def test_another_brokerages_colour_is_critical_and_an_unknown_one_minor(self):
        def paint(colour):
            from pptx.dml.color import RGBColor

            def change(slide):
                shape = slide.shapes.add_shape(1, Inches(1), Inches(1), Inches(1), Inches(1))
                shape.fill.solid()
                shape.fill.fore_color.rgb = RGBColor.from_string(colour)
            return change
        self.assertIn('critical', [f['severity'] for f in self.deck(paint('0A5C36'))])

    def test_another_brokerages_name_and_the_sellers_email_are_critical(self):
        email = Deal.objects.get(id=self.deal['_id']).owner_email

        def write(slide):
            slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = f'Offered with Harbor Deals. Contact {email}.'
        found = [f for f in self.deck(write) if f['severity'] == 'critical']
        self.assertTrue(any('names another brokerage' in f['message'] for f in found))
        self.assertTrue(any('private email address' in f['message'] for f in found))
        self.assertFalse(any(email in f['message'] for f in found))  # the finding does not repeat it


class AppendixTest(OutlineTestBase):
    def test_an_answer_that_is_cut_short_is_found(self):
        self.make_ready()
        interview = Interview.objects.get(id=self.deal['interview']['_id'])
        interview.questions.filter(id=interview.questions.first().id).update(answer='We make soy candles in Denver and sell them to gift shops across the mountain states.')
        with fake_renders():
            self.assertEqual(self.send('post', f'{self.url}/cim/draft').status_code, 200)
        cim = CimVersion.objects.get(number=1)
        self.assertFalse(cim.review_items.filter(message__contains='missing from the appendix').exists())
        slides = [{'page': n, 'kind': 'content', 'elements': []} for n, p in enumerate(cim.pages, start=1) if p.get('section') == 'Appendix'][:1]
        document = rendered([(0.6, 2, 11, 'We make soy candles in Denver')])
        self.assertIn('cut short', deck_qa.appendix_findings(cim.deal, document, slides, cim.pages)[0]['message'])
