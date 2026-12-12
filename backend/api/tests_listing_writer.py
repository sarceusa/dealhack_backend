"""Part C2: the AI listing writer (Step 4: Marketplace Content, Company Overview and the three titles from the approved
CIM), the "Ask AI to change" box, and the listing checks 4-4..4-10 calibrated on the brand's approved copy."""
import json
from unittest import mock

from django.test import override_settings

from deals.models import Deal
from operations.ai import MockProvider

from .tests_listings import GOOD, OVERVIEW, ListingTestBase

LEAKY_PAGES = [{'title': 'Investment Highlights', 'body': 'Acme Supplies has recurring revenue and loyal customers. '
                                                          'Ann Owner runs it from acme.test.'},
               {'title': 'Financial Overview', 'body': 'Revenue grew 20% to $1.2M in 2025.'}]


def texts(listings):
    return '\n'.join([listings['marketplace'], *listings['overview'].values(), listings['websiteTitle'],
                      listings['bbsTitle'], listings['bbsSubtitle']])


def replying(reply, task='listing_write'):
    """MockProvider answering `task` with `reply` (a dict, sent as JSON) and every other task as usual."""
    original = MockProvider.complete

    def complete(self, model, system, prompt, task_type):
        if task_type == task:
            text = json.dumps(reply)
            return text, 10, 10
        return original(self, model, system, prompt, task_type)
    return mock.patch.object(MockProvider, 'complete', complete)


class WriterBase(ListingTestBase):
    def payload(self):
        return self.client.get(self.url).json()['deal']

    def generate(self, **body):
        return self.send('post', f'{self.url}/listings/generate', body)


class AutoDraftTest(WriterBase):
    def setUp(self):
        super().setUp()  # ApiTestBase turns the automatic draft off; these tests turn it back on
        enabled = override_settings(LISTING_AUTODRAFT=True)
        enabled.enable()
        self.addCleanup(enabled.disable)

    def test_approving_the_cim_writes_an_anonymous_listing_draft(self):
        self.make_ready()
        self.save_pages(LEAKY_PAGES)
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 200)
        listings = self.payload()['listings']
        self.assertEqual(listings['writer']['state'], 'done', listings['writer'])
        self.assertIn(listings['status'], ('draft', 'ready'))
        self.assertTrue(listings['marketplace'].strip())
        self.assertTrue(listings['websiteTitle'].strip())
        self.assertLessEqual(len(listings['websiteTitle']), 140)
        self.assertLessEqual(len(listings['bbsTitle']), 70)
        self.assertTrue(listings['overview']['summary'].strip())
        whole = texts(listings).lower()
        for identifier in ('acme supplies', 'acme.test', 'ann owner'):
            self.assertNotIn(identifier, whole)
        self.assertFalse([i for i in listings['issues'] if 'not anonymous' in i or 'figures' in i], listings['issues'])

    def test_a_broker_draft_is_never_replaced_by_the_automatic_one(self):
        self.make_ready()
        self.save_pages()
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 200)
        self.assertEqual(self.send('patch', f'{self.url}/listings', GOOD).status_code, 200)
        refused = self.generate()
        self.assertEqual(refused.status_code, 409)
        self.assertTrue(refused.json()['confirm'])
        self.assertEqual(self.payload()['listings']['marketplace'], GOOD['marketplace'])
        replaced = self.generate(replace=True)
        self.assertEqual(replaced.status_code, 200, replaced.content)
        self.assertNotEqual(self.payload()['listings']['marketplace'], GOOD['marketplace'])


class GenerateTest(WriterBase):
    def test_off_by_default_in_tests_and_on_demand(self):
        self.approve_cim()
        self.assertEqual(self.payload()['listings']['writer']['state'], 'off')
        response = self.generate()
        self.assertEqual(response.status_code, 200, response.content)
        listings = self.payload()['listings']
        self.assertEqual((listings['writer']['state'], listings['number']), ('done', 1))
        self.assertIn('Review and edit', listings['writer']['message'])

    def test_needs_an_approved_cim(self):
        self.assertEqual(self.generate().status_code, 409)

    def test_an_unedited_ai_draft_is_simply_rewritten(self):
        self.approve_cim()
        self.generate()
        again = self.generate()
        self.assertEqual(again.status_code, 200, again.content)
        self.assertEqual(self.payload()['listings']['number'], 1)

    def test_a_leaking_reply_is_refused_and_the_reason_shown(self):
        self.approve_cim()
        leaky = {'paragraphs': ['Acme Supplies is a profitable online store with loyal customers.',
                                'The owner works a few hours a week.'],
                 'websiteTitle': 'Profitable Online Store', 'bbsTitle': 'Profitable Online Store',
                 'bbsSubtitle': 'Loyal Customers'}
        with replying(leaky):
            self.generate()
        writer = self.payload()['listings']['writer']
        self.assertEqual(writer['state'], 'failed')
        self.assertIn('not anonymous', writer['message'])
        self.assertEqual(self.payload()['listings']['number'], 0)

    def test_figures_must_come_from_the_sources(self):
        self.approve_cim()
        invented = {'paragraphs': ['This online store earns $9.9M a year.', 'Customers return often.'],
                    'websiteTitle': 'Online Store', 'bbsTitle': 'Online Store', 'bbsSubtitle': 'Loyal Customers'}
        with replying(invented):
            self.generate()
        writer = self.payload()['listings']['writer']
        self.assertEqual(writer['state'], 'failed')
        self.assertIn('$9.9M', writer['message'])


