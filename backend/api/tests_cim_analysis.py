"""The CIM's analysis (D91): exhibits proposed by the AI and kept only when their figures are in the seller's words, comparable market
figures from one source, the pages the accounts now support, and the financial pages redrawn on their own. All companies are fictional."""
import json

from django.test import SimpleTestCase
from django.utils import timezone

from collateral import content_plan, datasets as ds, market, planner
from collateral.financial_pages import working_days
from collateral.models import CimVersion
from deals.auto_research import comparable_findings
from deals.financials import operating_costs, operating_ebitda
from deals.models import Deal, ResearchItem

from .tests_cim import fake_renders
from .tests_cim_datasets import answers
from .tests_cim_financial_pages import FinancialPagesTestBase, amount
from .tests_financials import GOOD

FLEET = {'question': 'Describe the fleet.', 'answer': 'The fleet has 12 box trucks, 7 refrigerated vans and 3 tractors. The first truck was bought in 2011, the cold line opened in 2016 and the second depot in 2021.'}


class ProposalTest(SimpleTestCase):
    """What the storyline call may add to a page."""

    def add(self, **row):
        pages = [{'key': 'operations-team', 'title': 'Operations', 'blocks': []}]
        row = {'page': 'operations-team', 'kind': 'bars', 'title': 'The fleet by vehicle type', 'unit': 'vehicles', 'from': 'f1', **row}
        return content_plan.add_proposals(pages, [row], {'f1': FLEET})

    def test_figures_of_one_answer_become_an_exhibit(self):
        pages, refused = self.add(items=[{'label': 'Box trucks', 'value': 12}, {'label': 'Refrigerated vans', 'value': 7}, {'label': 'Tractors', 'value': 3}])
        self.assertEqual(refused, [])
        self.assertEqual([i['value'] for i in pages[0]['blocks'][0]['data']['items']], [12, 7, 3])

    def test_a_figure_or_a_label_the_answer_does_not_hold_is_refused(self):
        for items in ([{'label': 'Box trucks', 'value': 14}, {'label': 'Tractors', 'value': 3}], [{'label': 'Aircraft', 'value': 12}, {'label': 'Tractors', 'value': 3}]):
            pages, refused = self.add(items=items)
            self.assertEqual((pages[0]['blocks'], len(refused)), ([], 1))

    def test_history_needs_its_years_in_the_answer(self):
        good = [{'when': '2011', 'text': 'First truck bought'}, {'when': '2016', 'text': 'Cold line opened'}, {'when': '2021', 'text': 'Second depot'}]
        self.assertEqual(self.add(kind='history', items=good)[1], [])
        self.assertEqual(len(self.add(kind='history', items=[*good[:2], {'when': '2022', 'text': 'Second depot'}])[1]), 1)

    def test_shares_must_add_up(self):
        self.assertEqual(len(self.add(kind='parts', unit='%', items=[{'label': 'Box trucks', 'value': 12}, {'label': 'Tractors', 'value': 3}])[1]), 1)


class FinderTest(SimpleTestCase):
    def test_how_busy_people_are_is_not_the_companys_capacity(self):
        staff = ('Who works here?', '20 therapists. Therapist utilization is 87%.')
        rooms = ('Is there room to grow?', 'Treatment rooms are in use 74% of capacity.')
        self.assertIsNone(ds.capacity(answers(staff)))
        found = ds.capacity(answers(staff, rooms))
        self.assertEqual((found['data']['used'], found['title']), (74, 'Capacity in use'))

    def test_the_team_is_drawn_only_when_its_roles_add_up(self):
        self.assertEqual([i['value'] for i in ds.team(answers(('Team?', '21 employees: 9 engineers, 5 in support, 4 in sales and 3 in operations.')))['data']['items']], [9, 5, 4, 3])
        self.assertIsNone(ds.team(answers(('Team?', '30 employees: 9 engineers and 5 in support.'))))

    def test_churn_concentration_and_payers(self):
        self.assertEqual(ds.retention(answers(('Churn rate?', 'Monthly churn is 2.5%.')))['data']['churn'], 2.5)
        found = ds.concentration(answers(('Do any customers comprise more than 15% of sales?', 'The largest customer is 4% of sales and the top ten customers are 21%.')))
        self.assertEqual([i['value'] for i in found['data']['items']], [4, 21])
        title, items = ds.splits(answers(('Who pays for care?', 'Commercial insurance 58%, Medicare 27%, workers compensation 11% and cash 4%.')))[0]
        self.assertEqual((title, len(items)), ('Who pays', 4))

    def test_sites_of_one_town_are_compared_and_not_mapped(self):
        block = ds.sites(answers(('Where?', 'A 4,600 square feet clinic in Dublin, Ohio and a 2,800 square feet clinic in Hilliard, Ohio.')))
        self.assertTrue(planner.nearby(block))
        panel = planner.panels_of({'sites': block}, {'exhibits': {}, 'record': None, 'currency': 'USD'})[0]
        self.assertEqual(panel['items'], [('Dublin', 4600), ('Hilliard', 2800)])


