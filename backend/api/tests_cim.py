import io
from contextlib import contextmanager
import urllib.error
from unittest import mock, skipUnless

from django.db import DatabaseError, transaction
from django.test import override_settings
from django.utils import timezone

from collateral.models import CimVersion, ReviewItem
from collateral.render import soffice_path
from interviews.models import Interview
from interviews.services import bump

from .tests_financials import GOOD
from .testing import ApiTestBase

PAGES = [{'title': 'Investment Highlights', 'body': 'Recurring revenue and loyal customers.'},
         {'title': 'Financial Overview', 'body': 'Revenue grew 20% to $1.2M in 2025.'}]


def fake_pdf(pages):
    import pymupdf

    document = pymupdf.open()
    for _ in range(pages):
        document.new_page()
    return document.tobytes()


EMU_PER_POINT = 12700
FIT_SIZES = (10, 8, 6, 4, 3, 2, 1.5, 1)


def chart_words(chart):
    """A chart's categories and its values as the slides write amounts ($1.2M, $350K)."""
    from collateral.financial_pages import money

    plot = chart.plots[0]
    values = [v for series in plot.series for v in series.values if v is not None]
    return ' '.join([str(c) for c in plot.categories] + [money(v, 'USD', compact=True) for v in values])


def fake_render(pptx_bytes, timeout=300):
    """Stand-in for LibreOffice: a PDF with one 16:9 page per slide of the PowerPoint. Each text frame's whole text is
    drawn inside the frame (smaller until it fits), and the fonts are named Carlito, as the server renders Calibri, so
    the Principal Editor's rendered-page checks pass on a well-built deck and a test never has to know how many slides
    a CIM has."""
    import pymupdf
    from pptx import Presentation

    deck = Presentation(io.BytesIO(pptx_bytes))
    document = pymupdf.open()
    for slide in deck.slides:
        page = document.new_page(width=960, height=540)
        for shape in slide.shapes:
            if getattr(shape, 'has_table', False) and shape.has_table:  # every cell's words, small, inside the table
                left, top = shape.left / EMU_PER_POINT, shape.top / EMU_PER_POINT
                rect = pymupdf.Rect(left, top, left + shape.width / EMU_PER_POINT, top + shape.height / EMU_PER_POINT)
                words = ' '.join(cell.text_frame.text for row in shape.table.rows for cell in row.cells)
                for size in FIT_SIZES:
                    if not words.strip() or page.insert_textbox(rect, words, fontsize=size) >= 0:
                        break
                continue
            if getattr(shape, 'has_chart', False) and shape.has_chart:  # the names and values a real render prints
                left, top = shape.left / EMU_PER_POINT, shape.top / EMU_PER_POINT
                page.insert_textbox(pymupdf.Rect(left, top, left + shape.width / EMU_PER_POINT, top + shape.height / EMU_PER_POINT), chart_words(shape.chart), fontsize=2)
                continue
            if not shape.has_text_frame or not shape.text_frame.text.strip():
                continue
            left, top = shape.left / EMU_PER_POINT, shape.top / EMU_PER_POINT
            rect = pymupdf.Rect(left, top, left + shape.width / EMU_PER_POINT, top + shape.height / EMU_PER_POINT)
            for size in FIT_SIZES:
                if page.insert_textbox(rect, shape.text_frame.text, fontsize=size) >= 0:
                    break
    for number in range(len(document)):
        for xref, *_ in document[number].get_fonts():
            document.xref_set_key(xref, 'BaseFont', '/Carlito')
    return document.tobytes()


@contextmanager
def fake_renders():
    """Patch the PDF render with fake_render. The checks of how a rendered page looks (its type sizes, how full it is,
    its page number) need a real render, so they are off here; api.tests_cim_quality and api.tests_cim_deck_qa test them."""
    with mock.patch('collateral.cim.pptx_to_pdf', side_effect=fake_render) as render, \
            mock.patch('collateral.visual_qa.page_checks', return_value=[]), \
            mock.patch('collateral.deck_qa.slide_findings', return_value=[]):
        yield render


