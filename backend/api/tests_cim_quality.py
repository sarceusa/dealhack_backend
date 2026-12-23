"""Quality control of a rendered CIM (D88): sparse pages, small type, missing pictures, page numbers, repeated sentences,
prose that contradicts the approved financials, the PowerPoint against the PDF, the source manifest and quality report,
picture rules, and restoring an earlier version."""
import io
import json
from types import SimpleNamespace
from unittest import mock

import pymupdf
from django.test import SimpleTestCase
from PIL import Image, ImageDraw

from collateral import images
from collateral.autopicture import ILLUSTRATIVE, TOPICS
from collateral.models import CimVersion, ReviewItem
from collateral.visual_qa import contradictions, page_checks, parity_findings, repeated_sentences
from accounts.models import Organization
from deals.models import StoredFile

from .tests_cim_outline import OutlineTestBase, fake_renders


def pdf_page(texts=(), number='3'):
    """A rendered slide (960 x 540 pt) with text at (y inches, size) and its page number in the footer."""
    document = pymupdf.open()
    page = document.new_page(width=960, height=540)
    for y, size, text in texts:
        page.insert_text((43, y * 72), text, fontsize=size)
    if number:
        page.insert_text((890, 7.1 * 72), number, fontsize=9)
    return document, page


INFO = {'page': 2, 'kind': 'content', 'label': 'page 2', 'elements': []}
PAGE = {'title': 'Operations', 'key': 'operations-team'}


def messages(findings, severity=None):
    return [f['message'] for f in findings if severity in (None, f['severity'])]


class RenderedPageTest(SimpleTestCase):
    def check(self, texts, number='3', info=INFO, page=PAGE, financial=False):
        document, slide = pdf_page(texts, number)
        try:
            return page_checks(slide, 2, info, page, financial)
        finally:
            document.close()

    def test_a_full_page_passes(self):
        self.assertEqual(self.check([(1.7, 14, 'Production runs in two facilities.'), (6.2, 12, 'Orders ship the same day.')]), [])

    def test_a_nearly_empty_page_is_major_and_a_light_one_minor(self):
        self.assertIn('nearly empty', messages(self.check([(1.8, 14, 'One line.')]), 'major')[0])
        self.assertIn('room for more', messages(self.check([(3.9, 14, 'Half a page.')]), 'minor')[0])

    def test_small_type_and_a_wrong_page_number_are_found(self):
        found = messages(self.check([(1.7, 6, 'Far too small to read here'), (6.2, 12, 'End.')], number='9'), 'major')
        self.assertTrue(any('too small to read' in m for m in found))
        self.assertTrue(any('expected 3' in m for m in found))

    def test_a_missing_picture_or_chart_is_critical(self):
        for role in ('picture', 'chart'):
            info = {**INFO, 'elements': [{'role': role, 'x': 0.6, 'y': 1.6, 'w': 4, 'h': 5}]}
            self.assertTrue(any(role in m for m in messages(self.check([(1.7, 12, 'Text')], info=info), 'critical')), role)

    def test_a_financial_page_needs_its_note(self):
        self.assertTrue(any('no note' in m for m in messages(self.check([(6.2, 12, 'Revenue')], financial=True))))


class ParityTest(SimpleTestCase):
    def test_powerpoint_text_missing_from_the_pdf_is_critical(self):
        from pptx import Presentation
        from pptx.util import Inches

        from collateral.editor import _words

        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        slide.shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(1)).text_frame.text = 'Revenue reached 96 million'
        buffer = io.BytesIO()
        deck.save(buffer)
        document, page = pdf_page([(2, 12, 'Revenue reached')], '1')
        found = parity_findings(buffer.getvalue(), document, [{'page': 1}], [PAGE], _words)
        document.close()
        self.assertEqual(found[0]['severity'], 'critical')
        self.assertIn('million', found[0]['message'])