class MixValueTest(SimpleTestCase):
    ROWS = [{'name': 'Own website', 'share': 60, 'margin': 61.0}, {'name': 'Gift shops', 'share': 40, 'margin': 36.0}]

    def test_moving_sales_to_the_better_channel_is_plain_arithmetic(self):
        said = planner.shift_finding(self.ROWS, 1_000_000, 'USD')
        self.assertIn('about 1.2 points of gross margin', said)  # 5% x (61 - 36) = 1.25
        self.assertRegex(said, r'\$1[23](?:\.5)?K of gross profit')

    def test_channels_with_like_margins_say_nothing(self):
        self.assertEqual(planner.shift_finding([{**self.ROWS[0], 'margin': 38.0}, self.ROWS[1]], 1_000_000, 'USD'), '')


URL = 'https://research.example/candles'
BASIS, SOURCE = 'US candle retail sales, year to June 2030', 'Example Research'
PAGE = {'url': URL, 'title': 'Candles', 'text': 'Category sales were $900 million. Big Wick sales fell 2.5% to $400 million. Glow sales rose 8% to $60 million.'}
ROWS = [{'name': 'Category', 'sales': '$900 million', 'quote': 'Category sales were $900 million.'},
        {'name': 'Big Wick', 'sales': '$400 million', 'change': '2.5%', 'quote': 'Big Wick sales fell 2.5% to $400 million.'},
        {'name': 'Glow', 'sales': '$60 million', 'change': '8%', 'quote': 'Glow sales rose 8% to $60 million.'}]


class MarketTest(FinancialPagesTestBase):
    """Market figures stand in one table only when they share a source, a period and a definition, and a broker has verified them."""

    def test_a_statement_reads_back_as_the_figures_it_was_made_from(self):
        read = market.parse(market.statement('Big Wick', BASIS, SOURCE, sales=400e6, share=44, change=-2.5))
        self.assertEqual((read['name'], read['sales'], read['share'], read['change'], read['basis'], read['source']), ('Big Wick', 400e6, 44, -2.5, BASIS, SOURCE))
        self.assertIsNone(market.parse('Candles are popular.'))

    def test_a_row_is_kept_only_with_its_figures_in_a_quote_of_the_page(self):
        table = {'url': URL, 'basis': BASIS, 'source': SOURCE, 'rows': [*ROWS, {'name': 'Tall Flame', 'sales': '$80 million', 'quote': 'Tall Flame sales were $80 million.'}]}
        kept = [text for _t, text, _q, _u in comparable_findings([table], [PAGE], set())]
        self.assertEqual(len(kept), 3)
        self.assertEqual([market.parse(t).get('change') for t in kept], [None, -2.5, 8])  # "fell" makes it a fall
        self.assertEqual(comparable_findings([{**table, 'rows': ROWS[:1]}], [PAGE], set()), [])  # nothing to compare with

    def exhibits(self, *rows, verified=True):
        deal = Deal.objects.get(id=self.deal['_id'])
        for text in rows:
            ResearchItem.objects.create(deal=deal, topic='market', statement=text, source_url=URL, verified_at=timezone.now() if verified else None, verified_by=self.broker if verified else None)
        return market.market_of(deal)

    def test_verified_rows_of_one_basis_make_one_table_with_worked_out_shares(self):
        found = self.exhibits(*[market.statement(r['name'], BASIS, SOURCE, sales=v) for r, v in zip(ROWS, (900e6, 400e6, 60e6))])['market']
        self.assertEqual([(r['name'], r['share']) for r in found['data']['rows']], [('Category', 100), ('Big Wick', 44), ('Glow', 7)])
        self.assertIn('Calculated: shares', found['note'])
        self.assertIn('Example Research', found['note'])

    def test_figures_of_two_sources_never_share_a_table(self):
        found = self.exhibits(market.statement('Big Wick', BASIS, SOURCE, sales=400e6), market.statement('Glow', BASIS, 'Another Source', sales=60e6))
        self.assertNotIn('market', found)
        self.assertEqual(len(found['sizes']['data']['items']), 2)  # shown as separate figures, each with its own basis
        self.assertIn('not added up or ranked', found['sizes']['note'])

    def test_unverified_findings_are_not_used(self):
        self.assertEqual(self.exhibits(*[market.statement(r['name'], BASIS, SOURCE, sales=v) for r, v in zip(ROWS, (900e6, 400e6, 60e6))], verified=False), {})


