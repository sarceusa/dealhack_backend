"""CIM rebuild, data pages (Track B2): the financial pages are built from the approved financial review only, by code:
key figures, a chart of the results by period, a profit & loss summary with margins, and an SDE worksheet. Their
figures are rebuilt on every save, so neither the broker nor the AI can change them, and a CIM whose figures do not
match the approved review cannot be approved."""
from django.utils import timezone

from collateral.blocks import clean_block
from collateral.financial_pages import build_pages
from deals.financials import current_review
from collateral.models import CimVersion
from deals.models import Deal
from interviews.models import Interview
from interviews.services import bump

from .tests_cim import CimTestBase, fake_renders
from .tests_financials import GOOD, TTM_ROW

# Components that add up to the reported figures: EBITDA = net income + interest + taxes + D&A + EBITDA add-backs;
# SDE = EBITDA + owner compensation + SDE add-backs.
RECAST = [
    {'year': 2024, 'revenue': 1000000, 'grossProfit': 600000, 'sde': 300000, 'ebitda': 250000, 'netIncome': 150000,
     'interest': 10000, 'taxes': 20000, 'da': 20000, 'ownerComp': 45000, 'sourceNote': 'P&L 2024', 'brokerVerified': True},
    {'year': 2025, 'revenue': 1200000, 'grossProfit': 700000, 'sde': 350000, 'ebitda': 290000, 'netIncome': 190000,
     'interest': 10000, 'taxes': 30000, 'da': 20000, 'ownerComp': 60000, 'sourceNote': 'P&L 2025', 'brokerVerified': True},
]


def amount(cell):
    """'$1,000' -> 1000, '($5,000)' -> -5000, '—' -> 0."""
    text = cell.replace('$', '').replace(',', '').strip()
    if text in ('', '—'):
        return 0
    return -float(text.strip('()')) if text.startswith('(') else float(text)


class FinancialPagesTestBase(CimTestBase):
    def submit_interview(self):
        interview = Interview.objects.get(id=self.deal['interview']['_id'])
        interview.questions.update(answer_state='confirmed', answer='x', confirmed_at=timezone.now())
        bump(interview, status=Interview.Status.SUBMITTED, submitted_at=timezone.now())

    def approve_with_addbacks(self):
        statement = self.upload_statement()
        addbacks = [
            {'period': 2024, 'description': "Owner's personal travel", 'amount': 50000, 'appliesTo': 'ebitda',
             'evidenceFileId': statement['_id'], 'accepted': True},
            {'period': 2025, 'description': "Owner's personal travel", 'amount': 40000, 'appliesTo': 'ebitda',
             'evidenceFileId': statement['_id'], 'accepted': True},
            {'period': 2024, 'description': 'Family member on payroll', 'amount': 5000, 'appliesTo': 'sde',
             'evidenceFileId': statement['_id'], 'accepted': True},
            {'period': 2025, 'description': 'One-time legal fees', 'amount': 10000, 'appliesTo': 'ebitda',
             'evidenceFileId': statement['_id'], 'accepted': False},
        ]
        body = {'financials': RECAST, 'addbacks': addbacks, 'newerBusiness': True, 'newerBusinessNote': 'Founded 2024; two full years.'}
        saved = self.send('patch', f'{self.url}/financials', body)
        self.assertEqual(saved.status_code, 200, saved.content)
        approved = self.send('post', f'{self.url}/financials/approve', {'acknowledgeNewer': True})
        self.assertEqual(approved.status_code, 200, approved.content)

    def draft(self):
        with fake_renders():
            response = self.send('post', f'{self.url}/cim/draft')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['deal']['cim']['pages']

    @staticmethod
    def page(pages, key):
        return next(p for p in pages if p.get('key') == key)

    @staticmethod
    def block(page, kind):
        return next(b for b in page['blocks'] if b['type'] == kind)