class ContradictionTest(SimpleTestCase):
    VALUES = {'revenue': [72000000, 96000000], 'adjustedSde': [9360000, 14400000], 'grossProfit': [46080000], 'adjustedEbitda': []}
    MARGINS = {'gross': [47.0, 48.0], 'sde': [13.0, 15.0]}

    def found(self, text):
        from decimal import Decimal

        values = {k: [Decimal(v) for v in found] for k, found in self.VALUES.items()}
        return contradictions(text, values, self.MARGINS)

    def test_a_wrong_revenue_or_margin_is_caught_however_it_is_written(self):
        self.assertEqual(self.found('Revenue was $89 million in 2025.'), ['$89 million'])
        self.assertEqual(self.found('The company earned $12.1M in SDE.'), ['$12.1M'])
        self.assertEqual(self.found('A 61% gross margin supports growth.'), ['61%'])

    def test_approved_figures_rounded_or_exact_pass(self):
        for text in ('Revenue reached $96.0M in the trailing twelve months.', 'Revenue of $72 million, SDE of $9.4M.',
                     'SDE was $14,400,000.', 'Gross margin of 48.0% and an SDE margin of 15%.', 'It generated $96M in revenue.'):
            self.assertEqual(self.found(text), [], text)

    def test_a_part_of_revenue_is_not_the_companys_revenue(self):
        self.assertEqual(self.found('Subscription revenue was $20.6M; retail sales of $28.8M.'), [])

    def test_one_channels_margin_is_not_the_companys_margin(self):
        for text in ('DTC gross margin is 60%, compared with 42% for marketplaces.', 'Amazon\u2019s gross margin was 42%.',
                     'The store earns a 60% gross margin on direct orders.', 'A 31% gross margin in the wholesale channel.',
                     'Wholesale retail gross margin of 31%.'):
            self.assertEqual(self.found(text), [], text)
        # the company's own margin is still checked, a channel named elsewhere in the text or not
        self.assertEqual(self.found('Retail grew.\nGross margin was 60% in 2025.'), ['60%'])
        self.assertEqual(self.found('The gross margin is 60%, helped by direct sales.'), ['60%'])


class RepeatedTest(SimpleTestCase):
    def test_a_long_sentence_used_twice_is_found_on_the_second_page(self):
        sentence = 'The company sells its oatmeal through its own store, national grocers and online marketplaces across the country.'
        pages = [{'title': 'A', 'body': sentence}, {'title': 'B', 'body': f'Something else. {sentence}'}]
        found = repeated_sentences(pages)
        self.assertEqual([f['page'] for f in found], [2])
        self.assertEqual(found[0]['severity'], 'major')
        self.assertEqual(repeated_sentences([{**pages[0], 'section': 'Executive Summary'}, pages[1]])[0]['severity'], 'minor')
        self.assertEqual(repeated_sentences([pages[0], {'title': 'B', 'body': 'A short line.'}]), [])


class CropTest(SimpleTestCase):
    def test_the_focal_point_stays_in_view(self):
        wide = Image.new('RGB', (2000, 1000), 'white')
        ImageDraw.Draw(wide).rectangle([1700, 0, 2000, 1000], fill='black')
        right = images._crop(wide, 0.9, images.FOCUS['right'])
        self.assertEqual(right.size, (900, 1000))
        self.assertEqual(right.getpixel((880, 500)), (0, 0, 0))
        self.assertEqual(images._crop(wide, 0.9).getpixel((450, 500)), (255, 255, 255))

    def test_stock_photos_only_illustrate_the_cover_the_industry_and_its_customers(self):
        """A stock or generated photo on a page about the company's team or products would pass for the company's own (D88);
        the customers page may show customers of the category (D93)."""
        self.assertEqual(ILLUSTRATIVE, ('cover', 'key:industry-market', 'key:customers-market'))
        self.assertIn('operations-team', TOPICS)
        self.assertTrue({'products-services', 'operations-team'} <= images.OWN_ONLY)


