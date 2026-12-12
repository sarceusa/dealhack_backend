import io

from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import Workbook

from deals.financials import extract_rows, reconcile, clean_rows

from .testing import ApiTestBase

GOOD = [
    {'year': 2024, 'revenue': '1,000,000', 'grossProfit': 600000, 'sde': 300000, 'ebitda': 250000, 'sourceNote': 'P&L 2024', 'brokerVerified': True},
    {'year': 2025, 'revenue': 1200000, 'grossProfit': 700000, 'sde': 350000, 'ebitda': 290000, 'sourceNote': 'P&L 2025', 'brokerVerified': True},
]


class ReconcileUnitTest(ApiTestBase):
    def test_rules(self):
        self.assertEqual(reconcile(clean_rows(GOOD)), [])
        bad = clean_rows([{**GOOD[0], 'grossProfit': 2000000, 'ebitda': 400000, 'brokerVerified': False}, GOOD[0]])
        reasons = ' '.join(reconcile(bad))
        for text in ('more than once', 'gross profit is higher', 'EBITDA is higher than SDE', 'not verified'):
            self.assertIn(text, reasons)
        self.assertEqual(reconcile([]), ['Add at least one year of financial results.'])

    def test_sample_figures_from_the_old_prototype_button_cannot_be_approved(self):
        # The removed "Load sample extraction" button saved fictional figures under this note; even ticked as
        # verified they must never reach the CIM.
        sample = clean_rows([{**GOOD[0], 'sourceNote': 'Sample extraction (fictional) — check against the statement'}])
        self.assertIn('sample (fictional) figures', ' '.join(reconcile(sample)))

    def test_parentheses_are_negative(self):
        self.assertEqual(clean_rows([{**GOOD[0], 'ebitda': '(5,000)'}])[0]['ebitda'], -5000)


class FinancialApiTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"

    def test_save_and_readiness(self):
        readiness = self.client.get(f'{self.url}/readiness').json()
        self.assertFalse(readiness['financialReady'])
        self.assertFalse(readiness['canStartCim'])
        self.assertGreater(readiness['interviewProgress']['total'], 0)

        response = self.send('patch', f'{self.url}/financials', {'financials': GOOD})
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertFalse(body['financial']['ready'])  # saving never approves
        self.assertEqual(body['financial']['status'], 'documents_missing')
        self.assertEqual([r['year'] for r in body['deal']['financials']], [2024, 2025])
        self.assertEqual(body['deal']['financials'][0]['revenue'], 1000000.0)
        self.assertEqual(self.send('post', f'{self.url}/financials/approve').status_code, 400)

        self.upload_statement()
        body = self.send('patch', f'{self.url}/financials', {'financials': GOOD}).json()
        self.assertEqual(body['financial']['status'], 'needs_review')
        self.assertTrue(any('newer business' in r for r in body['financial']['reasons']))
        body = self.send('patch', f'{self.url}/financials', {'financials': GOOD, 'newerBusiness': True,
                                                             'newerBusinessNote': 'Started trading in 2024.'}).json()
        self.assertEqual(body['financial']['status'], 'ready')
        self.assertEqual(body['deal']['validity']['finReview']['state'], 'pending')
        approved = self.send('post', f'{self.url}/financials/approve', {'acknowledgeNewer': True})
        self.assertEqual(approved.status_code, 200, approved.content)
        self.assertEqual(approved.json()['deal']['validity']['finReview']['state'], 'current')

        readiness = self.client.get(f'{self.url}/readiness').json()
        self.assertTrue(readiness['financialReady'])
        self.assertFalse(readiness['canStartCim'])  # interview not submitted yet

        unverified = self.send('patch', f'{self.url}/financials', {'financials': [{**GOOD[0], 'brokerVerified': False}]})
        self.assertFalse(unverified.json()['financial']['ready'])

    def test_bad_input(self):
        self.assertEqual(self.send('patch', f'{self.url}/financials', {'financials': [{'year': 'abc'}]}).status_code, 400)
        self.assertEqual(self.send('patch', f'{self.url}/financials', {'financials': [{'year': 2024, 'revenue': 'lots'}]}).status_code, 400)

    def test_csv_upload_extracts_draft(self):
        csv_bytes = b'Year,Revenue,Gross Profit,SDE,EBITDA\n2024,"1,000,000",600000,300000,250000\n2025,1200000,700000,350000,290000\n'
        upload = SimpleUploadedFile('pnl.csv', csv_bytes, content_type='text/csv')
        response = self.client.post(f'{self.url}/files', {'file': upload, 'category': 'financial'}, **self.csrf())
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        self.assertIn('Extracted 2 year', body['notice'])
        rows = body['deal']['financials']
        self.assertEqual(rows[1]['sde'], 350000.0)
        self.assertFalse(rows[0]['brokerVerified'])  # extraction never self-verifies

    def test_xlsx_years_as_columns(self):
        book = Workbook()
        sheet = book.active
        sheet.append(['Metric', 'FY2023', 2024])
        sheet.append(['Revenue', 900000, 1000000])
        sheet.append(['EBITDA', 200000, 250000])
        buffer = io.BytesIO()
        book.save(buffer)
        path = f'{self.media}/t.xlsx'
        with open(path, 'wb') as handle:
            handle.write(buffer.getvalue())
        rows = sorted(extract_rows(path), key=lambda r: r['year'])
        self.assertEqual([(r['year'], r['revenue'], r['ebitda']) for r in rows], [(2023, 900000, 200000), (2024, 1000000, 250000)])