class FinancialPagesTest(FinancialPagesTestBase):
    def test_the_draft_has_key_figures_and_a_chart_from_the_approved_review(self):
        self.make_ready()
        summary = self.page(self.draft(), 'financial-summary')
        self.assertEqual(summary['layout'], 'kpis')
        self.assertTrue(all(b['source'] == 'financials' for b in summary['blocks']))
        tiles = {i['label']: (i['value'], i.get('note')) for i in self.block(summary, 'kpis')['items']}
        self.assertEqual(tiles['Revenue'], ('$1.2M', '2025'))
        self.assertEqual(tiles['SDE'], ('$350K', '2025'))
        self.assertEqual(tiles['EBITDA'], ('$290K', '2025'))
        self.assertEqual(tiles['SDE margin'], ('29.2%', '2025'))
        self.assertEqual(tiles['Revenue growth'], ('+20.0%', '2025 vs 2024'))
        chart = self.block(summary, 'chart')
        self.assertEqual((chart['chartType'], chart['format'], chart['categories']), ('bar', 'money', ['2024', '2025']))
        self.assertEqual({s['name']: s['values'] for s in chart['series']},
                         {'Revenue': [1000000, 1200000], 'SDE': [300000, 350000], 'EBITDA': [250000, 290000]})
        stored = next(p for p in CimVersion.objects.get(number=1).pages if p.get('key') == 'financial-summary')
        self.assertIn('Figures in USD', stored['footnote'])
        self.assertEqual(stored['lede'], 'Revenue grew 20.0% in 2025, with a 29.2% SDE margin')

    def test_the_profit_and_loss_summary_shows_every_period_with_margins(self):
        self.make_ready()
        table = self.block(self.page(self.draft(), 'profit-and-loss'), 'table')
        self.assertEqual(table['columns'], ['USD', '2024', '2025'])
        rows = {row[0]: row[1:] for row in table['rows']}
        self.assertEqual(rows['Revenue'], ['$1,000,000', '$1,200,000'])
        self.assertEqual(rows['Gross profit'], ['$600,000', '$700,000'])
        self.assertEqual(rows['Gross margin'], ['60.0%', '58.3%'])
        self.assertEqual(rows['EBITDA margin'], ['25.0%', '24.2%'])
        self.assertEqual(rows['SDE'], ['$300,000', '$350,000'])
        self.assertEqual(rows['SDE margin'], ['30.0%', '29.2%'])
        self.assertNotIn('Cost of goods sold', rows)  # not entered for any period

    def test_the_trailing_twelve_months_is_the_latest_period(self):
        self.submit_interview()
        self.approve_financials(rows=GOOD + [TTM_ROW])
        summary = self.page(self.draft(), 'financial-summary')
        tiles = {i['label']: (i['value'], i.get('note')) for i in self.block(summary, 'kpis')['items']}
        self.assertEqual(tiles['Revenue'], ('$1.3M', 'TTM (ending Sep 2026)'))
        self.assertEqual(tiles['Revenue growth'], ('+20.0%', '2025 vs 2024'))  # growth compares full fiscal years
        self.assertEqual(self.block(summary, 'chart')['categories'], ['2024', '2025', 'TTM (ending Sep 2026)'])

    def test_no_sde_worksheet_without_add_backs_or_components(self):
        self.make_ready()
        self.assertNotIn('sde-worksheet', [p.get('key') for p in self.draft()])

    def test_the_sde_worksheet_adds_up_to_the_adjusted_sde_with_accepted_add_backs_only(self):
        self.submit_interview()
        self.approve_with_addbacks()
        pages = self.draft()
        self.assertNotIn('sde-worksheet', [p.get('key') for p in pages])  # two periods fit beside the bridge (D91)
        table = self.block(self.page(pages, 'earnings-bridge'), 'table')
        labels = [row[0] for row in table['rows']]
        self.assertEqual(labels, ['Net income', 'Interest', 'Taxes', 'Depreciation & amortization', "Owner's personal travel",
                                  'Adjusted EBITDA', 'Owner compensation', 'Family member on payroll', 'Adjusted SDE'])
        self.assertNotIn('One-time legal fees', labels)  # not accepted
        total = table['rows'][-1]
        self.assertEqual(total[1:], ['$300,000', '$350,000'])
        for column in (1, 2):
            steps = [amount(row[column]) for row in table['rows'][:-1] if row[0] != 'Adjusted EBITDA']
            self.assertEqual(sum(steps), amount(total[column]))
            self.assertEqual(sum(steps[:5]), amount(table['rows'][5][column]))
        tiles = {i['label'] for i in self.block(self.page(pages, 'financial-summary'), 'kpis')['items']}
        self.assertTrue({'Adjusted SDE', 'Adjusted EBITDA'} <= tiles)

    def test_built_blocks_are_canonical(self):
        self.submit_interview()
        self.approve_with_addbacks()
        review = current_review(Deal.objects.get(id=self.deal['_id']))
        for page in build_pages(review):
            for block in page['blocks']:
                self.assertEqual(clean_block(block, 'test'), block)