class QualityFilesTest(OutlineTestBase):
    def make_version(self):
        self.make_ready()
        self.draft()
        return CimVersion.objects.order_by('-number').first()

    def test_the_manifest_names_the_evidence_of_every_statement(self):
        from collateral import manifest

        cim = self.make_version()
        rows = manifest.build(cim.deal, cim)
        self.assertTrue(rows)
        financial = next(r for r in rows if r['sourceType'] == 'financial review' and r['element'] == 'table')
        self.assertEqual((financial['status'], financial['confidence']), ('verified', 'high'))
        self.assertTrue(any(r['sourceType'] == 'seller interview' and r['passage'] for r in rows))
        text = manifest.to_csv([{**rows[0], 'claim': '=HYPERLINK("x")'}]).decode('utf-8-sig')
        self.assertIn("'=HYPERLINK", text)

    def test_the_report_records_the_version_and_its_cost(self):
        from collateral import quality_report

        cim = self.make_version()
        result = quality_report.write(cim)
        self.assertEqual(set(result['files']), {'sources', 'sourcesJson', 'report'})
        self.assertEqual(result['meta']['renderer'], 'j1')
        self.assertIn('aiCostUsd', result['meta'])
        report = StoredFile.objects.get(id=result['files']['report'])
        from deals.storage import file_path

        self.assertIn('Internal quality report', file_path(report).read_text(encoding='utf-8'))

    def test_a_version_is_ready_only_once_its_quality_report_is_attached(self):
        # A page that reads the version the moment it is ready finds its quality report and source list (D101).
        from unittest import mock

        from collateral import editor

        seen, tell = [], editor._tell_ready

        def spy(cim):
            seen.append(bool(((editor.job_for(cim).checkpoint or {}).get('quality') or {}).get('files', {}).get('report')))
            tell(cim)

        with mock.patch.object(editor, '_tell_ready', spy):
            cim = self.make_version()
        self.assertEqual(cim.status, CimVersion.Status.READY)
        self.assertTrue(seen, 'the version was never marked ready')
        self.assertTrue(all(seen), 'a version was marked ready before its quality report was attached')

    def test_no_manifest_text_or_internal_file_reaches_the_deck(self):
        from pptx import Presentation

        from deals.storage import file_path

        cim = self.make_version()
        deck = Presentation(io.BytesIO(file_path(cim.pptx_file).read_bytes()))
        text = '\n'.join(s.text_frame.text for slide in deck.slides for s in slide.shapes if s.has_text_frame).lower()
        for hidden in ('manifest', 'financial review', 'confidence', 'seller interview:'):
            self.assertNotIn(hidden, text)

    def test_an_earlier_version_is_restored_as_a_new_one(self):
        cim = self.make_version()
        pages = [{k: v for k, v in p.items() if k not in ('slide', 'design', 'render_file_id')} for p in cim.pages]
        pages[0] = {**pages[0], 'title': 'A Changed Title'}
        self.save_pages(pages)
        with fake_renders():
            response = self.send('post', f'{self.url}/cim/versions/1/restore', {})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['deal']['cim']['number'], 3)
        self.assertEqual(CimVersion.objects.get(number=3).pages[0]['title'], cim.pages[0]['title'])
        self.assertEqual(CimVersion.objects.get(number=2).pages[0]['title'], 'A Changed Title')
        self.assertEqual(self.send('post', f'{self.url}/cim/versions/99/restore', {}).status_code, 404)

    def test_another_brokerages_broker_cannot_restore(self):
        self.make_version()
        self.make_user('sf@example.com', 'Sam Force', Organization.objects.get(slug='sellerforce'), 'broker')
        self.sign_in('sf@example.com')
        self.assertIn(self.send('post', f'{self.url}/cim/versions/1/restore', {}).status_code, (403, 404))

    def test_a_contradiction_blocks_approval_and_cannot_be_waived(self):
        from collateral.editor import _record, figure_findings

        cim = self.make_version()
        pages = [dict(p) for p in cim.pages]
        index = next(i for i, p in enumerate(pages) if p.get('key') == 'business-overview')
        pages[index]['body'] = 'Revenue was $77 million in 2025.'
        found = [f for f in figure_findings(cim.deal, pages) if f['severity'] == 'critical']
        self.assertEqual([f['page'] for f in found], [index + 1])
        _record(cim.deal, cim, found)
        item = ReviewItem.objects.get(id=found[0]['item'])
        self.assertEqual(self.send('post', f'{self.url}/cim/findings/{item.id}/waive', {'reason': 'It is close enough'}).status_code, 409)


