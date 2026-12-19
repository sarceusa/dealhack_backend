"""The CIM's AI writer (Track B4): each narrative page gets a takeaway headline and buyer-facing text, written only from
the seller's buyer-ready answers, verified research, the deal's facts and figures the code computed. Code checks every
reply before it is used (figures, internal wording, room on the slide); a page the AI could not write keeps its draft
and the version carries a Major finding that says so. The writing is a background job with visible progress."""
import json
from unittest import mock

from django.utils import timezone

from collateral import writer
from collateral.blocks import BlockError, clean_page
from collateral.models import CimVersion
from dealhack.tasks import SLOW_KINDS
from deals.models import Deal, ResearchItem
from operations.ai import AiBlocked, MockProvider, OpenAIProvider
from operations.models import AiCall, Job

from .tests_cim import fake_renders
from .tests_cim_outline import OutlineTestBase, deck_of

NARRATIVE = ['business-overview', 'products-services', 'customers-market', 'operations-team', 'growth-opportunities',
             'reason-for-sale-transition', 'executive-summary']  # in writing order: the executive summary last
MATERIAL = ('Revenue (2025): $1.2M. SDE (2025): $350K. Gross margin (2025): 58.3%. Asking price: $1,500,000. '
            'Founded in 2016 as an online store.')


def reply(headline='A focused online retailer', paragraphs=('Sells outdoor gear online.',), bullets=(), sources=()):
    return json.dumps({'headline': headline, 'paragraphs': list(paragraphs), 'bullets': list(bullets), 'sources': list(sources)})


