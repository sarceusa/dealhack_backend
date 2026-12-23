"""Automatic research when a deal is created: website facts and industry facts, each kept only with a quote found on
the page it cites; the web search never learns the company, the seller or the deal notes; once per deal.

The website reader and the AI are fakes, so the tests check what the code keeps, drops and sends.
"""
import json
from unittest import mock

from django.test import override_settings

from api.testing import ApiTestBase
from deals import auto_research
from deals.models import Deal
from operations.ai import AiBlocked

PAGES = [
    {'url': 'https://acme.test/', 'title': 'Acme Supplies',
     'text': 'We make single-ingredient dog treats in Portland, Oregon.\nFree shipping on orders over $50.'},
    {'url': 'https://acme.test/about-us', 'title': 'About', 'text': 'Founded in 2016 by two dog owners.'},
]
TREATS = 'The company makes single-ingredient dog treats.'
SHIPPING = 'Orders over $50 ship free.'
WEBSITE_REPLY = {'findings': [
    {'topic': 'products', 'statement': TREATS, 'url': 'https://acme.test/',
     'quote': 'We make single-ingredient dog treats in Portland, Oregon.'},
    {'topic': 'products', 'statement': 'It ships to 40 countries.', 'quote': 'We ship to 40 countries.',
     'url': 'https://acme.test/'},  # the quote is not on the page
    {'topic': 'website', 'statement': 'Two dog owners founded the company.', 'quote': 'Founded in 2016 by two dog owners.',
     'url': 'https://acme.test/'},  # the quote is on another page than the one cited
    {'topic': 'website', 'statement': 'The company was founded in 2015.', 'quote': 'Founded in 2016 by two dog owners.',
     'url': 'https://acme.test/about-us'},  # 2015 is not in the quote
    {'topic': 'model', 'statement': SHIPPING, 'quote': 'Free shipping on orders  over $50', 'url': 'https://acme.test'},
    {'topic': 'finance', 'statement': 'Revenue is growing.', 'quote': 'Free shipping on orders over $50.',
     'url': 'https://acme.test/'},  # not a research topic
    {'topic': 'products', 'statement': 'Treats are made in Oregon.', 'quote': 'dog treats in Portland, Oregon',
     'url': 'https://elsewhere.test/'},  # not a page that was read
], 'topics': ['natural dog treats', 'Acme Supplies treats', 'pet products 2026', 'gifts by Ann Owner']}
MARKET = 'The US dog treat market grew 8% in 2025.'
INDUSTRY_PAGES = [{'url': 'https://market.test/report', 'text': 'L0: The US dog treat market grew 8% in 2025, led by\nL1: online sales.'}]
INDUSTRY_REPLY = {'findings': [
    {'topic': 'market', 'statement': MARKET, 'quote': 'The US dog treat market grew 8% in 2025, led by online sales',
     'url': 'https://market.test/report'},
    {'topic': 'market', 'statement': 'The market is worth $9 billion.', 'quote': 'The market is worth $9 billion.',
     'url': 'https://market.test/report'},  # not on the page that was opened
]}


def fake_ai(seen, website=WEBSITE_REPLY, industry=INDUSTRY_REPLY, industry_pages=INDUSTRY_PAGES):
    def route(task_type, prompt, **kwargs):
        seen.append((task_type, prompt, kwargs))
        if task_type == 'research_website':
            return json.dumps(website)
        if task_type == 'research_industry':
            if isinstance(industry, Exception):
                raise industry
            return json.dumps({'reply': json.dumps(industry), 'pages': list(industry_pages)})
        raise AssertionError(f'unexpected AI task {task_type}')
    return route


class AutoResearchTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = Deal.objects.get(id=self.create_deal()['_id'])
        self.seen = []

    def run_research(self, pages=PAGES, error='', **fakes):
        with mock.patch('deals.auto_research.read_site', return_value={'pages': pages, 'error': error}) as read, \
                mock.patch('deals.auto_research.ai_complete', side_effect=fake_ai(self.seen, **fakes)):
            outcome = auto_research.run(self.deal, None)
        return outcome, read

    def test_facts_are_kept_only_when_their_quote_is_on_the_page_they_cite(self):
        outcome, _ = self.run_research()
        items = {i.statement: i for i in self.deal.research_items.all()}
        self.assertEqual(set(items), {TREATS, SHIPPING, MARKET})
        treats = items[TREATS]
        self.assertEqual((treats.topic, treats.source_url, treats.quote, treats.confidence),
                         ('products', 'https://acme.test/', 'We make single-ingredient dog treats in Portland, Oregon.', 'medium'))
        self.assertIsNone(treats.added_by)  # AI research
        self.assertIsNone(treats.verified_at)  # the broker verifies it
        self.assertIsNotNone(treats.retrieved_at)
        self.assertEqual(items[MARKET].source_url, 'https://market.test/report')
        self.assertEqual((outcome['website'], outcome['industry']), (2, 1))
        self.assertIn('Research & context', outcome['message'])

    def test_the_web_search_is_never_told_the_company_the_seller_or_the_deal_notes(self):
        self.run_research()
        task, prompt, kwargs = next(row for row in self.seen if row[0] == 'research_industry')
        self.assertIn('natural dog treats', prompt)
        for private in ('Acme', 'acme.test', 'Ann', 'Owner', 'Sells supplies online', '2026', 'Website Closers'):
            self.assertNotIn(private, prompt + kwargs['system'])
        self.assertFalse(kwargs['confidential'])

    def test_research_runs_once_per_deal(self):
        self.run_research()
        outcome, read = self.run_research()
        read.assert_not_called()
        self.assertEqual([task for task, _, _ in self.seen], ['research_website', 'research_industry', *['research_industry'] * 2])  # facts, then sales and surveys to compare
        self.assertEqual(self.deal.research_items.count(), 3)
        self.assertEqual(outcome['message'], '')  # nothing new to report

    def test_a_part_that_ran_is_not_run_again_even_when_it_found_nothing(self):
        self.run_research(website={'findings': [], 'topics': ['natural dog treats']}, industry={'findings': []})
        _, read = self.run_research()
        read.assert_not_called()
        self.assertEqual([task for task, _, _ in self.seen], ['research_website', 'research_industry', *['research_industry'] * 2])  # facts, then sales and surveys to compare

    def test_a_new_website_or_industry_is_researched_again(self):
        self.run_research()
        Deal.objects.filter(id=self.deal.id).update(website='acme-treats.test')
        self.deal.refresh_from_db()
        _, read = self.run_research()
        read.assert_called_once_with('acme-treats.test')
        Deal.objects.filter(id=self.deal.id).update(industry='Pet Supplies')
        self.deal.refresh_from_db()
        self.run_research()
        self.assertEqual([task for task, _, _ in self.seen],
                         ['research_website', 'research_industry', *['research_industry'] * 2, 'research_website', 'research_industry'])

    def test_the_industry_search_is_always_fresh(self):
        self.run_research()
        kwargs = next(kwargs for task, _, kwargs in self.seen if task == 'research_industry')
        self.assertFalse(kwargs['use_cache'])  # a cached search would give its findings the wrong retrieval date

    def test_an_unreadable_website_still_leads_to_industry_research(self):
        outcome, _ = self.run_research(pages=[], error='acme.test could not be reached (timeout).')
        self.assertIn('could not be reached', outcome['message'])
        self.assertEqual(list(self.deal.research_items.values_list('statement', flat=True)), [MARKET])
        website_prompt = next(prompt for task, prompt, _ in self.seen if task == 'research_website')
        self.assertNotIn('PAGES', website_prompt)  # nothing to quote: only the industry topics are asked for

    def test_a_website_that_could_not_be_read_is_tried_again(self):
        self.run_research(pages=[], error='acme.test could not be reached (timeout).')
        _, read = self.run_research()
        read.assert_called_once()
        self.assertEqual(set(self.deal.research_items.values_list('statement', flat=True)), {TREATS, SHIPPING, MARKET})
        self.assertEqual([task for task, _, _ in self.seen], ['research_website', 'research_industry', *['research_industry'] * 2, 'research_website'])

    def test_industry_research_that_cannot_run_is_reported_kept_facts_stay_and_it_is_tried_again(self):
        outcome, _ = self.run_research(industry=AiBlocked("OpenAI's rate limit was reached."))
        self.assertIn('rate limit', outcome['message'])
        self.assertEqual(set(self.deal.research_items.values_list('statement', flat=True)), {TREATS, SHIPPING})
        _, read = self.run_research()
        read.assert_not_called()  # the website part is done
        task, prompt, _ = self.seen[-1]
        self.assertEqual(task, 'research_industry')
        self.assertIn('natural dog treats', prompt)  # the topics the first run found
        self.assertEqual(self.deal.research_items.count(), 3)

    def test_without_a_website_only_the_industry_is_researched(self):
        Deal.objects.filter(id=self.deal.id).update(website='')
        self.deal.refresh_from_db()
        outcome, read = self.run_research()
        read.assert_not_called()
        self.assertIn('No website was entered', outcome['message'])
        self.assertEqual(list(self.deal.research_items.values_list('statement', flat=True)), [MARKET])

    def test_company_facts_are_only_those_found_on_the_company_website(self):
        buyers = {'topic': 'customers', 'statement': 'Buyers increasingly purchase dog treats online.',
                  'quote': 'The US dog treat market grew 8% in 2025, led by online sales', 'url': 'https://market.test/report'}
        self.run_research(industry={'findings': [buyers]})
        self.assertTrue(self.deal.research_items.filter(statement=buyers['statement']).exists())
        facts = auto_research.company_facts(self.deal)
        self.assertIn(TREATS, facts)
        self.assertIn(SHIPPING, facts)
        self.assertNotIn(buyers['statement'], facts)  # about the market, not the company

    def test_markdown_emphasis_is_not_kept_in_quotes(self):
        pages = [{'url': 'https://market.test/report', 'text': 'L4: The market was **worth $9 billion** in 2025.'}]
        worth = {'topic': 'market', 'statement': 'The market was worth $9 billion in 2025.',
                 'quote': 'The market was **worth $9 billion** in 2025', 'url': 'https://market.test/report'}
        self.run_research(industry={'findings': [worth]}, industry_pages=pages)
        self.assertEqual(self.deal.research_items.get(topic='market').quote, 'The market was worth $9 billion in 2025')

    def test_web_search_pages_without_text_are_read_by_the_server_before_the_quote_check(self):
        cited = [{'url': 'https://market.test/report', 'text': ''}]
        fetched = {'url': 'https://market.test/report', 'title': 'Report',
                   'text': 'The US dog treat market grew 8% in 2025, led by online sales.'}
        reply = {'findings': [dict(INDUSTRY_REPLY['findings'][0], url='https://market.test/report?utm_source=openai'),
                              {'topic': 'market', 'statement': 'The market is worth $9 billion.',
                               'quote': 'The market is worth $9 billion.', 'url': 'https://gone.test/page'}]}

        def read_page(url):
            if 'gone.test' in url:
                raise auto_research.SiteError('gone.test could not be reached.')
            return fetched

        with mock.patch('deals.auto_research.read_page', side_effect=read_page) as reader:
            self.run_research(industry=reply, industry_pages=cited)
        self.assertEqual(sorted(c.args[0] for c in reader.call_args_list),
                         ['https://gone.test/page', 'https://market.test/report'])  # each cited page once, tracking removed
        market = self.deal.research_items.get(topic='market')
        self.assertEqual((market.statement, market.source_url), (MARKET, 'https://market.test/report'))

    def test_research_needs_a_real_ai_provider_and_can_be_switched_off(self):
        self.assertFalse(auto_research.enabled())  # tests run on the development stand-in
        with override_settings(AI_PROVIDERS_ENABLED=['openai'], OPENAI_API_KEY='key'):
            self.assertTrue(auto_research.enabled())
            with override_settings(AI_RESEARCH=False):
                self.assertFalse(auto_research.enabled())