class UntouchedPagesTest(OutlineTestBase):
    """A broker's change to one page never rewrites, or pays for reviewing, the others."""

    def pages_of(self, version):
        return [{k: v for k, v in p.items() if k not in ('slide', 'design', 'render_file_id')} for p in version.pages]

    def reviewed(self):
        prompts = []
        from operations.ai import MockProvider

        original = MockProvider.complete

        def complete(provider, model, system, prompt, task_type, **kwargs):
            if task_type == 'cim_editor_review':
                prompts.append([p['page'] for p in json.loads(prompt.split('\n', 1)[1])['pages']])
            return original(provider, model, system, prompt, task_type, **kwargs)
        return prompts, mock.patch.object(MockProvider, 'complete', complete)

    def test_only_the_changed_page_is_reviewed_again(self):
        self.make_ready()
        self.draft()
        first = CimVersion.objects.order_by('-number').first()
        pages = self.pages_of(first)
        index = next(i for i, p in enumerate(pages) if p.get('key') == 'operations-team')
        pages[index]['title'] = 'Team & Operations'
        prompts, patch = self.reviewed()
        with patch:
            self.save_pages(pages)
        self.assertEqual(prompts, [[index + 1]])
        latest = CimVersion.objects.order_by('-number').first()
        self.assertEqual([p.get('body') for p in latest.pages], [p.get('body') for p in first.pages])

    def test_a_restored_version_keeps_its_text_and_needs_no_new_review(self):
        self.make_ready()
        self.draft()
        first = CimVersion.objects.order_by('-number').first()
        pages = self.pages_of(first)
        pages[4]['title'] = 'Changed'
        self.save_pages(pages)
        prompts, patch = self.reviewed()
        with patch, fake_renders():
            self.send('post', f'{self.url}/cim/versions/1/restore', {})
        self.assertEqual(prompts, [])
        self.assertEqual(self.pages_of(CimVersion.objects.order_by('-number').first()), self.pages_of(first))

    def test_a_finding_and_its_waiver_stay_with_the_unchanged_page(self):
        from collateral.editor import CATEGORY

        self.make_ready()
        self.draft()
        first = CimVersion.objects.order_by('-number').first()
        ReviewItem.objects.create(deal=first.deal, cim=first, kind='finding', check_type='editorial', severity='major', page_number=6,
                                  message='Page 6 (Products): thin.', category=CATEGORY, status='waived', waived_by=self.broker,
                                  waiver_reason='The seller has no more to add.')
        pages = self.pages_of(first)
        pages[4]['title'] = 'Changed'
        self.save_pages(pages)
        kept = CimVersion.objects.order_by('-number').first().review_items.get(message='Page 6 (Products): thin.')
        self.assertEqual((kept.status, kept.waiver_reason), ('waived', 'The seller has no more to add.'))

    def test_a_fault_a_check_found_before_is_not_carried_once_it_is_gone(self):
        from collateral.editor import CATEGORY, job_for

        self.make_ready()
        self.draft()
        first = CimVersion.objects.order_by('-number').first()
        gone, judged = (ReviewItem.objects.create(deal=first.deal, cim=first, kind='finding', check_type='visual', severity='critical', page_number=6, message=message, category=CATEGORY)
                        for message in ('Page 6 (Products): its picture is missing from the rendered slide.', 'Page 6 (Products): the photo shows another product.'))
        job = job_for(first)
        job.checkpoint = {**job.checkpoint, 'judged': [str(judged.id)]}
        job.save()
        pages = self.pages_of(first)
        pages[4]['title'] = 'Changed'
        self.save_pages(pages)
        messages = [f.message for f in CimVersion.objects.order_by('-number').first().review_items.all()]
        self.assertIn(judged.message, messages)  # what a reviewer saw on the unchanged page stands
        self.assertNotIn(gone.message, messages)

    def test_a_targeted_revision_gets_the_pages_facts_and_cannot_invent_a_figure(self):
        from collateral.editor import revision_fit

        self.make_ready()
        self.draft()
        cim = CimVersion.objects.order_by('-number').first()
        index = next(i for i, p in enumerate(cim.pages) if p.get('key') == 'operations-team')
        seen = []
        from operations.ai import MockProvider

        original = MockProvider.complete

        def complete(provider, model, system, prompt, task_type, **kwargs):
            if task_type == 'cim_revision':
                seen.append(prompt)
            return original(provider, model, system, prompt, task_type, **kwargs)
        with mock.patch.object(MockProvider, 'complete', complete), fake_renders():
            self.send('post', f'{self.url}/cim/revisions', {'instruction': 'Say more about the staff.', 'page': index + 1})
        self.assertIn('Two part-time staff', seen[0])
        check = revision_fit(cim.deal, cim.pages, [index + 1], 'Say more about the staff.')
        self.assertIn('$9.9M', check({'pages': [{'page': index + 1, 'body': '## Cards\n• Staff: They cost $9.9M a year.'}]}))

    def test_a_line_too_long_for_its_card_is_sent_back_and_then_applied(self):
        from operations.ai import MockProvider

        self.make_ready()
        self.draft()
        cim = CimVersion.objects.order_by('-number').first()
        index = next(i for i, p in enumerate(cim.pages) if p.get('key') == 'operations-team')
        good, original, seen = cim.pages[index]['body'].replace('Two part-time staff', 'A team of two part-time staff', 1), MockProvider.complete, []
        self.assertNotEqual(good, cim.pages[index]['body'])
        self.assertIn('## Cards', good)

        def complete(provider, model, system, prompt, task_type, **kwargs):
            if task_type != 'cim_revision':
                return original(provider, model, system, prompt, task_type, **kwargs)
            seen.append(prompt)
            body = good if len(seen) > 1 else good.replace('## Cards\n• ', f'## Cards\n• {"Very long staff title " * 4}', 1)
            return json.dumps({'pages': [{'page': index + 1, 'body': body}]}), 10, 10
        with mock.patch.object(MockProvider, 'complete', complete), fake_renders():
            response = self.send('post', f'{self.url}/cim/revisions', {'instruction': 'Say more about the staff.', 'page': index + 1})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(len(seen), 2)
        self.assertIn('is longer than 60 characters', seen[1])
        self.assertEqual(CimVersion.objects.get(number=cim.number + 1).pages[index]['body'], good)

    def test_making_the_cim_again_with_the_same_inputs_says_nothing_changed(self):
        self.make_ready()
        first = self.draft()
        self.assertFalse(first['writer']['unchanged'])
        with fake_renders():
            again = self.send('post', f'{self.url}/cim/draft', {'rebuild': True})
        self.assertEqual(again.status_code, 200, again.content)
        cim = again.json()['deal']['cim']
        self.assertEqual((cim['number'], cim['writer']['unchanged']), (first['number'], True))


