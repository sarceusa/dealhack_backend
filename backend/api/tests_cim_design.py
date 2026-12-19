"""The CIM's investment-bank look (D79): one background colour per brand with text that reads on it, small-caps serif
headings, justified body text, a full-bleed cover photo under a brand-coloured panel, numbered highlight cards, the
Executive Summary's company snapshot beside its text, and research sources under the page."""
import io
from types import SimpleNamespace

from django.test import SimpleTestCase
from PIL import Image
from pptx import Presentation
from pptx.enum.text import PP_ALIGN
from pptx.util import Emu

from collateral.pptx_builder import WIDTH, HEIGHT, build_pptx, contrast, layout_findings, plan_pages, theme_for

DARK = {'background': '#141414', 'accent': '#C9A24A'}


def organization(theme=None):
    return SimpleNamespace(name='Website Closers', listing_rules={}, writing_rules={'cimTheme': theme or {}}, logo_key='')


def deal(theme=None):
    return SimpleNamespace(company_name='Harbor Lane Candles', organization=organization(theme), code='WC-0099')


BRAND = {'name': 'Website Closers', 'notice': 'Confidential.', 'about': 'A brokerage.', 'logo': None, 'logoSize': None}
TEXT_PAGE = {'key': 'business-overview', 'title': 'Business Overview', 'section': 'Company Overview', 'layout': 'text',
             'headline': 'Hand-poured candles sold online since 2016',
             'body': 'Harbor Lane Candles makes soy candles in a leased workshop and sells them through its own store.'}


def jpeg(width=1600, height=900):
    buffer = io.BytesIO()
    Image.new('RGB', (width, height), (90, 70, 40)).save(buffer, 'JPEG')
    return buffer.getvalue()


def slides_of(data):
    return list(Presentation(io.BytesIO(data)).slides)


def runs(slide):
    return [run for shape in slide.shapes if shape.has_text_frame for p in shape.text_frame.paragraphs for run in p.runs]


class ThemeTest(SimpleTestCase):
    def test_the_default_brand_is_white_with_navy_headings(self):
        theme = theme_for(organization())
        self.assertEqual((theme['background'], theme['heading'], theme['dark']), ('FFFFFF', '142B4C', False))

    def test_a_dark_brand_gets_light_text_and_accent_headings(self):
        theme = theme_for(organization(DARK))
        self.assertEqual((theme['background'], theme['dark'], theme['heading']), ('141414', True, 'C9A24A'))
        self.assertGreaterEqual(contrast(theme['text'], theme['background']), 7)
        self.assertGreaterEqual(contrast(theme['muted'], theme['background']), 4.5)
        self.assertNotEqual(theme['panel'], theme['background'])

    def test_a_text_colour_that_does_not_read_on_the_background_is_replaced(self):
        theme = theme_for(organization({**DARK, 'text': '#1D2433'}))
        self.assertGreaterEqual(contrast(theme['text'], theme['background']), 7)