class AiEditTest(WriterBase):
    def edit(self, **body):
        return self.send('post', f'{self.url}/listings/ai-edit', body)

    def test_previews_a_change_without_saving(self):
        self.approve_cim()
        self.assertEqual(self.send('patch', f'{self.url}/listings', GOOD).status_code, 200)
        response = self.edit(target='marketplace', instruction='Make the second paragraph shorter.',
                             text=GOOD['marketplace'])
        self.assertEqual(response.status_code, 200, response.content)
        preview = response.json()['preview']
        self.assertTrue(preview['marketplace'].strip())
        self.assertIn('warnings', response.json())
        self.assertEqual(self.payload()['listings']['marketplace'], GOOD['marketplace'])

    def test_titles_and_sections_can_be_targets(self):
        self.approve_cim()
        self.send('patch', f'{self.url}/listings', GOOD)
        titles = self.edit(target='titles', instruction='Lead with the repeat orders.',
                           text={k: GOOD[k] for k in ('websiteTitle', 'bbsTitle', 'bbsSubtitle')})
        self.assertEqual(titles.status_code, 200, titles.content)
        self.assertLessEqual(len(titles.json()['preview']['bbsTitle']), 70)
        section = self.edit(target='operations', instruction='Mention the fulfilment partner.', text=OVERVIEW['operations'])
        self.assertEqual(section.status_code, 200, section.content)
        self.assertIn('operations', section.json()['preview'])

    def test_refuses_unknown_targets_and_empty_instructions(self):
        self.approve_cim()
        self.assertEqual(self.edit(target='nothing', instruction='x', text='y').status_code, 400)
        self.assertEqual(self.edit(target='marketplace', instruction=' ', text='y').status_code, 400)

    def test_a_leaking_edit_is_refused(self):
        self.approve_cim()
        with replying({'text': 'Acme Supplies sells online.'}, task='listing_edit'):
            response = self.edit(target='marketplace', instruction='Name the company.', text=GOOD['marketplace'])
        self.assertEqual(response.status_code, 409)
        self.assertIn('not anonymous', response.json()['error'])


class ListingCheckTest(WriterBase):
    def issues(self, **changes):
        copy = {**GOOD, **changes}
        listings = self.send('patch', f'{self.url}/listings', copy).json()['deal']['listings']
        return ' | '.join(listings['issues']), ' | '.join(listings['warnings'])

    def test_headings_in_the_marketplace_block_approval(self):
        self.approve_cim()
        blocking, _ = self.issues(marketplace='This online brand has loyal customers.\n\nBusiness Model\n\n'
                                              'It sells direct to consumers.')
        self.assertIn('headings', blocking)

    def test_sba_mentioned_without_an_sba_section_is_a_warning(self):
        self.approve_cim()
        blocking, warnings = self.issues(marketplace=GOOD['marketplace'] + '\n\nThe business is SBA pre-qualified.')
        self.assertIn('SBA', warnings)
        self.assertNotIn('SBA', blocking)
        _, warnings = self.issues(marketplace=GOOD['marketplace'] + '\n\nThe business is SBA pre-qualified.',
                                  overview={**OVERVIEW, 'sbaFinancing': 'SBA pre-qualified.'})
        self.assertNotIn('SBA', warnings)

    def test_trademarked_names_negative_words_and_disclaimers_are_warnings(self):
        self.approve_cim()
        _, warnings = self.issues(marketplace='Website Closers® presents a brand selling the TrailMaster™ line.\n\n'
                                              'A past lawsuit was settled. Information deemed reliable but not guaranteed.')
        self.assertIn('TrailMaster™', warnings)
        self.assertNotIn('Closers®', warnings)
        self.assertIn('lawsuit', warnings)
        self.assertIn('deemed reliable', warnings)

    def test_the_overview_must_not_repeat_the_marketplace(self):
        self.approve_cim()
        repeated = {**OVERVIEW, 'summary': GOOD['marketplace'], 'brokerTakeaways': GOOD['marketplace']}
        blocking, _ = self.issues(overview=repeated)
        self.assertIn('repeats the Marketplace', blocking)

    def test_a_web_address_in_the_overview_is_a_warning(self):
        self.approve_cim()
        blocking, warnings = self.issues(overview={**OVERVIEW, 'operations': 'Orders run through amazon.com.'})
        self.assertIn('web address', warnings)
        self.assertNotIn('web address', blocking)

    def test_business_model_is_optional_and_the_intro_is_kept(self):
        self.approve_cim()
        blocking, _ = self.issues(overview={**OVERVIEW, 'businessModel': '', 'intro': 'An established online brand.'})
        self.assertNotIn('Business Model', blocking)
        self.assertEqual(self.payload()['listings']['overview']['intro'], 'An established online brand.')
        sections = self.payload()['listings']['sections']
        self.assertEqual(sections[0]['key'], 'intro')

    def test_a_traditional_business_has_marketing_and_customers_instead(self):
        Deal.objects.filter(id=self.deal['_id']).update(industry='Manufacturing')
        self.approve_cim()
        sections = {s['key']: s for s in self.payload()['listings']['sections']}
        self.assertEqual((sections['digitalMarketing']['label'], sections['digitalMarketing']['required']),
                         ('Marketing & Customers', False))
        blocking, _ = self.issues(overview={**OVERVIEW, 'digitalMarketing': ''})
        self.assertNotIn('Marketing', blocking)

    def test_the_opener_ignores_trademark_marks(self):
        self.wc.listing_rules = {**(self.wc.listing_rules or {}), 'opener': 'Website Closers presents'}
        self.wc.save()
        self.approve_cim()
        blocking, _ = self.issues(marketplace='Website Closers® presents ' + GOOD['marketplace'])
        self.assertNotIn('opener', blocking)