class SyntheticTest(OutlineTestBase):
    def test_a_synthetic_deal_is_labelled_and_never_launched(self):
        self.make_ready()
        marked = self.send('patch', self.url, {'isSynthetic': True})
        self.assertEqual(marked.status_code, 200, marked.content)
        self.assertTrue(marked.json()['deal']['isSynthetic'])
        self.draft()
        cim = CimVersion.objects.order_by('-number').first()
        from pptx import Presentation

        from deals.storage import file_path

        deck = Presentation(io.BytesIO(file_path(cim.pptx_file).read_bytes()))
        cover = ' '.join(s.text_frame.text for s in deck.slides[0].shapes if s.has_text_frame)
        self.assertIn('Synthetic demonstration', cover)
        from collateral.listings import ListingError, save_launch

        with self.assertRaisesMessage(ListingError, 'cannot be launched'):
            save_launch(cim.deal, {}, self.broker)


class DemoAnswersTest(OutlineTestBase):
    """Interview answers an importer labelled "DEMO DATA | ..." never pass as the company's own facts."""
    ANSWERS = OutlineTestBase.ANSWERS + [
        ('Growth', 'What is the average order value?', 'DEMO DATA | Illustrative average order value: $58.00.', 'question', [])]

    def appendix(self, cim):
        return json.dumps([p.get('blocks') for p in cim.pages if p['key'].startswith('qa-')])

    def demo_findings(self, cim):
        return [i.severity for i in cim.review_items.all() if 'demonstration data' in i.message]

    def test_an_unmarked_deal_is_blocked_and_keeps_the_label(self):
        self.make_ready()
        self.draft()
        cim = CimVersion.objects.order_by('-number').first()
        self.assertEqual(self.demo_findings(cim), ['critical'])
        self.assertIn('DEMO DATA |', self.appendix(cim))

    def test_a_demonstration_deal_says_so_on_every_page_instead_of_in_every_answer(self):
        self.make_ready()
        self.send('patch', self.url, {'isSynthetic': True})
        self.draft()
        cim = CimVersion.objects.order_by('-number').first()
        self.assertEqual(self.demo_findings(cim), [])
        self.assertNotIn('DEMO DATA', self.appendix(cim))
        self.assertIn('Illustrative average order value: $58.00.', self.appendix(cim))

    def test_answers_without_the_label_raise_nothing(self):
        self.ANSWERS = OutlineTestBase.ANSWERS
        self.make_ready()
        self.draft()
        self.assertEqual(self.demo_findings(CimVersion.objects.order_by('-number').first()), [])


