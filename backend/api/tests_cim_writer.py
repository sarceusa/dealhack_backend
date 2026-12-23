"""The CIM's AI writer (Track B4): each narrative page gets a takeaway headline and buyer-facing text, written only from
the seller's buyer-ready answers, verified research, the deal's facts and figures the code computed. Code checks every
reply before it is used (figures, internal wording, room on the slide); a page the AI could not write keeps its draft
and the version carries a Major finding that says so. The writing is a background job with visible progress."""
import json
from unittest import mock

from django.utils import timezone

from collateral.blocks import TEMPLATES
from collateral import writer
from collateral.blocks import BlockError, clean_page
from collateral.models import CimVersion
from dealhack.tasks import SLOW_KINDS
from deals.models import Deal, ResearchItem
from operations.ai import AiBlocked, MockProvider, OpenAIProvider
from operations.models import AiCall, Job

from .tests_cim import fake_renders
from .tests_cim_outline import OutlineTestBase, deck_of

# In writing order: the pages in deck order, the introduction (executive summary) last.
NARRATIVE = ['investment-highlights', 'business-overview', 'products-services', 'customers-market', 'operations-team',
             'growth-opportunities', 'reason-for-sale-transition', 'executive-summary']
MATERIAL = ('Revenue (2025): $1.2M. SDE (2025): $350K. Gross margin (2025): 58.3%. Asking price: $1,500,000. '
            'Founded in 2016 as an online store.')
CARDS = [{'title': 'Online store', 'text': 'Founded in 2016 as an online store.'},
         {'title': 'Healthy margins', 'text': 'Gross margin (2025) was 58.3%.'},
         {'title': 'Profitable', 'text': 'Revenue (2025) reached $1.2M with SDE of $350K.'}]


def composed(template='grid', lede='An established online store', cards=None, **extra):
    return json.dumps({'template': template, 'lede': lede, 'headline': extra.pop('headline', ''),
                       'paragraphs': extra.pop('paragraphs', []), 'cards': CARDS if cards is None else cards,
                       'stats': extra.pop('stats', []), 'steps': extra.pop('steps', []), 'table': extra.pop('table', None),
                       'takeaway': extra.pop('takeaway', {'label': 'Investment case', 'text': 'A profitable online store.'}),
                       'sources': extra.pop('sources', [])})


def card(text, title='A point'):
    return [{'title': title, 'text': text}, *CARDS[1:]]


