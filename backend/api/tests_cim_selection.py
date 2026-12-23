"""Content-aware page families and industry playbooks (D88): what a page's facts are decides how it is drawn, the deck
stays varied, and a CIM for a food brand reads differently from one for a software company."""
from types import SimpleNamespace

from django.test import SimpleTestCase

from collateral.playbooks import focus_for, playbook_for
from collateral.selection import families_for, signals


def qa(*answers):
    return [{'question': 'Tell us about it', 'answer': a} for a in answers]


EVENTS = qa('Founded in 2016 by two brothers.', 'Launched the online store in 2018.', 'Opened a second facility in 2022.')
MIX = qa('Sales mix: own website 52%, retail 40%, marketplaces 8%.')
PROCESS = qa('Orders are picked and packed the same day, then shipped by carrier.', 'Production runs weekly with a quality check.')
FIGURES = qa('Average order value is $58.', 'About 47% of orders are repeat.', 'The list has 38,000 subscribers.')
PLAIN = qa('The team works closely together.', 'Suppliers are reliable.')


class SignalTest(SimpleTestCase):
    def test_each_kind_of_fact_is_recognised(self):
        self.assertTrue(signals(EVENTS)['timeline'])
        self.assertTrue(signals(MIX)['chart'])
        self.assertTrue(signals(PROCESS)['flow'])
        self.assertTrue(signals(FIGURES)['figures'])
        self.assertTrue(signals(qa('Unlike competitors, we roast in house.'))['compare'])

    def test_two_dates_or_shares_that_do_not_add_up_are_not_enough(self):
        self.assertFalse(signals(qa('Founded in 2016.', 'Moved in 2019.'))['timeline'])
        self.assertFalse(signals(qa('Margins are 64% and churn is 5%.'))['chart'])


class FamilyChoiceTest(SimpleTestCase):
    def test_the_facts_put_the_fitting_family_first(self):
        self.assertEqual(families_for('business-overview', EVENTS + PROCESS)[0], 'timeline')
        self.assertEqual(families_for('sales-channels-fulfillment', MIX)[0], 'chart')

    def test_a_page_does_not_repeat_the_family_before_it(self):
        self.assertNotIn('stats-cards', families_for('customers-market', FIGURES, previous='stats-cards'))

    def test_a_family_is_used_at_most_three_times_in_a_section(self):
        self.assertNotIn('grid', families_for('technology-platforms', PLAIN * 2, used={'grid': 3}))

    def test_a_flow_or_figure_tiles_need_facts_for_them(self):
        families = families_for('operations-team', PLAIN)
        self.assertNotIn('flow', families)
        self.assertNotIn('stats-cards', families)
        self.assertIn('grid', families)

    def test_a_table_needs_a_comparison_or_enough_facts_for_its_rows(self):
        self.assertEqual(families_for('technology-platforms', PLAIN, previous='grid'), ('grid',))
        self.assertIn('compare', families_for('technology-platforms', PLAIN * 2, previous='grid'))

    def test_fixed_pages_and_pictures_keep_their_own_family(self):
        self.assertEqual(families_for('investment-highlights', PLAIN, previous='highlights'), ('highlights',))
        self.assertEqual(families_for('products-services', FIGURES, pictured=True), ('photo-cards',))
        self.assertLessEqual(len(families_for('customers-market', FIGURES + EVENTS + PROCESS)), 3)


class PlaybookTest(SimpleTestCase):
    def deal(self, industry, description=''):
        return SimpleNamespace(industry=industry, description=description)

    def test_a_food_store_is_a_consumer_brand(self):
        book = playbook_for(self.deal('E-commerce', 'High-protein overnight oats in many flavors.'),
                            ['Our oatmeal is packaged in single-serve pouches with protein.'])
        self.assertEqual(book['key'], 'consumer-goods')
        self.assertIn('retail, marketplace and direct distribution', book['emphasis'])
        self.assertTrue(focus_for(book, 'products-services-more'))

    def test_software_clinics_and_a_plain_store(self):
        self.assertEqual(playbook_for(self.deal('SaaS'))['key'], 'saas')
        self.assertEqual(playbook_for(self.deal('Services', 'Three dental clinics; patients come by referral.'))['key'], 'healthcare')
        self.assertEqual(playbook_for(self.deal('E-commerce', 'Phone cases and chargers.'))['key'], 'ecommerce')
        self.assertEqual(playbook_for(self.deal(None))['key'], 'services')


class ChartWorthTest(SimpleTestCase):
    def test_a_split_that_is_nearly_all_one_part_is_not_charted(self):
        self.assertFalse(signals(qa('About 95% of sales use stocked goods and 5% other arrangements.'))['chart'])