class IndependentReviewTest(SimpleTestCase):
    def test_the_reviewer_is_not_the_writers_model_when_another_qualifies(self):
        from operations import ai

        first, second = SimpleNamespace(id='a', provider='mock', tier='premium'), SimpleNamespace(id='b', provider='mock', tier='premium')
        used = []

        class Provider:
            def complete(self, model, system, prompt, task_type):
                used.append(model.id)
                return 'ok', 1, 1

        with mock.patch.object(ai, 'ordered_models', return_value=[first, second]), \
                mock.patch.dict(ai.PROVIDERS, {'mock': Provider}), mock.patch.object(ai, 'AiCall'), \
                mock.patch.object(ai, 'AiCacheEntry'), mock.patch.object(ai, 'estimate_cost', return_value=0):
            ai.ai_complete('cim_editor_review', 'Review', avoid=('a',), use_cache=False)
        self.assertEqual(used, ['b'])


class JsonTest(SimpleTestCase):
    def test_the_manifest_json_is_plain(self):
        from collateral.manifest import to_json

        self.assertEqual(json.loads(to_json([{'page': 1}])), [{'page': 1}])


class KeyFigureCheckTest(SimpleTestCase):
    def test_the_tiles_under_a_table_are_optional_and_not_required_on_the_rendered_slide(self):
        from collateral.editor import _kpi_values

        tiles = {'type': 'kpis', 'items': [{'label': 'Revenue growth', 'value': '+10.9%', 'note': '2025'}]}
        table = {'type': 'table', 'columns': ['USD', '2025'], 'rows': [['Revenue', '$1.2M']]}
        self.assertEqual(_kpi_values({'layout': 'table', 'blocks': [table, tiles]}), [])  # drawn only when they fit
        self.assertEqual(_kpi_values({'layout': 'kpis', 'blocks': [tiles]}), [('Revenue growth', '+10.9%')])


class ChannelMarginTest(SimpleTestCase):
    def test_a_channels_margin_is_not_the_companys(self):
        from collateral.visual_qa import contradictions

        margins = {'gross': [45.0, 47.0]}
        for text in ("The company's own website earns a 60% gross margin, against 31% in wholesale.", 'DTC gross margin was 60%.', 'It earns a 60% gross margin on direct orders.'):
            self.assertEqual(contradictions(text, {}, margins), [], text)
        self.assertEqual(contradictions('The company earns a 60% gross margin.', {}, margins), ['60%'])


class CorrectionTest(SimpleTestCase):
    def test_a_correction_may_not_drop_a_column_of_the_pages_table(self):
        from collateral.editor import _damaged
        from collateral.modules import to_text

        table = {'columns': ['Initiative', 'Why it pays', 'When'], 'rows': [['Retail', 'Two chains carry it', 'Now'], ['Refills', 'Buyers return', 'Next']]}
        page = {'template': 'compare', 'body': to_text({'table': table})}
        shorter = to_text({'table': {'columns': table['columns'][:2], 'rows': [r[:2] for r in table['rows']]}})
        self.assertIn('Initiative, Why it pays, When', _damaged(page, shorter))
        self.assertIsNone(_damaged(page, to_text({'table': {**table, 'rows': [['Retail', 'Three chains carry it', 'Now'], table['rows'][1]]}})))