class ReplyCheckTest(OutlineTestBase):
    """Code checks on one composed reply of the writer (D85)."""

    def problem(self, text, templates=('grid',), **kwargs):
        return writer.reply_problem(text, kwargs.pop('material', MATERIAL), templates=templates, **kwargs)

    def test_a_usable_reply(self):
        self.assertIsNone(self.problem(composed()))

    def test_a_figure_not_in_the_inputs_is_refused_in_any_module(self):
        self.assertIn('$2.5M', self.problem(composed(cards=card('Revenue reached $2.5M last year.'))))
        self.assertIn('$2.5M', self.problem(composed(takeaway={'label': 'Scale', 'text': 'A $2.5M business.'})))
        stats = [{'value': '14', 'label': 'Employees', 'note': ''}, {'value': '$1.2M', 'label': 'Revenue', 'note': '2025'},
                 {'value': '58.3%', 'label': 'Gross margin', 'note': '2025'}]
        self.assertIn('14', self.problem(composed('stats-cards', stats=stats, cards=CARDS[:2]), ('stats-cards',)))

    def test_figures_written_another_way_are_accepted(self):
        text = 'Revenue reached $1.2 million with a 58% gross margin; the asking price is $1.5M. SDE was $350,000.'
        self.assertIsNone(self.problem(composed(cards=card(text))))

    def test_a_number_the_facts_write_in_words_may_be_written_in_figures(self):
        material = 'Ninety days of training. Twenty-five retail partners. Three full-time staff. Fifteen products.'
        cards = [{'title': 'Support', 'text': '90 days of training; 25 retail partners.'},
                 {'title': 'Team', 'text': '3 full-time staff.'}, {'title': 'Range', 'text': '15 products.'}]
        self.assertIsNone(self.problem(composed(cards=cards, takeaway=None), material=material))
        self.assertIn('91', self.problem(composed(cards=[{'title': 'Support', 'text': '91 days of training.'}, *cards[1:]],
                                                  takeaway=None), material=material))

    def test_internal_wording_is_refused(self):
        for text in ('According to the Seller Interview, sales grow.', 'The financial review shows steady results.',
                     'As an AI, I cannot confirm this.', 'The seller confirmed this answer.', 'Revenue is [TBD].'):
            with self.subTest(text=text):
                self.assertIn('internal', self.problem(composed(cards=card(text))))
        self.assertIn('internal', self.problem(composed(lede='What the seller confirmed')))

    def test_the_template_and_its_counts_follow_the_page(self):
        self.assertIn('one of grid', self.problem(composed('flow')))
        self.assertIn('give 3 to 6 cards', self.problem(composed(cards=CARDS[:2])))
        self.assertIn('no steps', self.problem(composed(steps=CARDS)))
        self.assertIn('lede', self.problem(composed(lede='')))
        table = {'columns': ['Dimension', 'The company'], 'rows': [['Channel', 'Online store']]}
        self.assertIn('2 to 4 columns and 2 to 7 rows', self.problem(composed('compare', table=table, cards=[]), ('compare',)))

    def test_text_too_long_for_its_card_is_refused(self):
        long = ' '.join(['Outdoor gear sells well online.'] * 60)
        self.assertIn('too long for the slide', self.problem(composed(cards=card(long))))

    def test_the_introduction_has_a_short_headline_and_opens_with_the_presenter(self):
        intro = dict(paragraphs=['Website Closers presents Acme Supplies, an online store founded in 2016.'],
                     headline='An established online store', cards=[{'title': t, 'text': 'Repeat customers return.'} for t in ('Loyal buyers', 'Own brand', 'Light workload')],
                     stats=[{'value': '2016', 'label': 'Founded'}, {'value': 'Online', 'label': 'Store'}, {'value': 'Repeat', 'label': 'Customers'}], takeaway=None)
        self.assertIsNone(self.problem(composed('feature', **intro), ('feature',), presenter='Website Closers'))
        self.assertIn('about 12 words', self.problem(composed('feature', **{**intro, 'headline': 'A long headline ' * 9}),
                                                     ('feature',)))
        self.assertIn('presents', self.problem(composed('feature', **{**intro, 'paragraphs': ['An online store.']}),
                                               ('feature',), presenter='Website Closers'))

    def test_a_reply_that_is_not_the_expected_json_is_refused(self):
        for text in ('Not JSON at all', json.dumps({'headline': 'x'}), json.dumps({'template': 'grid'})):
            with self.subTest(text=text):
                self.assertIsNotNone(self.problem(text))

    def test_the_reply_is_tidied_into_the_page_text(self):
        parsed = writer.parse_reply(composed(lede='**In‑house** design.', cards=[
            {'title': '**Loyal customers.**', 'text': 'A two‐year warranty. About 38% of revenue.'}]))
        self.assertEqual(parsed['lede'], 'In-house design')
        self.assertEqual(parsed['modules']['cards'], [{'title': 'Loyal customers', 'text': 'A two-year warranty. About 38% of revenue.'}])
        self.assertEqual(parsed['body'], '## Cards\n• Loyal customers: A two-year warranty. About 38% of revenue.\n\n'
                                         '## Takeaway\nInvestment case: A profitable online store.')

    def test_the_instructions_ask_for_a_composed_investment_bank_page(self):
        for words in ('presents', 'page.templates', '"takeaway"', '"lede"', 'past tense', 'missing, unknown or unspecified',
                      'page.focus', 'never a wall of text'):
            self.assertIn(words, writer.SYSTEM)


class PageFieldsTest(OutlineTestBase):
    def test_a_page_keeps_its_headline_and_the_research_it_cites(self):
        item = '5b1c1f9e-1b5e-4c5a-9a55-3d1f7a2e9c01'
        page = clean_page({'title': 'Customers', 'body': 'Campers.', 'headline': '  Loyal campers  ',
                           'researchItemIds': [item]}, 1)
        self.assertEqual((page['headline'], page['research_item_ids']), ('Loyal campers', [item]))
        stored = clean_page({'title': 'Customers', 'body': 'Campers.', 'research_item_ids': [item]}, 1)
        self.assertEqual(stored['research_item_ids'], [item])
        self.assertNotIn('headline', clean_page({'title': 'Customers', 'body': 'Campers.', 'headline': ' '}, 1))
        with self.assertRaises(BlockError):
            clean_page({'title': 'Customers', 'body': 'Campers.', 'researchItemIds': ['not-an-id']}, 1)