class AccountsTest(SimpleTestCase):
    ROW = {'year': 2025, 'revenue': 1000, 'cogs': 400, 'grossProfit': 600, 'payroll': 200, 'marketing': 100, 'fulfillment': 50, 'occupancy': 30, 'otherOpex': 20, 'receivables': 100, 'inventory': 80, 'payables': 40}

    def test_operating_costs_and_what_they_leave(self):
        self.assertEqual(operating_costs(self.ROW), 400)
        self.assertEqual(operating_ebitda(self.ROW), 200)

    def test_days_cash_is_tied_up(self):
        self.assertEqual(working_days(self.ROW), {'stock': 73, 'receivable': 36, 'payable': 36, 'cycle': 73, 'net': 140})
        self.assertIsNone(working_days({**self.ROW, 'payables': None}))


class FinancialUpdateTest(FinancialPagesTestBase):
    """Edited figures reach the CIM by the financial review only, and only the financial pages are drawn again."""

    BETTER = [GOOD[0], {**GOOD[1], 'revenue': 1300000, 'sde': 400000}]
    BALANCES = [{**r, 'cogs': int(str(r['revenue']).replace(',', '')) - r['grossProfit'], 'receivables': 90000, 'inventory': 120000, 'payables': 60000} for r in GOOD]

    def approve_again(self, rows):
        self.assertEqual(self.send('patch', f'{self.url}/financials', {'financials': rows}).status_code, 200)
        approved = self.send('post', f'{self.url}/financials/approve', {'acknowledgeNewer': True})
        self.assertEqual(approved.status_code, 200, approved.content)

    def update(self):
        with fake_renders():
            return self.send('post', f'{self.url}/cim/financials')

    def test_only_the_financial_pages_and_key_figures_change_and_the_old_version_stays(self):
        self.make_ready()
        self.draft()
        before = {p['key']: p for p in CimVersion.objects.get(number=1).pages if p.get('key')}
        self.approve_again(rows=self.BETTER)
        self.assertFalse(self.client.get(self.url).json()['deal']['cim']['financialsCurrent'])
        response = self.update()
        self.assertEqual(response.status_code, 200, response.content)
        cim = response.json()['deal']['cim']
        self.assertEqual((cim['number'], cim['financialsCurrent']), (2, True))
        after = {p['key']: p for p in CimVersion.objects.get(number=2).pages if p.get('key')}
        tiles = {i['label']: i['value'] for i in self.block(after['financial-summary'], 'kpis')['items']}
        self.assertEqual((tiles['Revenue'], tiles['SDE']), ('$1.3M', '$400K'))
        for key in ('business-overview', 'products-services', 'growth-opportunities'):
            if key in before:
                self.assertEqual((after[key]['body'], after[key].get('lede')), (before[key]['body'], before[key].get('lede')))
        self.assertIn('$1.3M', json.dumps(after['executive-summary']))
        self.assertNotIn('$1.2M', json.dumps(after['executive-summary'].get('snapshot') or []))
        first = CimVersion.objects.get(number=1)
        self.assertEqual({p['key']: p['body'] for p in first.pages if p.get('key')}, {k: p['body'] for k, p in before.items()})
        self.assertEqual(first.status, 'superseded')

    def test_new_balances_add_their_page_and_nothing_new_makes_no_version(self):
        self.make_ready()
        self.draft()
        self.assertEqual(self.update().json()['deal']['cim']['number'], 1)
        self.approve_again(rows=self.BALANCES)
        keys = [p.get('key') for p in self.update().json()['deal']['cim']['pages']]
        self.assertIn('working-capital', keys)
        self.assertLess(keys.index('profit-and-loss'), keys.index('working-capital'))
        self.assertLess(keys.index('working-capital'), keys.index('growth-opportunities') if 'growth-opportunities' in keys else len(keys))

    def test_pages_drawn_by_an_earlier_version_of_dealhack_are_not_called_changed_financials(self):
        self.make_ready()
        self.draft()
        cim = CimVersion.objects.get(number=1)
        pages = [dict(p) for p in cim.pages]
        trends = next(p for p in pages if p.get('key') == 'revenue-and-margins')
        trends['blocks'] = [{**b, 'title': 'Drawn by an earlier version'} if b.get('source') == 'financials' else b for b in trends['blocks']]
        CimVersion.objects.filter(id=cim.id).update(pages=pages)  # as an older renderer stored it: the same approved review
        state = self.client.get(self.url).json()['deal']['cim']
        self.assertEqual((state['financialsCurrent'], state['financialsChange']), (False, 'redraw'))
        refused = self.send('post', f'{self.url}/cim/approve')
        self.assertEqual(refused.status_code, 409)
        self.assertIn('drawn by an earlier version of DealHack', refused.json()['error'])
        self.assertNotIn('changed', refused.json()['error'])
        updated = self.update().json()['deal']['cim']
        self.assertEqual((updated['number'], updated['financialsCurrent'], updated['financialsChange']), (2, True, 'current'))

    def test_new_approved_figures_are_called_changed_financials(self):
        self.make_ready()
        self.draft()
        self.approve_again(rows=self.BETTER)
        self.assertEqual(self.client.get(self.url).json()['deal']['cim']['financialsChange'], 'changed')

    def test_it_waits_for_the_approval(self):
        self.make_ready()
        self.draft()
        self.assertEqual(self.send('patch', f'{self.url}/financials', {'financials': self.BETTER}).status_code, 200)
        refused = self.update()
        self.assertEqual(refused.status_code, 409)
        self.assertIn('Approve the financial review first', refused.json()['error'])

    def test_text_that_quotes_the_old_figure_is_critical(self):
        self.make_ready()
        self.draft()
        pages = [dict(p) for p in CimVersion.objects.get(number=1).pages]
        page = next(p for p in pages if p.get('key') == 'business-overview')
        page.update(body='Revenue was $1.2 million in 2025.', template='', lede='')
        with fake_renders():
            self.assertEqual(self.send('patch', f'{self.url}/cim', {'pages': pages}).status_code, 200)
        self.approve_again(rows=self.BETTER)
        cim = self.update().json()['deal']['cim']
        self.assertTrue([f for f in cim['findings'] if f['severity'] == 'critical' and 'contradicts the approved' in f['message']])
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 409)