class ReplyCheckTest(OutlineTestBase):
    """Code checks on one reply of the writer (no database needed, but the base class sets up settings)."""

    def test_a_usable_reply(self):
        self.assertIsNone(writer.reply_problem(reply(), MATERIAL))

    def test_a_figure_not_in_the_inputs_is_refused(self):
        problem = writer.reply_problem(reply(paragraphs=['Revenue reached $2.5M last year.']), MATERIAL)
        self.assertIn('$2.5M', problem)

    def test_figures_written_another_way_are_accepted(self):
        text = 'Revenue reached $1.2 million with a 58% gross margin; the asking price is $1.5M. SDE was $350,000.'
        self.assertIsNone(writer.reply_problem(reply(paragraphs=[text]), MATERIAL))

    def test_plain_numbers_must_come_from_the_inputs(self):
        self.assertIsNone(writer.reply_problem(reply(paragraphs=['Founded in 2016.']), MATERIAL))
        self.assertIn('12', writer.reply_problem(reply(paragraphs=['The company employs 12 people.']), MATERIAL))
        self.assertIn('12', writer.reply_problem(reply(headline='12 years of growth'), MATERIAL))

    def test_a_number_the_facts_write_in_words_may_be_written_in_figures(self):
        # Seen with a real model: the facts said "Ninety days of training", the page said "90 days".
        material = 'Ninety days of training. Twenty-five retail partners. Three full-time staff. Fifteen products.'
        text = 'The seller offers 90 days of training; 25 retail partners stock the range; 3 staff; 15 products.'
        self.assertIsNone(writer.reply_problem(reply(paragraphs=[text]), material))
        self.assertIn('91', writer.reply_problem(reply(paragraphs=['The seller offers 91 days of training.']), material))

    def test_internal_wording_is_refused(self):
        for text in ('According to the Seller Interview, sales grow.', 'The financial review shows steady results.',
                     'As an AI, I cannot confirm this.', 'The seller confirmed this answer.', 'Revenue is [TBD].'):
            with self.subTest(text=text):
                self.assertIn('internal', writer.reply_problem(reply(paragraphs=[text]), MATERIAL))

    def test_text_too_long_for_the_slide_is_refused(self):
        long = ' '.join(['Outdoor gear sells well online.'] * 90)  # about 450 words: more than a slide holds at 13 pt
        self.assertIn('too long', writer.reply_problem(reply(paragraphs=[long]), MATERIAL))
        medium = ' '.join(['Outdoor gear sells well online.'] * 60)  # fits the full width, not the column beside a picture
        self.assertIsNone(writer.reply_problem(reply(paragraphs=[medium]), MATERIAL))
        self.assertIn('too long', writer.reply_problem(reply(paragraphs=[medium]), MATERIAL, pictured=True))

    def test_the_headline_is_one_short_line(self):
        self.assertIn('headline', writer.reply_problem(reply(headline=''), MATERIAL))
        self.assertIn('headline', writer.reply_problem(reply(headline='A very long headline ' * 8), MATERIAL))
        # Models count words, not characters (seen: 110 characters, then 103 after being told): the limit is given in
        # words too, in the instructions and in the refusal the retry passes on.
        self.assertIn('12 words', writer.SYSTEM)
        # Seen with a real model: bullets that repeat the paragraph above them on half the pages.
        self.assertIn('never repeat the paragraphs as bullets', writer.SYSTEM)
        self.assertIn('about 12 words', writer.reply_problem(reply(headline='A very long headline ' * 8), MATERIAL))

    def test_a_reply_that_is_not_the_expected_json_is_refused(self):
        for text in ('Not JSON at all', json.dumps({'headline': 'x'}), json.dumps({'headline': 'x', 'paragraphs': []})):
            with self.subTest(text=text):
                self.assertIsNotNone(writer.reply_problem(text, MATERIAL))

    def test_the_reply_is_tidied_into_a_headline_and_page_text(self):
        parsed = writer.parse_reply(reply(headline='**Loyal customers.**', paragraphs=['First point.', ' ', 'Second point.'],
                                          bullets=['- Repeat buyers', '• Low returns']))
        self.assertEqual(parsed['headline'], 'Loyal customers')
        self.assertEqual(parsed['body'], 'First point.\n\nSecond point.\n\n• Repeat buyers\n• Low returns')
        # A headline cut short (as the mock cuts a long first sentence) never ends on a comma or the like.
        for cut in ('Eleven products, four lanterns,', 'Eleven products, four lanterns;', 'Eleven products, four lanterns: ',
                    'Eleven products, four lanterns —'):
            with self.subTest(cut=cut):
                self.assertEqual(writer.parse_reply(reply(headline=cut))['headline'], 'Eleven products, four lanterns')


    def test_typographic_hyphens_and_spaces_become_plain_ones(self):
        # Models write non-breaking hyphens and narrow or non-breaking spaces; pages keep plain characters, which every
        # font has and which edit, search and check like the facts.
        parsed = writer.parse_reply(reply(headline='In‑house design and a 48,000‑subscriber list',
                                          paragraphs=['A two‐year warranty. About 38% of revenue.'],
                                          bullets=['Non‑stop support']))
        self.assertEqual(parsed['headline'], 'In-house design and a 48,000-subscriber list')
        self.assertEqual(parsed['body'], 'A two-year warranty. About 38% of revenue.\n\n• Non-stop support')


