"""The figures behind the CIM's exhibits (D90): found in the seller's answers by rule, never guessed, checked against the
approved accounts, and stored as typed blocks. All companies are fictional."""
from django.test import SimpleTestCase

from collateral import datasets as ds
from collateral.blocks import BlockError, block_lines, clean_block

RECORD = {'periods': ['2024', '2025'], 'revenue': [800_000.0, 1_000_000.0], 'grossProfit': [380_000.0, 512_000.0], 'sde': [120_000.0, 200_000.0]}


def answers(*pairs):
    return [{'question': q, 'answer': a} for q, a in pairs]


class ShareTest(SimpleTestCase):
    def test_shares_with_the_name_first_or_last(self):
        self.assertEqual(ds.shares('FY2025 mix: own store 60%, gift shops 30%, and Amazon 10%'), [('Own store', 60.0), ('Gift shops', 30.0), ('Amazon', 10.0)])
        self.assertEqual(ds.shares('Cedar 18% of unit sales, Lavender 14%, and other scents 68%.'), [('Cedar', 18.0), ('Lavender', 14.0), ('Other scents', 68.0)])

    def test_shares_that_do_not_add_up_are_no_mix(self):
        self.assertEqual(ds.shares('Own store 60%, gift shops 30%'), [])
        self.assertEqual(ds.shares('Revenue grew 60% and margins are 40% of plan'), [])


class ChannelTest(SimpleTestCase):
    MIX = ('Sales mix by channel?', 'FY2025 net sales mix: own website 60%, gift shops and wholesale 40%.')

    def test_channel_profit_is_worked_out_and_agrees_with_the_accounts(self):
        found = ds.channels(answers(self.MIX, ('Gross margin by channel?', 'Gross margin: own website 61%, wholesale 36.5%.')), RECORD)
        rows = {r['name']: r for r in found['data']['rows']}
        self.assertEqual(rows['Own website']['share'], 60)
        self.assertEqual(rows['Own website']['revenue'], 600_000)
        self.assertEqual(rows['Own website']['profit'], 366_000)
        self.assertAlmostEqual(sum(r['profitShare'] for r in found['data']['rows']), 100, places=0)
        self.assertIn('Calculated', found['note'])
        self.assertEqual(found['data']['period'], '2025')

    def test_margins_that_disagree_with_the_accounts_are_not_drawn_as_dollars(self):
        found = ds.channels(answers(self.MIX, ('Gross margin by channel?', 'Gross margin: own website 90%, wholesale 80%.')), RECORD)
        self.assertNotIn('profit', found['data']['rows'][0])
        self.assertNotIn('margin', found['data']['rows'][0])

    def test_no_mix_no_exhibit(self):
        self.assertIsNone(ds.channels(answers(('Sales?', 'Mostly online.')), RECORD))