class FinancialFiguresLockedTest(FinancialPagesTestBase):
    def test_figures_typed_over_are_rebuilt_on_save(self):
        self.make_ready()
        pages = self.draft()
        summary = self.page(pages, 'financial-summary')
        self.block(summary, 'kpis')['items'][0]['value'] = '$9.9M'
        summary['body'] = 'Edited by the broker.'
        with fake_renders():
            saved = self.send('patch', f'{self.url}/cim', {'pages': pages}).json()['deal']['cim']
        again = self.page(saved['pages'], 'financial-summary')
        self.assertEqual(again['body'], 'Edited by the broker.')  # the text is the broker's
        self.assertEqual(self.block(again, 'kpis')['items'][0]['value'], '$1.2M')  # the figures are the review's

    def test_an_ai_revision_of_a_financial_page_changes_only_its_text(self):
        self.make_ready()
        pages = self.draft()
        number = [p.get('key') for p in pages].index('financial-summary') + 1
        with fake_renders():
            revised = self.send('post', f'{self.url}/cim/revisions', {'instruction': 'Stress the growth', 'page': number})
        page = revised.json()['deal']['cim']['pages'][number - 1]
        self.assertIn('Mock revision applied', page['body'])
        self.assertEqual(page['blocks'], pages[number - 1]['blocks'])

    def test_figures_from_the_review_belong_on_the_financial_pages(self):
        self.make_ready()
        stray = {'key': 'highlights', 'title': 'Highlights', 'body': 'x',
                 'blocks': [{'type': 'kpis', 'source': 'financials', 'items': [{'label': 'Revenue', 'value': '$5M'}]}]}
        response = self.save_pages([stray])
        self.assertEqual(response.status_code, 400)
        self.assertIn('financial pages', response.json()['error'])

    def test_a_cim_saved_before_the_review_was_approved_must_be_rebuilt_before_approval(self):
        self.submit_interview()
        self.upload_statement()
        body = {'financials': GOOD, 'newerBusiness': True, 'newerBusinessNote': 'Founded 2024; two full years.'}
        self.assertEqual(self.send('patch', f'{self.url}/financials', body).status_code, 200)
        early = [{'key': 'overview', 'title': 'Overview', 'body': 'A profitable online store.'},
                 {'key': 'financial-summary', 'title': 'Financial Summary', 'body': 'Results by year.'}]
        saved = self.save_pages(early).json()['deal']['cim']
        self.assertFalse(saved['pages'][1]['blocks'])  # no figures before the review is approved
        self.assertEqual(self.send('post', f'{self.url}/financials/approve', {'acknowledgeNewer': True}).status_code, 200)
        refused = self.send('post', f'{self.url}/cim/approve')
        self.assertEqual(refused.status_code, 409, refused.content)
        self.assertIn('financial pages', refused.json()['error'])
        self.save_pages(early)
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 200)