class WriterTestBase(OutlineTestBase):
    def deal_row_now(self):
        return Deal.objects.get(id=self.deal['_id'])

    def findings(self):
        return [(f['severity'], f['status'], f['message'][:160]) for f in
                self.client.get(self.url).json()['deal']['cim']['findings'] if f['status'] == 'open']

    def pages(self, cim):
        return {p['key']: p for p in cim['pages']}

    def capture(self):
        """Patch the mock provider to record (task type, prompt) of every call."""
        seen, original = [], MockProvider.complete

        def complete(provider, model, system, prompt, task_type):
            seen.append((task_type, prompt))
            return original(provider, model, system, prompt, task_type)
        return seen, mock.patch.object(MockProvider, 'complete', complete)


WRITING = ('cim_write', 'cim_write_key')  # the pages a buyer decides on use the stronger tier (D88)


class WriterTest(WriterTestBase):
    def test_each_narrative_page_is_composed_with_a_template_and_a_lede(self):
        self.make_ready()
        cim = self.draft()
        pages = self.pages(cim)
        for key in NARRATIVE:
            with self.subTest(key=key):
                # a page with a picture placed is a photo page (D85)
                self.assertIn(pages[key]['template'], TEMPLATES, pages[key])
                self.assertTrue(pages[key]['lede'], pages[key])
        self.assertEqual(pages['executive-summary']['template'], 'feature')
        self.assertTrue(pages['executive-summary']['headline'])
        self.assertIn('## ', pages['business-overview']['body'])  # cards or steps, not a wall of text
        self.assertIn('Founded in 2016 as an online store', pages['business-overview']['body'])
        for key in ('financial-summary', 'revenue-and-margins', 'profit-and-loss', 'qa-about-the-business'):
            self.assertFalse(pages[key].get('headline'), key)  # figures and the appendix are not written by the AI
        calls = AiCall.objects.filter(task_type__in=WRITING, deal_id=self.deal['_id'])
        self.assertEqual(calls.count(), len(NARRATIVE))
        self.assertEqual(AiCall.objects.filter(task_type='cim_storyline', deal_id=self.deal['_id']).count(), 1)
        job = Job.objects.get(kind='cim_write', deal_id=self.deal['_id'])
        self.assertEqual(job.checkpoint['written'], NARRATIVE)
        self.assertEqual([f for f in cim['findings'] if 'AI writer' in f['message']], [])

    def test_the_writer_gets_buyer_ready_answers_and_computed_figures_only(self):
        self.make_ready()
        seen, patch = self.capture()
        with patch:
            self.draft()
        prompts = {json.loads(p.split('\n', 1)[1])['page']['title']: p for t, p in seen if t in WRITING}
        self.assertEqual(len(prompts), len(NARRATIVE))
        self.assertFalse([t for t, p in prompts.items() if 'AI GUESS' in p])  # an unconfirmed suggestion
        self.assertIn('Campers and hikers across the US.', prompts['Customers & Market'])
        self.assertNotIn('Campers and hikers', prompts['Reason for Sale & Transition'])
        self.assertIn('$1.2M', prompts['Executive Summary'])  # the revenue the code computed, as on the key-figure tile
        self.assertNotIn('$1.2M', prompts['Customers & Market'])  # figures only where a buyer expects them
        summary = json.loads(prompts['Executive Summary'].split('\n', 1)[1])
        self.assertEqual(len(summary['pages']), len(NARRATIVE) - 1)  # it summarises the pages written before it

    def test_verified_research_is_given_and_cited_and_unverified_research_is_not(self):
        self.make_ready()
        deal = self.deal_row_now()
        verified = ResearchItem.objects.create(deal=deal, topic='customers', statement='Camping participation keeps rising.',
                                               verified_at=timezone.now(), verified_by=self.broker)
        ResearchItem.objects.create(deal=deal, topic='customers', statement='UNVERIFIED claim about hikers.')
        seen, patch = self.capture()
        with patch:
            cim = self.draft()
        self.assertFalse([p for t, p in seen if 'UNVERIFIED' in p])
        pages = self.pages(cim)
        stored = {p.get('key'): p for p in CimVersion.objects.get(number=1).pages}
        self.assertEqual(stored['customers-market']['research_item_ids'], [str(verified.id)])
        self.assertEqual(pages['customers-market']['researchItemIds'], [str(verified.id)])
        self.assertIn('Camping participation keeps rising.', pages['customers-market']['body'])
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 200, self.findings())

    def test_growth_is_numbered_cards_and_the_introduction_opens_with_the_brand_beside_its_figures(self):
        self.make_ready()
        seen, patch = self.capture()
        with patch:
            cim = self.draft()
        prompts = {json.loads(p.split('\n', 1)[1])['page']['title']: json.loads(p.split('\n', 1)[1]) for t, p in seen
                   if t in WRITING}
        self.assertIn('compare', prompts['Growth Opportunities']['page']['templates'])  # an initiative matrix (D88)
        self.assertEqual(prompts['Growth Opportunities']['page']['table']['columns'][0], 'Initiative')
        self.assertTrue(prompts['Growth Opportunities']['story']['thesis'])
        self.assertEqual(prompts['Executive Summary']['presenter'], self.deal_row_now().organization.name)
        facts = [f['answer'] for f in prompts['Executive Summary']['facts']]
        self.assertIn('$1,500,000', facts)  # the code's snapshot facts (the asking price) are facts of the introduction
        stored = {p.get('key'): p for p in CimVersion.objects.get(number=1).pages}
        self.assertTrue(stored['growth-opportunities']['numbered'])
        intro = stored['executive-summary']
        self.assertTrue(intro['body'].startswith(f'{self.deal_row_now().organization.name} presents'))
        self.assertTrue(intro['snapshot'])  # the facts column of the opening page
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 200, self.findings())

    def test_verified_market_research_gets_its_own_page_with_its_sources(self):
        self.make_ready()
        deal = self.deal_row_now()
        for statement, url in (('The US camping gear market is growing.', 'https://www.example-research.test/camping'),
                               ('Online sales of outdoor gear keep rising.', 'https://stats.example.gov/outdoor')):
            ResearchItem.objects.create(deal=deal, topic='market', statement=statement, source_url=url,
                                        verified_at=timezone.now(), verified_by=self.broker)
        cim = self.draft()
        stored = {p.get('key'): p for p in CimVersion.objects.get(number=1).pages}
        page = stored['industry-market']
        self.assertEqual((page['title'], page['section']), ('Industry & Market', 'Company Overview'))
        self.assertEqual(page['sources_note'], 'Sources: example-research.test; stats.example.gov')
        self.assertEqual(self.pages(cim)['industry-market']['sourcesNote'], page['sources_note'])

    def test_the_lede_is_the_slides_title_under_the_pages_topic_with_the_modules_below_it(self):
        self.make_ready()
        cim = self.draft()
        page = self.pages(cim)['business-overview']
        slide = deck_of(1).slides[page['slide']]
        lede = next(s for s in slide.shapes if s.has_text_frame and s.text_frame.text == page['lede'])
        topic = next(s for s in slide.shapes if s.has_text_frame and s.text_frame.text.lower() == page['title'].lower())
        first = page['body'].split('\n')[1].lstrip('• ').partition(': ')[2]  # the first card's or step's text
        module = next(s for s in slide.shapes if s.has_text_frame and first in s.text_frame.text)
        self.assertLess(topic.top, lede.top)
        self.assertLess(lede.top, module.top)

    def test_headline_and_citations_survive_an_unchanged_save_and_a_revision(self):
        self.make_ready()
        cim = self.draft()
        sent = [{k: p[k] for k in ('title', 'body', 'key', 'section', 'layout', 'blocks', 'headline', 'researchItemIds',
                                   'points', 'snapshot', 'sourcesNote', 'template', 'lede', 'numbered')
                 if p.get(k)} for p in cim['pages']]
        with fake_renders():
            same = self.send('patch', f'{self.url}/cim', {'pages': sent})
        self.assertIn('No changes', same.json()['notice'])
        number = [p['key'] for p in cim['pages']].index('products-services') + 1
        with fake_renders():
            revised = self.send('post', f'{self.url}/cim/revisions', {'instruction': 'Mention the camping range', 'page': number})
        self.assertEqual(revised.status_code, 200, revised.content)
        page = self.pages(revised.json()['deal']['cim'])['products-services']
        self.assertEqual((page['template'], page['lede']), (self.pages(cim)['products-services']['template'],
                                                             self.pages(cim)['products-services']['lede']))
        self.assertIn('Mock revision applied', page['body'])


