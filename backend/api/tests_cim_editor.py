"""The CIM's Principal Editor (Track B5): after each render it checks the rendered pages (text cut off at the slide
edge or running past its box, substitute fonts, empty pages, placeholder or internal text, key figures missing from
the financial pages) and the text (figures the company's information does not support), then an AI review of the
prose pages raises Major findings with a suggested fix. Up to two automatic correction rounds follow; a correction
is applied only to the latest version. The version stays in QA, and cannot be approved, until the review finishes."""
import json
from unittest import mock

import pymupdf

from collateral import editor
from collateral.models import CimVersion, ReviewItem
from dealhack.tasks import SLOW_KINDS, JobBlocked
from deals.models import Deal
from operations.ai import AiBlocked, MockProvider
from operations.models import AiCall, Job

from .tests_cim import PAGES, CimTestBase, fake_renders

W, H = 960, 540  # a 13.333 x 7.5 inch slide in points


def frame(text, x=0.6, y=1.55, w=12.1, h=1.0, size=14, role='text'):
    return {'role': role, 'x': x, 'y': y, 'w': w, 'h': h, 'size': size, 'text': text}


def slide(page, *elements, kind='page', label=None):
    return {'page': page, 'kind': kind, 'label': label or (f'page {page}' if page else kind), 'elements': list(elements)}


def pdf(*pages, font='Carlito'):
    """A PDF of 16:9 pages; each page is [(text, x, y baseline, size)] in points. Fonts are renamed to `font` (the
    metric-compatible stand-in the server renders Calibri with) unless font is None."""
    document = pymupdf.open()
    for lines in pages:
        page = document.new_page(width=W, height=H)
        for text, x, y, size in lines:
            page.insert_text((x, y), text, fontsize=size)
    if font:
        for number in range(len(document)):
            for xref, *_ in document[number].get_fonts():
                document.xref_set_key(xref, 'BaseFont', f'/{font}')
    return document.tobytes()