class StructuredReplyTest(OutlineTestBase):
    """Investment-bank pages (D79): numbered points on the highlights and growth pages, the Executive Summary's
    snapshot rows, both checked like the text."""

    POINTS = [{'title': 'Repeat customers', 'text': 'Founded in 2016 as an online store with a loyal base.'},
              {'title': 'Healthy margins', 'text': 'Gross margin (2025) was 58.3%.'},
              {'title': 'Room to grow', 'text': 'Revenue (2025) reached $1.2M with SDE of $350K.'}]

    def points_reply(self, points=None, headline='Three reasons to own the business'):
        return json.dumps({'headline': headline, 'paragraphs': [], 'points': self.POINTS if points is None else points,
                           'sources': []})

    def test_a_points_reply_becomes_numbered_points(self):
        self.assertIsNone(writer.reply_problem(self.points_reply(), MATERIAL, points=True))
        parsed = writer.parse_reply(self.points_reply(), points=True)
        self.assertEqual(parsed['points'], self.POINTS)
        self.assertEqual(parsed['body'].split('\n')[0], '• Repeat customers: Founded in 2016 as an online store with a loyal base.')

    def test_points_are_checked_like_text(self):
        bad = [*self.POINTS[:2], {'title': 'Fast growth', 'text': 'Revenue doubled to $2.5M.'}]
        self.assertIn('$2.5M', writer.reply_problem(self.points_reply(bad), MATERIAL, points=True))
        self.assertIn('three to six', writer.reply_problem(self.points_reply(self.POINTS[:2]), MATERIAL, points=True))
        long = [*self.POINTS[:2], {'title': 'Room to grow', 'text': ' '.join(['Outdoor gear sells well online.'] * 40)}]
        self.assertIn('too long', writer.reply_problem(self.points_reply(long), MATERIAL, points=True))
        internal = [*self.POINTS[:2], {'title': 'Seller confirmed', 'text': 'The seller confirmed this answer.'}]
        self.assertIn('internal', writer.reply_problem(self.points_reply(internal), MATERIAL, points=True))

    def test_snapshot_rows_are_short_facts_from_the_inputs(self):
        good = json.dumps({'headline': 'An online outdoor retailer', 'paragraphs': ['Sells outdoor gear online.'],
                           'snapshot': [{'label': 'Founded', 'value': '2016'}, {'label': 'Model', 'value': 'Online store'}]})
        self.assertIsNone(writer.reply_problem(good, MATERIAL, snapshot=True))
        self.assertEqual(writer.parse_reply(good)['snapshot'], [['Founded', '2016'], ['Model', 'Online store']])
        invented = json.dumps({'headline': 'An online outdoor retailer', 'paragraphs': ['Sells outdoor gear online.'],
                               'snapshot': [{'label': 'Employees', 'value': '14'}]})
        self.assertIn('14', writer.reply_problem(invented, MATERIAL, snapshot=True))

    def test_the_instructions_ask_for_an_investment_bank_page(self):
        for words in ('presents', '"points"', '"snapshot"', 'three to six', 'past tense', 'missing, unknown or unspecified',
                      'page.focus'):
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

    def pages(self, cim):
        return {p['key']: p for p in cim['pages']}

    def capture(self):
        """Patch the mock provider to record (task type, prompt) of every call."""
        seen, original = [], MockProvider.complete

        def complete(provider, model, system, prompt, task_type):
            seen.append((task_type, prompt))
            return original(provider, model, system, prompt, task_type)
        return seen, mock.patch.object(MockProvider, 'complete', complete)