class CimTestBase(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"

    def make_ready(self):
        interview = Interview.objects.get(id=self.deal['interview']['_id'])
        interview.questions.update(answer_state='confirmed', answer='x', confirmed_at=timezone.now())
        bump(interview, status=Interview.Status.SUBMITTED, submitted_at=timezone.now())
        self.approve_financials()

    def approve_financials(self, rows=GOOD, **extra):
        self.upload_statement()
        body = {'financials': rows, 'newerBusiness': True, 'newerBusinessNote': 'Founded 2024; two full years.', **extra}
        self.assertEqual(self.send('patch', f'{self.url}/financials', body).status_code, 200)
        approved = self.send('post', f'{self.url}/financials/approve', {'acknowledgeNewer': True})
        self.assertEqual(approved.status_code, 200, approved.content)
        return approved

    def save_pages(self, pages=PAGES, rendered=True):
        if rendered:
            with fake_renders():
                return self.send('patch', f'{self.url}/cim', {'pages': pages})
        with mock.patch('collateral.render.soffice_path', return_value=None):
            return self.send('patch', f'{self.url}/cim', {'pages': pages})


class CimFlowTest(CimTestBase):
    def test_requires_financials(self):
        self.assertEqual(self.send('patch', f'{self.url}/cim', {'pages': PAGES}).status_code, 409)

    def test_save_render_approve(self):
        self.make_ready()
        response = self.save_pages()
        self.assertEqual(response.status_code, 200, response.content)
        cim = response.json()['deal']['cim']
        self.assertEqual(cim['status'], 'ready')
        self.assertTrue(cim['pptxFileId'] and cim['pdfFileId'])
        self.assertTrue(all(p['renderFileId'] for p in cim['pages']))
        pptx = self.client.get(f"{self.url}/files/{cim['pptxFileId']}")
        self.assertEqual(pptx.status_code, 200)
        self.assertTrue(b''.join(pptx.streaming_content).startswith(b'PK'))

        approved = self.send('post', f'{self.url}/cim/approve')
        self.assertEqual(approved.status_code, 200, approved.content)
        self.assertEqual(approved.json()['deal']['cim']['status'], 'approved')
        self.assertEqual(approved.json()['deal']['stage'], 'listing')
        version = CimVersion.objects.get(status='approved')
        version.template_key = 'tampered'
        with self.assertRaisesMessage(DatabaseError, 'approved versions are locked'), transaction.atomic():
            version.save()

    def test_unrendered_cannot_be_approved(self):
        self.make_ready()
        response = self.save_pages(rendered=False)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['deal']['cim']['render']['status'], 'blocked')
        self.assertIn('LibreOffice', body['notice'])
        refused = self.send('post', f'{self.url}/cim/approve')
        self.assertEqual(refused.status_code, 409)
        self.assertIn('not ready', refused.json()['error'])

    def test_approval_needs_submitted_interview(self):
        self.assertEqual(self.send('patch', f'{self.url}/financials', {'financials': GOOD}).status_code, 200)
        self.assertEqual(self.save_pages().status_code, 200)
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 409)

    def test_critical_finding_blocks(self):
        self.make_ready()
        self.save_pages()
        ReviewItem.objects.create(deal_id=self.deal['_id'], cim=CimVersion.objects.get(status='ready'), kind='finding',
                                  check_type='financial', severity='critical', message='Revenue mismatch')
        refused = self.send('post', f'{self.url}/cim/approve')
        self.assertEqual(refused.status_code, 409)
        self.assertIn('critical', refused.json()['error'])

    def test_layout_findings_recorded(self):
        self.make_ready()
        long_page = [{'title': 'Wall of text', 'body': 'word ' * 2000}]
        cim = self.save_pages(long_page).json()['deal']['cim']
        self.assertTrue(any('does not fit' in f['message'] for f in cim['findings']))

    def test_targeted_revision_creates_new_version(self):
        self.make_ready()
        self.save_pages()
        with fake_renders():
            response = self.send('post', f'{self.url}/cim/revisions', {'instruction': 'On page 2 mention the 2025 margin'})
        self.assertEqual(response.status_code, 200, response.content)
        cim = response.json()['deal']['cim']
        self.assertEqual(cim['number'], 2)
        self.assertIn('Mock revision applied', cim['pages'][1]['body'])
        self.assertEqual(cim['pages'][0]['body'], PAGES[0]['body'])  # untouched page
        self.assertEqual(cim['revisionRequests'][0]['status'], 'fixed')
        self.assertEqual(self.send('post', f'{self.url}/cim/revisions', {'instruction': 'no'}).status_code, 400)

    def test_a_request_about_a_picture_is_accepted_and_planned_by_the_ai(self):
        """D107 (replaces the up-front refusal): a picture request is no longer sent away to Images; the AI's plan decides."""
        from operations.ai import AiCall

        self.make_ready()
        self.save_pages()
        for text in ('Page 1 this image dont fit at this CIM', 'Use a photo of a hospital on the cover'):
            with self.subTest(text=text), fake_renders():
                response = self.send('post', f'{self.url}/cim/revisions', {'instruction': text, 'page': 1})
                self.assertNotEqual(response.status_code, 400, response.content)
                self.assertNotIn('Revisions change the text', response.content.decode())
        self.assertTrue(AiCall.objects.filter(task_type='cim_revision_plan').exists())

    @override_settings(AI_PROVIDERS_ENABLED=['openai'], OPENAI_API_KEY='test-key',
                       OPENAI_API_BASE='https://api.openai.test/v1')
    def test_revision_the_ai_could_not_apply_says_why_without_waiting_inside_the_request(self):
        self.make_ready()
        self.save_pages()

        def rate_limited(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 429, 'busy', {'retry-after': '60'}, io.BytesIO(b'{}'))

        with mock.patch('operations.ai.urllib.request.urlopen', rate_limited), mock.patch('operations.ai.time.sleep') as sleep:
            response = self.send('post', f'{self.url}/cim/revisions', {'instruction': 'On page 2 mention the 2025 margin'})
        sleep.assert_not_called()
        self.assertEqual(response.status_code, 409)  # an error keeps the request in the broker's queue for another try
        self.assertIn('Revision not applied', response.json()['error'])
        self.assertIn('OpenAI is busy', response.json()['error'])
        cim = self.client.get(self.url).json()['deal']['cim']
        self.assertEqual((cim['number'], cim['revisionRequests'][0]['status']), (1, 'rejected'))