class RenderedPageChecksTest(CimTestBase):
    """Deterministic checks of the rendered PDF against the slide plan (no AI)."""

    def test_text_cut_off_at_the_slide_edge_is_critical(self):
        slides = [slide(1, frame('Alpha bravo charlie delta echo foxtrot'))]
        found = editor.rendered_findings(pdf([('Alpha bravo charlie', 44, 130, 14)]), slides, [{'title': 'Highlights'}])
        self.assertEqual([(f['severity'], f['check'], f['page']) for f in found], [('critical', 'visual', 1)], found)
        self.assertIn('delta', found[0]['message'])
        self.assertIn('cut off', found[0]['message'])

    def test_text_that_runs_past_its_box_is_major(self):
        slides = [slide(1, frame('Alpha bravo charlie delta echo foxtrot', h=0.5))]  # the box ends at 147.6 pt
        found = editor.rendered_findings(pdf([('Alpha bravo charlie', 44, 130, 14), ('delta echo foxtrot', 44, 200, 14)]),
                                         slides, [{'title': 'Highlights'}])
        self.assertEqual([(f['severity'], f['check'], f['page']) for f in found], [('major', 'visual', 1)], found)
        self.assertIn('runs past', found[0]['message'])

    def test_a_table_below_the_text_is_not_mistaken_for_overflowing_text(self):
        slides = [slide(1, frame('Gross profit rose', h=0.5), {'role': 'table', 'x': 0.6, 'y': 2.2, 'w': 12.1, 'h': 2.0})]
        found = editor.rendered_findings(pdf([('Gross profit rose', 44, 130, 14), ('Gross profit rose', 44, 200, 14)]),
                                         slides, [{'title': 'Highlights'}])
        self.assertEqual(found, [])

    def test_a_substitute_font_is_major_and_the_cim_fonts_pass(self):
        slides = [slide(1, frame('Alpha bravo charlie'))]
        found = editor.rendered_findings(pdf([('Alpha bravo charlie', 44, 130, 14)], font=None), slides, [{'title': 'A'}])
        self.assertEqual([(f['severity'], f['check']) for f in found], [('major', 'visual')], found)
        self.assertIn('Helvetica', found[0]['message'])
        for name in ('Carlito', 'ABCDEF+Caladea-Bold', 'Calibri', 'DejaVuSans'):
            with self.subTest(font=name):
                self.assertEqual(editor.rendered_findings(pdf([('Alpha bravo charlie', 44, 130, 14)], font=name), slides,
                                                          [{'title': 'A'}]), [])

    def test_an_empty_page_and_placeholder_text_are_critical_but_not_a_sellers_answer_in_the_appendix(self):
        slides = [slide(1, frame('Customers [Insert customer count]')), slide(2, frame('Products')),
                  slide(3, frame('Lease renewal TBD'))]
        pages = [{'title': 'Customers'}, {'title': 'Products'}, {'title': 'Seller Interview — Lease', 'section': 'Appendix'}]
        found = editor.rendered_findings(pdf([('Customers [Insert customer count]', 44, 130, 14)], [],
                                             [('Lease renewal TBD', 44, 130, 14)]), slides, pages)
        by_page = {}
        for f in found:
            by_page.setdefault(f['page'], []).append(f)
        self.assertEqual([(f['severity'], f['check']) for f in by_page[1]], [('critical', 'editorial')], found)
        self.assertIn('[Insert customer count]', by_page[1][0]['message'])
        self.assertTrue(any(f['severity'] == 'critical' and 'empty' in f['message'] for f in by_page[2]), found)
        self.assertNotIn(3, by_page)

    def test_a_brand_slide_problem_is_major_because_the_broker_cannot_edit_it(self):
        slides = [slide(None, frame('Important notice text that is long'), kind='notice', label='Important Notice')]
        found = editor.rendered_findings(pdf([('Important notice text', 44, 130, 14)]), slides, [])
        self.assertEqual([(f['severity'], f['page']) for f in found], [('major', None)], found)
        self.assertIn('Important Notice', found[0]['message'])

    def test_a_key_figure_missing_from_a_rendered_financial_page_is_critical(self):
        pages = [{'key': 'financial-summary', 'title': 'Financial Summary', 'layout': 'kpis',
                  'blocks': [{'type': 'kpis', 'items': [{'label': 'Revenue', 'value': '$1.2M', 'note': '2025'}]}]}]
        slides = [slide(1, frame('Financial Summary'))]
        missing = editor.rendered_findings(pdf([('Financial Summary', 44, 130, 14), ('Revenue 2025 $1.0M', 44, 200, 14)]),
                                           slides, pages)
        self.assertEqual([(f['severity'], f['check'], f['page']) for f in missing], [('critical', 'financial', 1)], missing)
        self.assertIn('$1.2M', missing[0]['message'])
        shown = editor.rendered_findings(pdf([('Financial Summary', 44, 130, 14), ('Revenue 2025 $1.2M', 44, 200, 14)]),
                                         slides, pages)
        self.assertEqual(shown, [])

    def test_every_slide_of_the_plan_is_kept_with_its_page_and_frames(self):
        plan = [{'kind': 'cover', 'elements': [{'name': 'cover title', 'role': 'text', 'x': 1, 'y': 1, 'w': 5, 'h': 1,
                                                 'size': 40, 'text': 'Acme'}]},
                {'kind': 'page', 'page': 1, 'title': 'Highlights', 'elements': [
                    {'name': 'p', 'role': 'text', 'x': 0.6, 'y': 1.55, 'w': 12.1, 'h': 5.2, 'size': 14, 'text': 'Body'},
                    {'name': 't', 'role': 'table', 'x': 0.6, 'y': 3, 'w': 6, 'h': 2, 'columns': ['A'], 'rows': [['1']]}]}]
        info = editor.slide_info(plan)
        self.assertEqual([s['page'] for s in info], [None, 1])
        self.assertEqual(info[1]['elements'][1], {'role': 'table', 'x': 0.6, 'y': 3, 'w': 6, 'h': 2})
        self.assertEqual(info[1]['elements'][0]['text'], 'Body')