class WriterTest(WriterTestBase):
    def test_each_narrative_page_gets_a_headline_and_written_text(self):
        self.make_ready()
        cim = self.draft()
        pages = self.pages(cim)
        for key in NARRATIVE:
            with self.subTest(key=key):
                self.assertTrue(pages[key]['headline'], pages[key])
                if key in writer.POINT_PAGES:  # numbered points (D79), shown as cards
                    self.assertGreaterEqual(len(pages[key]['points']), 3)
                else:
                    self.assertNotIn('•', pages[key]['body'])  # prose, not "• question: answer" lines
        self.assertIn('Founded in 2016 as an online store', pages['business-overview']['body'])
        for key in ('financial-summary', 'profit-and-loss', 'deal-summary', 'qa-about-the-business'):
            self.assertFalse(pages[key].get('headline'), key)  # figures and the appendix are not written by the AI
        calls = AiCall.objects.filter(task_type='cim_write', deal_id=self.deal['_id'])
        self.assertEqual(calls.count(), len(NARRATIVE))
        job = Job.objects.get(kind='cim_write', deal_id=self.deal['_id'])
        self.assertEqual(job.checkpoint['written'], NARRATIVE)
        self.assertEqual([f for f in cim['findings'] if 'AI writer' in f['message']], [])

    def test_the_writer_gets_buyer_ready_answers_and_computed_figures_only(self):
        self.make_ready()
        seen, patch = self.capture()
        with patch:
            self.draft()
        prompts = {json.loads(p.split('\n', 1)[1])['page']['title']: p for t, p in seen if t == 'cim_write'}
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
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 200)

    def test_growth_is_numbered_points_and_the_summary_opens_with_the_brand_and_its_snapshot(self):
        self.make_ready()
        seen, patch = self.capture()
        with patch:
            cim = self.draft()
        prompts = {json.loads(p.split('\n', 1)[1])['page']['title']: json.loads(p.split('\n', 1)[1]) for t, p in seen
                   if t == 'cim_write'}
        self.assertEqual(prompts['Growth Opportunities']['page']['format'], 'points')
        self.assertEqual(prompts['Executive Summary']['presenter'], self.deal_row_now().organization.name)
        stored = {p.get('key'): p for p in CimVersion.objects.get(number=1).pages}
        self.assertGreaterEqual(len(stored['growth-opportunities']['points']), 1)
        snapshot = dict(map(tuple, stored['executive-summary']['snapshot']))
        values = [value for _, value in stored['executive-summary']['snapshot']]
        self.assertEqual(len(values), len(set(values)))  # no fact twice under two labels
        self.assertEqual(snapshot['Asking price'], '$1,500,000')
        self.assertIn('$1.2M', snapshot.values())  # the key figures come from the approved review, by code
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 200)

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

    def test_the_headline_is_drawn_under_the_title(self):
        self.make_ready()
        cim = self.draft()
        page = self.pages(cim)['business-overview']
        slide = deck_of(1).slides[page['slide']]
        shape = next(s for s in slide.shapes if s.has_text_frame and s.text_frame.text == page['headline'])
        run = shape.text_frame.paragraphs[0].runs[0]
        self.assertTrue(run.font.bold)
        self.assertEqual(run.font.size.pt, 16)
        title = next(s for s in slide.shapes if s.has_text_frame and s.text_frame.text == page['title'])
        body = next(s for s in slide.shapes if s.has_text_frame and s.text_frame.text == page['body'])
        self.assertLess(title.top, shape.top)
        self.assertLess(shape.top, body.top)  # title, then the takeaway, then the text

    def test_headline_and_citations_survive_an_unchanged_save_and_a_revision(self):
        self.make_ready()
        cim = self.draft()
        sent = [{k: p[k] for k in ('title', 'body', 'key', 'section', 'layout', 'blocks', 'headline', 'researchItemIds',
                                   'points', 'snapshot', 'sourcesNote')
                 if p.get(k)} for p in cim['pages']]
        with fake_renders():
            same = self.send('patch', f'{self.url}/cim', {'pages': sent})
        self.assertIn('No changes', same.json()['notice'])
        number = [p['key'] for p in cim['pages']].index('products-services') + 1
        with fake_renders():
            revised = self.send('post', f'{self.url}/cim/revisions', {'instruction': 'Mention the camping range', 'page': number})
        self.assertEqual(revised.status_code, 200, revised.content)
        page = self.pages(revised.json()['deal']['cim'])['products-services']
        self.assertEqual(page['headline'], self.pages(cim)['products-services']['headline'])
        self.assertIn('Mock revision applied', page['body'])


class WriterFallbackTest(WriterTestBase):
    def test_a_page_the_ai_cannot_write_keeps_its_draft_with_a_major_finding(self):
        self.make_ready()
        original = MockProvider.complete

        def complete(provider, model, system, prompt, task_type):
            if task_type == 'cim_write' and '"Customers & Market"' in prompt:  # invents a figure every time
                return reply(paragraphs=['Customers spend $9.9M a year.']), 10, 10
            return original(provider, model, system, prompt, task_type)

        with mock.patch.object(MockProvider, 'complete', complete):
            cim = self.draft()
        pages = self.pages(cim)
        self.assertNotIn('headline', {k: v for k, v in pages['customers-market'].items() if v})
        self.assertTrue(pages['customers-market']['body'].startswith('• Campers and hikers'))  # the draft: answers only
        self.assertTrue(pages['products-services']['headline'])  # the other pages are written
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
        self.assertEqual((state['state'], state['done'], state['total'], state['version']), ('done', 7, 7, 1))
        self.assertTrue(state['finishedAt'])

    def test_the_automatic_first_draft_is_written_by_the_ai(self):
        from django.test import override_settings

        from collateral import cim as cim_service

        with override_settings(CIM_AUTODRAFT=True), fake_renders():
            self.make_ready()
            deal = self.deal_row_now()
            self.assertIsNone(cim_service.queue_autodraft(deal))  # already queued and run by the approval
        version = CimVersion.objects.get(deal_id=self.deal['_id'])
        headlines = [p.get('headline') for p in version.pages if p.get('key') in NARRATIVE]
        self.assertEqual(len(headlines), len(NARRATIVE))
        self.assertTrue(all(headlines))