class CimRebuildTest(CimTestBase):
    """An approved CIM made out of date by a new financial version is rebuilt from the current inputs."""

    def rebuild(self):
        with fake_renders():
            return self.send('post', f'{self.url}/cim/draft', {'rebuild': True})

    def test_rebuild_clears_stale_approval(self):
        self.make_ready()
        self.save_pages()
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 200)
        changed = [dict(GOOD[0], revenue='1,001,000'), *GOOD[1:]]
        self.assertEqual(self.send('patch', f'{self.url}/financials', {'financials': changed}).status_code, 200)
        self.assertEqual(self.send('post', f'{self.url}/financials/approve', {'acknowledgeNewer': True}).status_code, 200)
        stale = self.client.get(self.url).json()['deal']
        self.assertEqual(stale['validity']['cim']['state'], 'stale')
        response = self.rebuild()
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertIn('rebuilt', body['notice'])
        self.assertEqual(body['deal']['cim']['number'], 2)
        self.assertEqual(body['deal']['cim']['status'], 'ready')
        approved = self.send('post', f'{self.url}/cim/approve')
        self.assertEqual(approved.status_code, 200, approved.content)
        self.assertEqual(approved.json()['deal']['validity']['cim']['state'], 'current')
        latest = CimVersion.objects.order_by('-number').first()
        self.assertTrue(CimVersion.objects.filter(number=1).exists())  # history kept
        self.assertIsNotNone(latest.financial_review.approved_at)

    def test_rebuild_needs_approved_financials(self):
        self.make_ready()
        self.save_pages()
        changed = [dict(GOOD[0], revenue='1,001,000'), *GOOD[1:]]
        self.assertEqual(self.send('patch', f'{self.url}/financials', {'financials': changed}).status_code, 200)
        refused = self.rebuild()
        self.assertEqual(refused.status_code, 409)
        self.assertIn('approved financial review', refused.json()['error'])

    def test_first_draft_needs_readiness(self):
        refused = self.send('post', f'{self.url}/cim/draft')
        self.assertEqual(refused.status_code, 409)
        self.assertIn('Seller Interview is submitted', refused.json()['error'])

    def test_draft_without_rebuild_still_refused(self):
        self.make_ready()
        self.save_pages()
        self.assertEqual(self.send('post', f'{self.url}/cim/draft').status_code, 409)


class CompositionArticleTest(CimTestBase):
    def test_article_before_industry(self):
        from collateral.composition import _article

        self.assertEqual(_article('E-commerce'), 'an')
        self.assertEqual(_article('Manufacturing'), 'a')
        self.assertEqual(_article(''), 'a')