class TextChecksTest(CimTestBase):
    def test_figures_the_company_information_does_not_support_are_major(self):
        self.make_ready()
        deal = Deal.objects.get(id=self.deal['_id'])
        found = editor.figure_findings(deal, [{'title': 'Investment Highlights', 'body': 'Revenue grew 45% to $9.9M.'},
                                              {'title': 'Financial Overview', 'body': PAGES[1]['body']}])
        self.assertEqual([(f['severity'], f['check'], f['page']) for f in found], [('major', 'financial', 1)], found)
        self.assertIn('$9.9M', found[0]['message'])
        self.assertIn('45%', found[0]['message'])
        self.assertEqual(editor.figure_findings(deal, PAGES), [])

    def test_the_approved_figures_are_supported_on_an_old_format_financial_page(self):
        # A CIM built before the page keys (B3) has a financial page with no key and no blocks: its figures come from
        # the approved review (every year, margins, growth), so they are never "not in the company's information".
        self.make_ready()
        deal = Deal.objects.get(id=self.deal['_id'])
        page = {'title': 'Financial Summary', 'body': '• 2024: revenue $1,000,000, SDE $300,000, EBITDA $250,000\n'
                                                      '• 2025: revenue $1,200,000, gross margin 58.3%, SDE $350,000; '
                                                      'revenue grew 20%'}
        self.assertEqual(editor.figure_findings(deal, [page]), [])

    def test_a_finding_lists_the_figures_as_written_on_the_page(self):
        self.make_ready()
        deal = Deal.objects.get(id=self.deal['_id'])
        found = editor.figure_findings(deal, [{'title': 'Highlights', 'body': 'Revenue reached $4,500,000 last year.'}])
        self.assertIn('$4,500,000', found[0]['message'])
        self.assertEqual(found[0]['remove'], ['$4,500,000'])

    def test_the_reviewers_reply_is_checked(self):
        good = {'findings': [{'page': 2, 'severity': 'major', 'problem': 'Unsupported reason.', 'fix': 'Remove it.'}]}
        self.assertIsNone(editor.review_problem(json.dumps(good), {1, 2}))
        self.assertIsNone(editor.review_problem('{"findings": []}', {1, 2}))
        for bad in ({'findings': [{**good['findings'][0], 'page': 5}]},
                    {'findings': [{**good['findings'][0], 'severity': 'critical'}]},
                    {'findings': [{**good['findings'][0], 'fix': ''}]}, {'pages': []}):
            with self.subTest(bad=bad):
                self.assertIsNotNone(editor.review_problem(json.dumps(bad), {1, 2}))


SPECULATIVE = [{'title': 'Investment Highlights', 'body': 'Recurring revenue and loyal customers, reflecting strong loyalty.'},
               PAGES[1]]