class DesignTest(SimpleTestCase):
    def build(self, pages, theme=None, images=None):
        return build_pptx(deal(theme), pages, images=images, theme=theme_for(organization(theme)), brand=BRAND)

    def test_every_content_slide_has_the_brand_background_small_caps_headings_and_justified_text(self):
        data, plan = self.build([TEXT_PAGE], DARK)
        for slide, spec in zip(slides_of(data), plan):
            if spec['kind'] == 'cover':
                continue
            self.assertEqual(str(slide.background.fill.fore_color.rgb), '141414', spec['kind'])
        page = slides_of(data)[[s['page'] for s in plan].index(1)]
        title = next(r for r in runs(page) if r.text == 'Business Overview')
        self.assertEqual(title.font._rPr.get('cap'), 'small')
        body = next(p for s in page.shapes if s.has_text_frame for p in s.text_frame.paragraphs
                    if p.text.startswith('Harbor Lane Candles makes'))
        self.assertEqual(body.alignment, PP_ALIGN.JUSTIFY)

    def test_the_cover_photo_fills_the_slide_under_a_brand_panel(self):
        data, plan = self.build([TEXT_PAGE], DARK, images={'cover': jpeg(), 'pages': {}})
        cover = slides_of(data)[0]
        picture = next(s for s in cover.shapes if s.shape_type == 13)
        self.assertEqual((picture.left, picture.top), (0, 0))
        self.assertAlmostEqual(Emu(picture.width).inches, WIDTH, places=2)
        self.assertAlmostEqual(Emu(picture.height).inches, HEIGHT, places=2)
        panel_xml = [s._element.xml for s in cover.shapes if s.shape_type != 13 and 'a:alpha' in s._element.xml]
        self.assertTrue(panel_xml, 'a see-through brand panel over the photo')
        self.assertIn('Harbor Lane Candles', [r.text for r in runs(cover)])

    def test_highlights_are_numbered_cards(self):
        points = [{'title': f'Point {n}', 'text': f'Support for point {n} with one fact.'} for n in range(1, 6)]
        page = {'key': 'investment-highlights', 'title': 'Key Investment Highlights', 'section': 'Executive Summary',
                'layout': 'text', 'headline': 'Five reasons to own the business', 'body': '', 'points': points}
        data, plan = self.build([page])
        texts = [r.text for r in runs(slides_of(data)[[s['page'] for s in plan].index(1)])]
        for n in range(1, 6):
            self.assertIn(f'{n:02d}', texts)
            self.assertIn(f'Point {n}', texts)
        self.assertEqual(layout_findings(plan), [])

    def test_the_executive_summary_shows_its_snapshot_beside_the_text(self):
        page = {'key': 'executive-summary', 'title': 'Executive Summary', 'section': 'Executive Summary', 'layout': 'text',
                'headline': 'An established online candle brand', 'body': 'Website Closers presents Harbor Lane Candles.',
                'snapshot': [['Founded', '2016'], ['Headquarters', 'Portland, Oregon'], ['Revenue (2025)', '$1.2M']]}
        data, plan = self.build([page])
        slide_plan = plan[[s['page'] for s in plan].index(1)]
        body = next(e for e in slide_plan['elements'] if e['name'].endswith(' body'))
        table = next(e for e in slide_plan['elements'] if e['role'] == 'table')
        self.assertGreater(table['x'], body['x'] + body['w'])
        self.assertEqual(table['rows'], [['Founded', '2016'], ['Headquarters', 'Portland, Oregon'], ['Revenue (2025)', '$1.2M']])
        self.assertEqual(layout_findings(plan), [])

    def test_research_sources_are_footnoted_on_their_page(self):
        page = {**TEXT_PAGE, 'sources_note': 'Sources: ibisworld.com; census.gov'}
        data, plan = self.build([page])
        texts = [r.text for r in runs(slides_of(data)[[s['page'] for s in plan].index(1)])]
        self.assertIn('Sources: ibisworld.com; census.gov', texts)
        self.assertEqual(layout_findings(plan), [])

    def test_short_page_text_is_set_larger_so_the_page_does_not_look_empty(self):
        plan = plan_pages(deal(), [{**TEXT_PAGE, 'headline': ''}], brand=BRAND)
        body = next(e for s in plan for e in s['elements'] if e['name'].endswith(' body') and s.get('page') == 1)
        self.assertEqual(body['size'], 16)

    def test_a_paragraph_with_a_web_address_is_not_justified(self):
        page = {**TEXT_PAGE, 'body': 'Website Closers presents Harbor Lane Candles (harborlanecandles.example.com), a maker.\n\nSecond paragraph of plain words.'}
        data, plan = self.build([page])
        slide = slides_of(data)[[s['page'] for s in plan].index(1)]
        paragraphs = {p.text: p.alignment for s in slide.shapes if s.has_text_frame for p in s.text_frame.paragraphs}
        self.assertNotEqual(paragraphs['Website Closers presents Harbor Lane Candles (harborlanecandles.example.com), a maker.'],
                            PP_ALIGN.JUSTIFY)
        self.assertEqual(paragraphs['Second paragraph of plain words.'], PP_ALIGN.JUSTIFY)

    def test_plan_without_pictures_still_has_no_layout_findings(self):
        plan = plan_pages(deal(), [TEXT_PAGE], brand=BRAND)
        self.assertEqual(layout_findings(plan), [])