class CimImageTest(CimTestBase):
    """IMG-01/02: supplied images on the cover or a page, with private provenance and size checks."""

    def upload_image(self, name='photo.jpg', size=(1600, 1200)):
        import io

        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image

        buffer = io.BytesIO()
        Image.new('RGB', size, (40, 120, 90)).save(buffer, 'JPEG')
        upload = SimpleUploadedFile(name, buffer.getvalue(), content_type='image/jpeg')
        response = self.client.post(f'{self.url}/files', {'file': upload, 'category': 'image'}, **self.csrf())
        self.assertEqual(response.status_code, 201, response.content)
        return next(f for f in response.json()['deal']['files'] if f['name'] == name)

    def place(self, image, **body):
        return self.send('patch', f"{self.url}/files/{image['_id']}/image", body)

    def test_placement_rules(self):
        self.make_ready()
        self.save_pages()
        small = self.upload_image('small.jpg', (400, 300))
        self.assertEqual(self.place(small, use='cover', source='company_supplied').status_code, 400)
        big = self.upload_image()
        self.assertEqual(self.place(big, use='cover').status_code, 400)  # provenance required
        self.assertEqual(self.place(big, use='page:9', source='licensed').status_code, 400)  # no such page
        ok = self.place(big, use='cover', source='company_supplied', license='Seller photo, permission by email')
        self.assertEqual(ok.status_code, 200, ok.content)
        mine = next(f for f in ok.json()['deal']['files'] if f['_id'] == big['_id'])
        self.assertEqual((mine['cimUse'], mine['source']), ('cover', 'company_supplied'))

    def test_images_in_pptx_and_staleness(self):
        import io

        from pptx import Presentation

        from deals.storage import file_path

        self.make_ready()
        self.save_pages()
        cover, page = self.upload_image('cover.jpg'), self.upload_image('team.jpg', (1200, 1400))
        self.assertEqual(self.place(cover, use='cover', source='company_supplied', license='SECRET-PROVENANCE').status_code, 200)
        self.assertEqual(self.place(page, use='page:2', source='licensed').status_code, 200)
        cim = self.save_pages().json()['deal']['cim']
        self.assertEqual(cim['number'], 2)  # images are part of the inputs: a new version
        version = CimVersion.objects.get(number=2)
        deck = Presentation(io.BytesIO(file_path(version.pptx_file).read_bytes()))
        pictures = [[s for s in slide.shapes if s.shape_type == 13] for slide in deck.slides]
        first, second = (p['slide'] for p in cim['pages'])  # the brand's Important Notice comes after the cover
        self.assertEqual(len(pictures[0]), 1)  # cover
        self.assertEqual(len(pictures[first]), 0)
        self.assertEqual(len(pictures[second]), 1)  # page 2
        text = ' '.join(sh.text_frame.text for slide in deck.slides for sh in slide.shapes if sh.has_text_frame)
        self.assertNotIn('SECRET-PROVENANCE', text)
        approved = self.send('post', f'{self.url}/cim/approve')
        self.assertEqual(approved.status_code, 200, approved.content)
        self.assertEqual(self.place(page, use='').status_code, 200)  # remove an image after approval
        deal = self.client.get(self.url).json()['deal']
        self.assertEqual(deal['validity']['cim']['state'], 'stale')
        self.assertIn('images changed', deal['validity']['cim']['reason'])

    def test_page_previews_are_not_images(self):
        self.make_ready()
        cim = self.save_pages().json()['deal']['cim']
        files = self.client.get(self.url).json()['deal']['files']
        previews = [f for f in files if f['_id'] in {p['renderFileId'] for p in cim['pages']}]
        self.assertTrue(previews)
        self.assertTrue(all(f['category'] == 'cim_page' for f in previews))
        self.assertEqual(self.place(previews[0], use='cover', source='company_supplied').status_code, 400)

    # D94: a picture the deck cannot show is refused when placed, and a placed one it does not draw is reported with the reason.
    TABLE_PAGES = [{'title': 'Investment Highlights', 'body': 'Recurring revenue and loyal customers.'},
                   {'title': 'Growth Opportunities', 'body': '## table\nInitiative | Why it pays\nWholesale | Buyers ask for it\nExport | Demand abroad'}]

    def test_a_picture_too_soft_for_a_page_is_refused_with_the_size_it_needs(self):
        self.make_ready()
        self.save_pages()
        wide = self.upload_image('wide.jpg', (800, 533))  # cropped to the page's tall panel it would print at 71 dpi
        refused = self.place(wide, use='page:2', source='company_supplied')
        self.assertEqual(refused.status_code, 400, refused.content)
        self.assertIn('800x533', refused.json()['error'])
        self.assertIn('570x863', refused.json()['error'])
        self.assertEqual(self.place(self.upload_image('tall.jpg', (1200, 1400)), use='page:2', source='company_supplied').status_code, 200)

    def test_a_placed_picture_the_deck_does_not_draw_says_why(self):
        from collateral.models import ReviewItem

        self.make_ready()
        self.save_pages(self.TABLE_PAGES)
        shown, second, table = self.upload_image('team.jpg', (1200, 1400)), self.upload_image('more.jpg', (1300, 1500)), self.upload_image('plan.jpg')
        for image, use in ((shown, 'page:1'), (second, 'page:1#2'), (table, 'page:2')):
            self.assertEqual(self.place(image, use=use, source='company_supplied').status_code, 200)
        cim = self.save_pages(self.TABLE_PAGES).json()['deal']['cim']
        unshown = cim['unshownPictures']
        self.assertNotIn(shown['_id'], unshown)
        self.assertIn('one picture', unshown[second['_id']])
        self.assertIn('table', unshown[table['_id']])
        self.assertIn('REGENERATE CIM', unshown[table['_id']])
        version = CimVersion.objects.get(number=cim['number'])
        found = ReviewItem.objects.filter(cim=version, message__contains='is not shown').values_list('page_number', 'message')
        self.assertEqual(sorted(n for n, _m in found), [1, 2])
        self.assertTrue(any('plan.jpg is not shown' in m for _n, m in found))

    def test_a_picture_placed_before_the_size_rule_is_reported_too_small(self):
        from deals.models import StoredFile

        self.make_ready()
        self.save_pages()
        small = self.upload_image('small.jpg', (400, 339))
        StoredFile.objects.filter(id=small['_id']).update(cim_use='page:1', source_platform='company_supplied')
        cim = self.save_pages().json()['deal']['cim']
        self.assertIn('too small', cim['unshownPictures'][small['_id']])
        self.assertIn('400x339', cim['unshownPictures'][small['_id']])
        # a version drawn before the reasons were kept: the size alone still says why
        version = CimVersion.objects.get(number=cim['number'])
        version.pages = [{k: v for k, v in page.items() if k != 'unshown'} for page in version.pages]
        version.save(update_fields=['pages'])
        again = self.client.get(self.url).json()['deal']['cim']
        self.assertIn('too small', again['unshownPictures'][small['_id']])

    def test_reasons_stay_when_a_picture_elsewhere_changes(self):
        from deals.models import StoredFile

        self.make_ready()
        self.save_pages(self.TABLE_PAGES)
        small, table = self.upload_image('small.jpg', (400, 339)), self.upload_image('plan.jpg', (1600, 1200))
        StoredFile.objects.filter(id=small['_id']).update(cim_use='page:1', source_platform='company_supplied')
        self.assertEqual(self.place(table, use='page:2', source='company_supplied').status_code, 200)
        self.save_pages(self.TABLE_PAGES)
        cover = self.upload_image('cover.jpg', (1700, 1300))
        self.assertEqual(self.place(cover, use='cover', source='company_supplied').status_code, 200)  # not applied yet
        cim = self.client.get(self.url).json()['deal']['cim']
        self.assertFalse(cim['imagesCurrent'])
        self.assertIn('too small', cim['unshownPictures'][small['_id']])
        self.assertIn('table', cim['unshownPictures'][table['_id']])
        self.assertEqual(cim['pendingPictures'], [cover['_id']])

    def test_a_page_whose_pictures_changed_keeps_only_the_size_reason(self):
        from deals.models import StoredFile

        self.make_ready()
        self.save_pages(self.TABLE_PAGES)
        small, first, second = self.upload_image('small.jpg', (400, 339)), self.upload_image('team.jpg', (1200, 1400)), self.upload_image('more.jpg', (1300, 1500))
        StoredFile.objects.filter(id=small['_id']).update(cim_use='page:2', source_platform='company_supplied')
        for image, use in ((first, 'page:1'), (second, 'page:1#2')):
            self.assertEqual(self.place(image, use=use, source='company_supplied').status_code, 200)
        cim = self.save_pages(self.TABLE_PAGES).json()['deal']['cim']
        self.assertIn('one picture', cim['unshownPictures'][second['_id']])
        self.assertEqual(cim['pendingPictures'], [])
        self.assertEqual(self.place(first, use='').status_code, 200)  # the second picture now leads page 1
        StoredFile.objects.filter(id=small['_id']).update(cim_use='page:1#3')  # and the small one moves there too
        cim = self.client.get(self.url).json()['deal']['cim']
        self.assertNotIn(second['_id'], cim['unshownPictures'])
        self.assertIn('too small', cim['unshownPictures'][small['_id']])
        self.assertEqual(sorted(cim['pendingPictures']), sorted([second['_id'], small['_id']]))


@skipUnless(soffice_path(), 'LibreOffice not installed')
class RealRenderTest(CimTestBase):
    def test_libreoffice_render(self):
        self.make_ready()
        response = self.send('patch', f'{self.url}/cim', {'pages': PAGES})
        cim = response.json()['deal']['cim']
        self.assertEqual(cim['status'], 'ready', cim['render'])
        self.assertTrue(all(p['renderFileId'] for p in cim['pages']))
