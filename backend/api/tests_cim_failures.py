"""Acceptance case 5: what stands in the way of a good CIM is named for the broker, exactly, and nothing wrong reaches a buyer."""
import io
import json

from django.core.files.uploadedfile import SimpleUploadedFile
from pptx import Presentation

from collateral.models import CimVersion
from deals.models import Deal
from deals.storage import file_path
from interviews.models import Interview, Question

from . import tests_cim
from .tests_cim import fake_renders
from .tests_cim_financial_pages import FinancialPagesTestBase, amount

LOSS = [
    {'year': 2024, 'revenue': 1000000, 'grossProfit': 400000, 'sde': -20000, 'ebitda': -80000, 'netIncome': -120000, 'interest': 10000, 'taxes': 0, 'da': 30000,
     'ownerComp': 60000, 'sourceNote': 'P&L 2024', 'brokerVerified': True},
    {'year': 2025, 'revenue': 900000, 'grossProfit': 330000, 'sde': -90000, 'ebitda': -150000, 'netIncome': -190000, 'interest': 12000, 'taxes': 0, 'da': 28000,
     'ownerComp': 60000, 'sourceNote': 'P&L 2025', 'brokerVerified': True},
]


class FailureTest(FinancialPagesTestBase):
    upload_image, place = tests_cim.CimImageTest.upload_image, tests_cim.CimImageTest.place

    def save(self, change):
        """The draft CIM saved again after `change(pages by key)`: the version as the page shows it."""
        pages = [dict(p) for p in CimVersion.objects.order_by('-number').first().pages]
        change({p.get('key'): p for p in pages})
        with fake_renders():
            response = self.send('patch', f'{self.url}/cim', {'pages': pages})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['deal']['cim']

    def blocked(self, *words):
        """Approval is refused, in words that name the problem."""
        refused = self.send('post', f'{self.url}/cim/approve')
        self.assertEqual(refused.status_code, 409)
        for word in words:
            self.assertIn(word, refused.json()['error'])

    def words(self):
        deck = Presentation(io.BytesIO(file_path(CimVersion.objects.order_by('-number').first().pptx_file).read_bytes()))
        return '\n'.join(s.text_frame.text for slide in deck.slides for s in slide.shapes if s.has_text_frame), deck

    def test_an_interview_that_is_not_submitted_stops_the_cim_and_says_so(self):
        self.approve_financials()
        refused = self.send('post', f'{self.url}/cim/draft')
        self.assertEqual(refused.status_code, 409)
        self.assertIn('Seller Interview is submitted', refused.json()['error'])
        ready = self.client.get(f'{self.url}/readiness').json()
        self.assertEqual((ready['interviewReady'], ready['financialReady'], ready['canStartCim']), (False, True, False))

    def test_missing_financials_stop_the_cim_and_say_so(self):
        self.submit_interview()
        refused = self.send('post', f'{self.url}/cim/draft')
        self.assertEqual(refused.status_code, 409)
        self.assertIn('financial review is approved', refused.json()['error'])
        self.assertFalse(self.client.get(f'{self.url}/readiness').json()['financialReady'])

    def test_a_claim_nothing_supports_is_named_and_blocks_approval(self):
        self.make_ready()
        self.draft()
        cim = self.save(lambda pages: pages['business-overview'].update(body='The company serves 48,000 customers and grew orders by 61%.', template='', lede=''))
        self.assertTrue([f for f in cim['findings'] if f['severity'] == 'major' and '61%' in f['message'] and ('48,000' in f['message'] or '48000' in f['message'])])
        self.blocked('open Major finding')

    def test_a_file_that_is_no_picture_and_one_that_is_too_small_are_refused(self):
        self.make_ready()
        self.draft()
        fake = SimpleUploadedFile('plant.jpg', b'not a picture at all', content_type='image/jpeg')
        refused = self.client.post(f'{self.url}/files', {'file': fake, 'category': 'image'}, **self.csrf())
        if refused.status_code == 201:  # stored as a file: it still cannot be placed on a page
            stored = next(f for f in refused.json()['deal']['files'] if f['name'] == 'plant.jpg')
            refused = self.place(stored, use='cover', source='company_supplied')
        self.assertEqual(refused.status_code, 400, refused.content)
        small = self.place(self.upload_image('small.jpg', (300, 200)), use='cover', source='company_supplied')
        self.assertEqual(small.status_code, 400)
        self.assertRegex(small.json()['error'], r'(?i)small|pixels|at least')

    def test_a_text_that_is_too_long_is_reported_and_blocks_approval(self):
        self.make_ready()
        self.draft()
        cim = self.save(lambda pages: pages['business-overview'].update(body='word ' * 4000, template='', lede=''))
        self.assertTrue([f for f in cim['findings'] if f['severity'] == 'major' and 'does not fit' in f['message']])
        self.blocked('open Major finding')

    def test_a_long_table_is_continued_and_no_row_is_lost(self):
        self.make_ready()
        interview = Interview.objects.get(id=self.deal['interview']['_id'])
        rows = [[f'Item number {n}', f'{n * 3} units'] for n in range(1, 91)]
        Question.objects.create(interview=interview, section_title='Stock', section_position=9, position=90, prompt='Stock list', kind='table', columns=['Item', 'On hand'], answer=json.dumps(rows),
                                answer_state='confirmed', confirmed_at=interview.submitted_at)
        self.draft()
        _text, deck = self.words()
        cells = [c.text for slide in deck.slides for s in slide.shapes if getattr(s, 'has_table', False) and s.has_table for r in s.table.rows for c in r.cells]
        self.assertEqual([n for n in range(1, 91) if f'Item number {n}' not in cells], [])

    def test_a_loss_is_shown_as_a_loss(self):
        self.submit_interview()
        self.approve_financials(rows=LOSS)
        pages = self.draft()
        table = self.block(self.page(pages, 'earnings-bridge'), 'table')
        total = {r[0]: r[1:] for r in table['rows']}
        self.assertEqual([amount(v) for v in total['SDE']], [-20000, -90000])
        self.assertEqual([amount(v) for v in total['EBITDA']], [-80000, -150000])
        text, _deck = self.words()
        self.assertNotRegex(text, r'(?i)\bgrew\b[^.\n]*SDE|SDE (?:grew|rose)')
        findings = CimVersion.objects.get(number=1).review_items.filter(severity='critical')
        self.assertEqual(list(findings.values_list('message', flat=True)), [])

    def test_research_without_a_source_is_refused_and_unverified_research_stays_out(self):
        self.make_ready()
        refused = self.send('post', f'{self.url}/research', {'topic': 'market', 'finding': 'The market is worth $9 billion.', 'source': ''})
        self.assertEqual(refused.status_code, 400)
        self.assertIn('source', refused.json()['error'])
        added = self.send('post', f'{self.url}/research', {'topic': 'market', 'finding': 'The market is worth $9 billion.', 'source': 'https://stats.example/market', 'retrievedAt': '2026-12-01'})
        self.assertEqual(added.status_code, 200, added.content)
        self.assertIsNone(Deal.objects.get(id=self.deal['_id']).research_items.first().verified_at)
        self.draft()
        self.assertNotIn('$9 billion', self.words()[0])

    def test_figures_in_the_statement_that_do_not_agree_are_named_before_the_cim(self):
        self.submit_interview()
        self.upload_statement()
        wrong = [LOSS[0], {**LOSS[1], 'netIncome': 500000}]
        self.assertEqual(self.send('patch', f'{self.url}/financials', {'financials': wrong}).status_code, 200)
        refused = self.send('post', f'{self.url}/financials/approve', {'acknowledgeNewer': True})
        self.assertIn(refused.status_code, (400, 409), refused.content)
        self.assertIn('2025: reported EBITDA', refused.json()['error'])