TTM_ROW = {'year': 'TTM', 'ttmEnd': '2026-09', 'revenue': 1300000, 'grossProfit': 760000, 'sde': 380000,
           'ebitda': 310000, 'sourceNote': 'TTM P&L to Sep 2026', 'brokerVerified': True}


class TtmPeriodTest(ApiTestBase):
    """FIN-01: two historical years and the trailing twelve months."""

    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"

    def save(self, rows, **extra):
        return self.send('patch', f'{self.url}/financials', {'financials': rows, **extra})

    def test_rules(self):
        cleaned = clean_rows([TTM_ROW, *GOOD])
        self.assertEqual([r['year'] for r in cleaned], ['TTM', 2024, 2025])
        self.assertEqual(reconcile(cleaned), [])
        with self.assertRaisesRegex(Exception, 'TTM'):
            clean_rows([TTM_ROW, {**TTM_ROW, 'ttmEnd': '2026-06'}])
        with self.assertRaisesRegex(Exception, 'month'):
            clean_rows([{**TTM_ROW, 'ttmEnd': ''}])
        with self.assertRaisesRegex(Exception, 'fiscal year'):
            clean_rows([{**GOOD[0], 'year': ''}])

    def test_two_years_and_ttm_round_trip_and_tier(self):
        from deals.financials import verified_sde_usd
        from deals.models import Deal

        statement = self.upload_statement()
        addback = {'period': 'TTM', 'description': 'Owner car lease', 'amount': 10000, 'appliesTo': 'sde',
                   'accepted': True, 'evidenceFileId': statement['_id']}
        response = self.save([TTM_ROW, *GOOD], addbacks=[addback])
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        rows = body['deal']['financials']
        self.assertEqual([r['year'] for r in rows], [2024, 2025, 'TTM'])
        self.assertEqual(rows[-1]['ttmEnd'], '2026-09')
        # Two years + TTM meet the three-period rule without the newer-business exception.
        self.assertEqual(body['financial']['status'], 'ready', body['financial']['reasons'])
        ttm = next(p for p in body['deal']['financialReview']['periods'] if p['year'] == 'TTM')
        self.assertEqual(ttm['adjustedSde'], 390000.0)

        again = self.client.get(self.url).json()
        again = again.get('deal', again)
        self.assertEqual(again['financials'][-1]['ttmEnd'], '2026-09')

        self.assertEqual(self.send('post', f'{self.url}/financials/approve').status_code, 200)
        self.assertEqual(verified_sde_usd(Deal.objects.get(id=self.deal['_id'])), 390000)

    def test_bad_ttm_refused(self):
        self.assertEqual(self.save([TTM_ROW, {**TTM_ROW, 'ttmEnd': '2025-12'}]).status_code, 400)
        self.assertEqual(self.save([{**TTM_ROW, 'ttmEnd': None}]).status_code, 400)


class DraftVersionTest(ApiTestBase):
    """Autosave rewrites the unapproved draft; a new version starts only after an approval."""

    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"

    def version(self, body):
        return body['deal']['financialReview']['version']

    def test_drafts_keep_their_version(self):
        self.upload_statement()
        first = self.send('patch', f'{self.url}/financials', {'financials': [TTM_ROW, *GOOD]}).json()
        second = self.send('patch', f'{self.url}/financials', {'financials': [{**TTM_ROW, 'revenue': 1310000}, *GOOD]}).json()
        self.assertEqual(self.version(first), self.version(second))
        self.assertEqual(second['deal']['financials'][-1]['revenue'], 1310000.0)

        approved = self.send('post', f'{self.url}/financials/approve')
        self.assertEqual(approved.status_code, 200, approved.content)
        v = self.version(approved.json())
        edited = self.send('patch', f'{self.url}/financials', {'financials': [{**TTM_ROW, 'revenue': 1320000}, *GOOD]}).json()
        self.assertEqual(self.version(edited), v + 1)
        self.assertEqual(edited['deal']['financialReview']['approvedVersion'], v)