class WriterFallbackTest(WriterTestBase):
    def test_a_page_the_ai_cannot_write_keeps_its_draft_with_a_major_finding(self):
        self.make_ready()
        original = MockProvider.complete

        def complete(provider, model, system, prompt, task_type):
            if task_type == 'cim_write' and '"title": "Customers & Market"' in prompt:  # invents a figure every time
                return composed(cards=card('Customers spend $9.9M a year.')), 10, 10
            return original(provider, model, system, prompt, task_type)

        with mock.patch.object(MockProvider, 'complete', complete):
            cim = self.draft()
        pages = self.pages(cim)
        self.assertFalse(pages['customers-market']['template'])
        self.assertTrue(pages['customers-market']['body'].startswith('• Campers and hikers'))  # the draft: answers only
        self.assertTrue(pages['products-services']['template'])  # the other pages are written
        found = [f for f in cim['findings'] if 'AI writer' in f['message']]
        self.assertEqual(len(found), 1, cim['findings'])
        self.assertEqual(found[0]['severity'], 'major')
        self.assertIn('Customers & Market', found[0]['message'])
        self.assertEqual(found[0]['page'], [p['key'] for p in cim['pages']].index('customers-market') + 1)
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 409)
        waived = self.send('post', f"{self.url}/cim/findings/{found[0]['_id']}/waive",
                           {'reason': 'The broker rewrote this page by hand.'})
        self.assertEqual(waived.status_code, 200, waived.content)
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 200)

    def test_when_the_ai_cannot_run_the_draft_is_saved_with_one_finding(self):
        self.make_ready()
        blocked = AiBlocked("OpenAI's rate limit was reached. Try again in a few minutes.")
        with mock.patch('collateral.writer.ai_complete', side_effect=blocked):
            cim = self.draft()
        pages = self.pages(cim)
        # The drafts: plain answers, and the numbers page drawn from the approved figures by code.
        self.assertTrue(all(not pages[key].get('headline') for key in NARRATIVE))
        self.assertTrue(pages['business-overview']['body'].startswith('• Founded in 2016 as an online store.'))
        found = [f for f in cim['findings'] if 'AI writer' in f['message']]
        self.assertEqual(len(found), 1, cim['findings'])
        self.assertIn('rate limit', found[0]['message'])
        # Pages are named in page order (the Executive Summary is written last but is page 1).
        self.assertRegex(found[0]['message'], r'could not write page 1 \(Executive Summary\), page \d')
        self.assertEqual(cim['writer']['state'], 'done')