class DetailedProfitAndLossTest(FinancialPagesTestBase):
    def test_gross_profit_less_operating_costs_and_add_backs_is_the_ebitda_shown(self):
        self.submit_interview()
        statement = self.upload_statement()
        rows = [{'year': 2025, 'revenue': 1000000, 'cogs': 400000, 'grossProfit': 600000, 'payroll': 300000, 'marketing': 100000, 'occupancy': 50000, 'otherOpex': 50000, 'fulfillment': 0,
                 'ebitda': 120000, 'netIncome': 60000, 'interest': 10000, 'taxes': 10000, 'da': 20000, 'ownerComp': 50000, 'sde': 170000, 'sourceNote': 'P&L 2025', 'brokerVerified': True},
                {'year': 2024, 'revenue': 900000, 'grossProfit': 500000, 'ebitda': 90000, 'sde': 140000, 'sourceNote': 'P&L 2024', 'brokerVerified': True}]
        addbacks = [{'period': 2025, 'description': 'One-time move', 'amount': 20000, 'appliesTo': 'ebitda', 'evidenceFileId': statement['_id'], 'accepted': True}]
        saved = self.send('patch', f'{self.url}/financials', {'financials': rows, 'addbacks': addbacks, 'newerBusiness': True, 'newerBusinessNote': 'Two years.'})
        self.assertEqual(saved.status_code, 200, saved.content)
        approved = self.send('post', f'{self.url}/financials/approve', {'acknowledgeNewer': True})
        self.assertEqual(approved.status_code, 200, approved.content)
        table = self.block(self.page(self.draft(), 'profit-and-loss'), 'table')
        rows = {r[0]: r[1:] for r in table['rows']}
        at = table['columns'].index('2025') - 1
        value = lambda name: amount(rows[name][at])  # noqa: E731
        self.assertEqual(value('EBITDA add-backs'), 20000)
        self.assertEqual(value('Gross profit') - value('Operating costs') + value('EBITDA add-backs'), value('Adjusted EBITDA'))
        self.assertEqual(rows['EBITDA add-backs'][0], '—')  # 2024 has no expense lines to add up