class PrincipalEditorFlowTest(CimTestBase):
    def latest(self):
        return CimVersion.objects.order_by('-number').first()

    def test_a_clean_cim_is_ready_after_the_review_and_the_deal_shows_the_editor_state(self):
        self.make_ready()
        cim = self.save_pages().json()['deal']['cim']
        self.assertEqual(cim['status'], 'ready')
        self.assertEqual(cim['findings'], [])
        state = cim['editor']
        self.assertEqual({k: state[k] for k in ('state', 'round', 'maxRounds', 'version')},
                         {'state': 'done', 'round': 0, 'maxRounds': 2, 'version': 1})
        self.assertEqual(state['counts'], {'critical': 0, 'major': 0, 'minor': 0})
        self.assertIn(editor.KIND, SLOW_KINDS)

    def test_the_version_stays_in_qa_until_the_review_finishes(self):
        self.make_ready()

        def stuck(job):
            raise JobBlocked('The Principal Editor could not start.')

        with mock.patch.dict('dealhack.tasks.HANDLERS', {editor.KIND: stuck}):
            cim = self.save_pages().json()['deal']['cim']
        self.assertEqual(cim['status'], 'qa')
        self.assertEqual(cim['render']['status'], 'blocked')
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 409)
        retried = self.send('post', f'{self.url}/cim/render/retry')
        self.assertEqual(retried.status_code, 200, retried.content)
        self.assertEqual(retried.json()['deal']['cim']['status'], 'ready')
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 200)

    def rendering_again(self):
        """The latest version as it is while its slides are still being rendered: in QA, its render job running and no
        review started yet."""
        cim = self.latest()
        CimVersion.objects.filter(id=cim.id).update(status='qa')
        Job.objects.filter(idempotency_key=f'cim-editor:{cim.id}').update(idempotency_key=f'moved:{cim.id}')
        Job.objects.filter(idempotency_key=f'cim-render:{cim.id}').update(status=Job.Status.RUNNING)
        return editor.editor_state(Deal.objects.get(id=cim.deal_id))

    def test_while_a_corrected_version_is_rendered_the_editor_says_so(self):
        # Between a correction and its review the new version is rendered: the page keeps showing the editor's work.
        self.make_ready()
        self.save_pages(SPECULATIVE)
        state = self.rendering_again()
        self.assertEqual({k: state[k] for k in ('state', 'step', 'round', 'version')},
                         {'state': 'waiting', 'step': 'rendering', 'round': 1, 'version': 2})

    def test_while_the_brokers_edit_is_rendered_the_review_is_waiting(self):
        self.make_ready()
        self.save_pages()
        state = self.rendering_again()
        self.assertEqual({k: state[k] for k in ('state', 'step', 'round')}, {'state': 'waiting', 'step': 'rendering', 'round': 0})

    def test_the_ai_review_gives_one_short_finding_per_page(self):
        # The QA card stays short: a page's problems become one finding, its quoted text cut to about 200 characters;
        # every fix is kept for the correction.
        self.make_ready()
        long = 'The page lists ' + ' '.join(f'item{n}' for n in range(80)) + ' as bullets.'
        reply = {'findings': [{'page': 1, 'severity': 'minor', 'problem': 'A dull opening.', 'fix': 'Start with the facts.'},
                              {'page': 1, 'severity': 'major', 'problem': long, 'fix': 'Write the items as one sentence.'}]}
        original = MockProvider.complete

        def complete(provider, model, system, prompt, task_type):
            if task_type == editor.KIND:
                return json.dumps(reply), 10, 10
            if task_type == editor.FIX_KIND:
                return 'not JSON', 10, 10  # no correction: the finding stays for the broker
            return original(provider, model, system, prompt, task_type)

        with mock.patch.object(MockProvider, 'complete', complete):
            cim = self.save_pages().json()['deal']['cim']
        found = [f for f in cim['findings'] if f['source'] == 'editor' and f['page'] == 1]
        self.assertEqual(len(found), 1, found)
        self.assertEqual(found[0]['severity'], 'major')
        self.assertTrue(found[0]['message'].endswith('…'), found[0]['message'])
        self.assertLessEqual(len(found[0]['message']), len('Page 1 (Investment Highlights): ') + 200)
        self.assertIn('Start with the facts.', found[0]['fix'])
        self.assertIn('Write the items as one sentence.', found[0]['fix'])

    def test_a_cim_in_the_earlier_page_format_is_flagged(self):
        # Pages without keys come from the builder before the page outline (B3): the page offers a rebuild.
        self.make_ready()
        self.assertTrue(self.save_pages().json()['deal']['cim']['legacyFormat'])
        keyed = [{**page, 'key': f'topic-{n}'} for n, page in enumerate(PAGES)]
        self.assertFalse(self.save_pages(keyed).json()['deal']['cim']['legacyFormat'])

    def test_the_prose_pages_are_reviewed_a_few_at_a_time(self):
        self.make_ready()
        pages = [{'title': f'Topic {n}', 'body': 'Recurring revenue and loyal customers.'} for n in range(1, 5)]
        self.save_pages(pages)
        self.assertEqual(AiCall.objects.filter(task_type=editor.KIND).count(), 2)  # pages 1-3, then page 4

    def test_an_ai_finding_is_corrected_automatically_in_a_new_version(self):
        self.make_ready()
        cim = self.save_pages(SPECULATIVE).json()['deal']['cim']
        self.assertEqual(cim['number'], 2, cim['findings'])
        self.assertEqual(cim['status'], 'ready')
        self.assertEqual(cim['pages'][0]['body'], 'Recurring revenue and loyal customers.')
        self.assertEqual([f for f in cim['findings'] if f['status'] == 'open'], [])
        first = ReviewItem.objects.get(cim__number=1, kind='finding', category=editor.CATEGORY)
        self.assertEqual((first.severity, first.status, first.page_number), ('major', 'fixed', 1))
        self.assertIn('Suggested fix:', first.message)
        self.assertEqual(cim['editor']['round'], 1)
        self.assertEqual(CimVersion.objects.get(number=1).status, 'superseded')

    def test_figures_not_in_the_company_information_are_removed_by_a_correction(self):
        self.make_ready()
        pages = [{'title': 'Investment Highlights', 'body': 'Recurring revenue and loyal customers. Revenue grew 45% to $9.9M.'},
                 PAGES[1]]
        cim = self.save_pages(pages).json()['deal']['cim']
        self.assertEqual(cim['number'], 2, cim['findings'])
        self.assertEqual(cim['pages'][0]['body'], 'Recurring revenue and loyal customers.')

    def test_corrections_stop_after_two_rounds_and_the_finding_stays_open(self):
        self.make_ready()

        def stubborn(data):  # rewrites the page but keeps the unsupported reason
            return {'pages': [{'page': p['page'], 'body': p['body'] + ' Demand stays firm.'} for p in data['pages']]}

        with mock.patch('operations.ai._mock_fix', side_effect=stubborn):
            cim = self.save_pages(SPECULATIVE).json()['deal']['cim']
        self.assertEqual(cim['number'], 3)
        self.assertEqual(cim['status'], 'ready')
        self.assertEqual(cim['editor']['round'], 2)
        still = [f for f in cim['findings'] if f['status'] == 'open']
        self.assertEqual([(f['severity'], f['source'], f['page']) for f in still], [('major', 'editor', 1)], still)
        self.assertTrue(still[0]['fix'])
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 409)

    def test_a_correction_that_changes_nothing_does_not_make_a_version(self):
        self.make_ready()
        with mock.patch('operations.ai._mock_fix', side_effect=lambda data: {'pages': [
                {'page': p['page'], 'body': p['body']} for p in data['pages']]}):
            cim = self.save_pages(SPECULATIVE).json()['deal']['cim']
        self.assertEqual(cim['number'], 1)
        self.assertEqual(cim['status'], 'ready')
        self.assertEqual(len([f for f in cim['findings'] if f['status'] == 'open']), 1)

    def test_an_older_version_is_never_reviewed_or_corrected(self):
        self.make_ready()
        self.save_pages()
        self.save_pages([dict(PAGES[0], body='Edited.'), PAGES[1]])
        first = CimVersion.objects.get(number=1)
        job = Job.objects.get(kind=editor.KIND, idempotency_key=f'cim-editor:{first.id}')
        job.status = Job.Status.QUEUED
        job.save()
        from dealhack.tasks import run_job
        with fake_renders():
            run_job.run(str(job.id))
        job.refresh_from_db()
        self.assertIn('skipped', job.checkpoint)
        self.assertEqual(self.latest().number, 2)

    def test_when_the_ai_review_cannot_run_a_major_finding_says_so_and_can_be_waived(self):
        self.make_ready()
        with mock.patch('collateral.editor.ai_complete', side_effect=AiBlocked('The rate limit was reached.')):
            cim = self.save_pages().json()['deal']['cim']
        self.assertEqual(cim['status'], 'ready')
        found = [f for f in cim['findings'] if f['status'] == 'open']
        self.assertEqual([(f['severity'], f['check']) for f in found], [('major', 'editorial')], found)
        self.assertIn('did not run', found[0]['message'])
        self.assertIn('rate limit', found[0]['message'])
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 409)
        waived = self.send('post', f"{self.url}/cim/findings/{found[0]['_id']}/waive",
                           {'reason': 'I read every page myself before approval.'})
        self.assertEqual(waived.status_code, 200, waived.content)
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 200)