class FigureTest(SimpleTestCase):
    def test_what_a_customer_is_worth_needs_both_figures(self):
        found = ds.worth(answers(('Lifetime Value of a Customer', 'About $80 over 12 months.'), ('Customer Acquisition Cost', '$20 per first order.'), ('Average Order Value', '$34.50')))
        self.assertEqual([(i['label'], i['value']) for i in found['data']['items']], [('Lifetime value', 80.0), ('Average order', 34.5), ('Cost to acquire', 20.0)])
        self.assertEqual(found['data']['ratio'], 4.0)
        self.assertIsNone(ds.worth(answers(('Average Order Value', '$34.50'))))

    def test_sites_with_their_state(self):
        found = ds.sites(answers(('Warehouse Square Footage?', 'An approximately 6,000-sq-ft Denver workshop and a 24,000 sq ft warehouse in Mason Township, Ohio.')))
        self.assertEqual([(s['place'], s['state'], s['area']) for s in found['data']['items']], [('Mason Township, Ohio', 'OH', 24000), ('Denver, Colorado', 'CO', 6000)])

    def test_capacity_and_supplier_share(self):
        self.assertEqual(ds.capacity(answers(('Production capacity?', 'Combined manufacturing utilization is 55%.')))['data']['used'], 55)
        self.assertEqual(ds.supplier(answers(('Do any suppliers exceed 15%?', 'One wax supplier represents 31% of annual purchases.')))['data']['share'], 31)
        self.assertIsNone(ds.supplier(answers(('Do any suppliers exceed 15%?', 'No supplier exceeds 15% of purchases.'))))

    def test_ranges_in_words_and_figures_become_days(self):
        found = ds.cycle(answers(('Lead times?', 'Two- to three-week jar procurement lead times and a one- to two-week finished-goods replenishment cycle.'),
                                 ('Terms?', 'Payment terms generally net 30-45 days.'), ('Inventory turnover?', 'Annualized inventory turns: 6.0x.')))
        items = {i['label']: (i['low'], i['high']) for i in found['data']['items']}
        self.assertEqual(items['Jar procurement lead time'], (14, 21))
        self.assertEqual(items['Finished-goods replenishment'], (7, 14))
        self.assertEqual(items['Supplier payment terms'], (30, 45))
        self.assertEqual(items['Stock on hand'], (0, 61))

    def test_media_needs_a_spend_and_a_return_for_each_channel(self):
        found = ds.media(answers(('Marketing by channel?', 'Paid search 50% of media spend (4.0x ROAS), paid social 40% (2.5x) and tests 10% (1.5x).')))
        self.assertEqual([(r['name'], r['spend'], r['return']) for r in found['data']['rows']], [('Paid search', 50, 4.0), ('Paid social', 40, 2.5), ('Tests', 10, 1.5)])
        self.assertIsNone(ds.media(answers(('Marketing?', 'Paid search 50% and social 50%.'))))


class DriverTest(SimpleTestCase):
    def test_the_drivers_add_up_to_the_change_exactly(self):
        found = ds.drivers(RECORD)
        self.assertEqual([s['label'] for s in found], ['SDE 2024', 'Sales growth', 'Gross margin', 'Other costs, net', 'SDE 2025'])
        self.assertAlmostEqual(found[0]['value'] + sum(s['value'] for s in found[1:-1]), found[-1]['value'], places=2)
        self.assertEqual(round(found[1]['value']), 30_000)  # 200K more sales at the 15% margin of 2024

    def test_no_drivers_without_every_figure_or_with_a_loss(self):
        self.assertIsNone(ds.drivers({**RECORD, 'grossProfit': [None, 512_000.0]}))
        self.assertIsNone(ds.drivers({**RECORD, 'sde': [-10_000.0, 200_000.0]}))
        self.assertIsNone(ds.drivers({**RECORD, 'periods': ['2025'], 'revenue': [1.0], 'grossProfit': [1.0], 'sde': [1.0]}))


class AttachTest(SimpleTestCase):
    def test_each_exhibit_goes_to_its_page_once(self):
        found = answers(ChannelTest.MIX, ('Capacity?', 'Utilization is 55%.'), ('Square footage?', 'A 24,000 sq ft warehouse in Mason, Ohio.'))
        pages = [{'key': 'business-overview', 'title': 'Business'}, {'key': 'operations-team', 'title': 'Operations'}]
        done = ds.attach(pages, found, RECORD)
        self.assertEqual([[b['role'] for b in p.get('blocks', [])] for p in done], [['channels'], ['sites', 'capacity']])
        self.assertEqual(ds.attach(done, found, RECORD), done)  # again changes nothing


class BlockTest(SimpleTestCase):
    def test_an_exhibit_is_checked_and_reads_as_lines(self):
        block = clean_block({'type': 'exhibit', 'role': 'capacity', 'source': 'interview', 'title': 'Capacity', 'note': 'Management.', 'data': {'used': 55}}, 'Block')
        self.assertEqual(block['data'], {'used': 55})
        self.assertIn('55', ' '.join(block_lines(block)))

    def test_a_malformed_exhibit_is_refused(self):
        for bad in ({'role': 'unknown', 'data': {}}, {'role': 'capacity', 'data': {'used': 'lots'}}, {'role': 'capacity', 'data': {'used': 140}}, {'role': 'channels', 'data': {'rows': []}}):
            with self.assertRaises(BlockError, msg=bad):
                clean_block({'type': 'exhibit', **bad}, 'Block')