class WriterJobTest(WriterTestBase):
    def test_the_writer_and_the_automatic_draft_run_in_the_background(self):
        self.assertTrue({'cim_write', 'cim_autodraft'} <= SLOW_KINDS)
        self.assertIn('cim_write', OpenAIProvider.MAX_TOKENS)

    def test_progress_with_the_15_minute_target(self):
        self.make_ready()
        cim = self.client.get(self.url).json()['deal']['cim']
        self.assertEqual(cim['writer']['state'], 'off')
        job = Job.objects.create(kind='cim_write', idempotency_key='cim-write:test', deal_id=self.deal['_id'],
                                 status=Job.Status.RUNNING, started_at=timezone.now(),
                                 checkpoint={'step': 'writing', 'done': 2, 'total': 7, 'page': 'Customers & Market'})
        state = self.client.get(self.url).json()['deal']['cim']['writer']
        self.assertEqual((state['state'], state['step'], state['done'], state['total'], state['page']),
                         ('running', 'writing', 2, 7, 'Customers & Market'))
        self.assertEqual(state['targetMinutes'], 15)
        self.assertEqual(state['startedAt'], job.created_at.isoformat())
        refused = self.send('post', f'{self.url}/cim/draft')
        self.assertEqual(refused.status_code, 409)
        self.assertIn('being written', refused.json()['error'])

    def test_a_finished_run_reports_what_it_wrote(self):
        self.make_ready()
        cim = self.draft()
        state = cim['writer']
        self.assertEqual((state['state'], state['done'], state['total'], state['version']),
                         ('done', len(NARRATIVE), len(NARRATIVE), 1))
        self.assertTrue(state['finishedAt'])

    def test_the_automatic_first_draft_is_written_by_the_ai(self):
        from django.test import override_settings

        from collateral import cim as cim_service

        with override_settings(CIM_AUTODRAFT=True), fake_renders():
            self.make_ready()
            deal = self.deal_row_now()
            self.assertIsNone(cim_service.queue_autodraft(deal))  # already queued and run by the approval
        version = CimVersion.objects.get(deal_id=self.deal['_id'])
        written = [p.get('lede') for p in version.pages if p.get('key') in NARRATIVE]
        self.assertEqual(len(written), len(NARRATIVE))
        self.assertTrue(all(written))