class ComparableTest(ApiTestBase):
    """Figures for the market table: read on the page, or marked for the broker when the page refuses to be read."""
    URL = 'https://trade.example/hot-drinks'
    ROWS = [{'name': 'Hot drinks category', 'sales': '$1.9 billion', 'quote': 'Hot drinks sold $1.9 billion.'}, {'name': 'Alpine', 'sales': '$400 million', 'quote': 'Alpine took $400 million.'}]
    TABLE = {'url': URL, 'basis': 'US retail, year to June 2030', 'source': 'Example Data', 'rows': ROWS}

    def test_rows_of_a_page_that_refuses_reading_are_kept_for_the_broker_with_low_confidence(self):
        self.sign_in()
        deal = Deal.objects.get(id=self.create_deal()['_id'])
        self.assertEqual(auto_research.comparable_findings([dict(self.TABLE)], [], set()), [])
        kept = auto_research.comparable_findings([dict(self.TABLE)], [], set(), {auto_research.address(self.URL)})
        self.assertEqual(len(kept), 2)
        auto_research.save(deal, kept, {auto_research.address(self.URL)})
        items = list(deal.research_items.filter(source_url=self.URL))
        self.assertEqual({(i.confidence, i.verified_at) for i in items}, {('low', None)})
        from collateral.market import market_of
        from deals.research import serialize_item

        self.assertTrue(serialize_item(items[0])['unread'])
        self.assertEqual(market_of(deal), {})  # nothing reaches a CIM before a broker has ticked it

    def test_a_figure_that_is_not_in_its_quote_is_dropped_even_then(self):
        rows = [self.ROWS[0], {**self.ROWS[1], 'sales': '$450 million'}]
        self.assertEqual(auto_research.comparable_findings([{**self.TABLE, 'rows': rows}], [], set(), {auto_research.address(self.URL)}), [])

    def test_a_pdf_report_is_read(self):
        import pymupdf

        document = pymupdf.open()
        document.new_page().insert_text((72, 72), 'Hot drinks sold $1.9 billion.')
        with mock.patch('deals.website.fetch', return_value=('https://trade.example/report.pdf', 200, {'content-type': 'application/pdf'}, document.tobytes())), \
                mock.patch('deals.website.robots_for', return_value=None), mock.patch('deals.website.allowed', return_value=True), mock.patch('deals.website.public_address'):
            from deals.website import read_page

            self.assertIn('$1.9 billion', read_page('https://trade.example/report.pdf')['text'])
