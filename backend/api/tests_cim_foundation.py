"""CIM rebuild, foundation (Track B1): revisions that cover the whole CIM and build on the latest version, typed pages
kept end to end, the brand's colours in the PowerPoint, each page mapped to its slide, and no internal text or
unconfirmed suggestions on buyer pages."""
import io
from unittest import mock

from django.utils import timezone

from accounts.models import Organization
from collateral import cim as cim_service
from collateral.models import CimVersion, ReviewItem
from dealhack.services.jobs import create_job
from deals.models import Deal
from deals.storage import file_path
from interviews.models import Question

from .tests_cim import PAGES, CimTestBase, fake_pdf, fake_renders

TYPED = [
    {'key': 'highlights', 'title': 'Investment Highlights', 'layout': 'text', 'body': 'Recurring revenue and loyal customers.',
     'blocks': [{'type': 'bullets', 'items': ['Loyal customers', 'Recurring revenue']}]},
    {'key': 'snapshot', 'title': 'Financial Snapshot', 'layout': 'kpis', 'body': 'Results for the last two years.',
     'blocks': [{'type': 'kpis', 'source': 'broker', 'items': [{'label': 'Revenue', 'value': '$1.2M'}]},
                {'type': 'chart', 'source': 'broker', 'chartType': 'bar', 'format': 'money', 'categories': ['2024', '2025'],
                 'series': [{'name': 'Revenue', 'values': [1000000, 1200000]}]},
                {'type': 'table', 'columns': ['Year', 'Revenue'], 'rows': [['2024', '$1.0M'], ['2025', '$1.2M']]}]},
]


class CimRevisionScopeTest(CimTestBase):
    def test_a_whole_cim_revision_changes_every_page_the_editor_returns(self):
        self.make_ready()
        self.save_pages()
        with fake_renders():
            response = self.send('post', f'{self.url}/cim/revisions', {'instruction': 'Use a more formal tone throughout'})
        self.assertEqual(response.status_code, 200, response.content)
        cim = response.json()['deal']['cim']
        self.assertEqual(cim['number'], 2)
        self.assertTrue(all('Mock revision applied' in p['body'] for p in cim['pages']), [p['body'] for p in cim['pages']])
        self.assertIsNone(cim['revisionRequests'][0]['page'])

    def test_whole_cim_chosen_in_the_form_is_not_narrowed_by_a_page_named_in_the_text(self):
        self.make_ready()
        self.save_pages()
        with fake_renders():
            response = self.send('post', f'{self.url}/cim/revisions', {'instruction': 'Match page 2 tone everywhere', 'page': None})
        self.assertTrue(all('Mock revision applied' in p['body'] for p in response.json()['deal']['cim']['pages']))

    def test_a_page_chosen_in_the_form_is_the_only_page_revised(self):
        self.make_ready()
        self.save_pages()
        with fake_renders():
            response = self.send('post', f'{self.url}/cim/revisions', {'instruction': 'Mention the 2025 margin', 'page': 1})
        cim = response.json()['deal']['cim']
        self.assertIn('Mock revision applied', cim['pages'][0]['body'])
        self.assertEqual(cim['pages'][1]['body'], PAGES[1]['body'])
        self.assertEqual(self.send('post', f'{self.url}/cim/revisions', {'instruction': 'Mention it', 'page': 9}).status_code, 400)

    def test_a_queued_revision_builds_on_the_latest_version(self):
        self.make_ready()
        self.save_pages()
        first = CimVersion.objects.get(number=1)
        edited = [dict(PAGES[0], body='Edited by the broker after the request was queued.'), PAGES[1]]
        self.save_pages(edited)  # version 2
        deal = Deal.objects.get(id=self.deal['_id'])
        item = ReviewItem.objects.create(deal=deal, cim=first, kind='revision', message='Tighten page 2', page_number=2)
        job, _ = create_job(kind='cim_revision', idempotency_key=f'cim-revision:{item.id}', deal=deal)
        job.checkpoint = {'review_item_id': str(item.id)}
        job.save()
        with fake_renders():
            cim_service.revise(job)
        latest = CimVersion.objects.order_by('-number').first()
        self.assertEqual(latest.number, 3)
        self.assertEqual(latest.pages[0]['body'], 'Edited by the broker after the request was queued.')
        self.assertIn('Mock revision applied', latest.pages[1]['body'])

    def test_the_editor_naming_a_page_that_does_not_exist_is_refused(self):
        error = cim_service.revision_problem({'pages': [{'page': 7, 'body': 'x'}]}, {1, 2})
        self.assertIn('page 7', error)
        self.assertIsNone(cim_service.revision_problem({'pages': [{'page': 2, 'body': 'x'}]}, {1, 2}))
        self.assertIsNotNone(cim_service.revision_problem({'pages': []}, {1, 2}))


class TypedPagesTest(CimTestBase):
    def test_typed_pages_survive_saving_and_a_revision(self):
        self.make_ready()
        saved = self.save_pages(TYPED)
        self.assertEqual(saved.status_code, 200, saved.content)
        pages = saved.json()['deal']['cim']['pages']
        self.assertEqual([p['key'] for p in pages], ['highlights', 'snapshot'])
        self.assertEqual(pages[1]['layout'], 'kpis')
        self.assertEqual([b['type'] for b in pages[1]['blocks']], ['kpis', 'chart', 'table'])
        with fake_renders():
            revised = self.send('post', f'{self.url}/cim/revisions', {'instruction': 'Shorter intro', 'page': 1}).json()
        self.assertEqual(revised['deal']['cim']['pages'][1]['blocks'], pages[1]['blocks'])
        version = self.client.get(f'{self.url}/cim/versions/2').json()
        self.assertEqual(version['pages'][1]['blocks'], pages[1]['blocks'])

    def test_bad_blocks_are_refused(self):
        self.make_ready()
        for block in ({'type': 'video', 'url': 'x'}, {'type': 'chart', 'chartType': 'radar', 'categories': [], 'series': []},
                      {'type': 'table', 'columns': ['A'], 'rows': 'not rows'}):
            with self.subTest(block=block['type']):
                page = {'title': 'Bad', 'body': 'x', 'blocks': [block]}
                self.assertEqual(self.save_pages([page]).status_code, 400)

    def test_a_save_without_pages_keeps_the_typed_pages(self):
        self.make_ready()
        self.save_pages(TYPED)
        Organization.objects.filter(slug='website-closers').update(writing_rules={'cimTheme': {'primary': '#0A3D62'}})
        with fake_renders():
            again = self.send('patch', f'{self.url}/cim', {})
        self.assertEqual(again.status_code, 200, again.content)
        self.assertEqual(again.json()['deal']['cim']['pages'][1]['blocks'][0]['type'], 'kpis')


class CimBrandAndSlidesTest(CimTestBase):
    def slide_background(self, number):
        from pptx import Presentation

        version = CimVersion.objects.get(number=number)
        deck = Presentation(io.BytesIO(file_path(version.pptx_file).read_bytes()))
        return str(deck.slides[0].background.fill.fore_color.rgb)

    def test_the_brand_colours_from_the_owner_console_reach_the_powerpoint(self):
        Organization.objects.filter(slug='website-closers').update(writing_rules={'cimTheme': {'primary': '#0A3D62', 'accent': '#C8102E'}})
        self.make_ready()
        self.save_pages()
        self.assertEqual(self.slide_background(1), '0A3D62')

    def test_a_brand_colour_change_makes_the_same_pages_a_new_version(self):
        self.make_ready()
        self.save_pages()
        Organization.objects.filter(slug='website-closers').update(writing_rules={'cimTheme': {'primary': '#0A3D62'}})
        again = self.save_pages()
        self.assertEqual(again.json()['deal']['cim']['number'], 2)
        self.assertEqual(self.slide_background(2), '0A3D62')

    def test_each_page_knows_its_slide_and_a_short_render_is_critical(self):
        self.make_ready()
        self.save_pages()
        stored = CimVersion.objects.get(number=1).pages
        # slide 0 is the cover, slide 1 the brand's Important Notice; About Us closes the deck
        self.assertEqual([p['slide'] for p in stored], [2, 3])
        edited = [dict(PAGES[0], body='Changed.'), PAGES[1]]
        with mock.patch('collateral.cim.pptx_to_pdf', return_value=fake_pdf(2)):
            cim = self.send('patch', f'{self.url}/cim', {'pages': edited}).json()['deal']['cim']
        self.assertTrue(any(f['severity'] == 'critical' and 'expected 5' in f['message'] for f in cim['findings']))


class BuyerPagesTest(CimTestBase):
    def test_no_internal_text_or_unconfirmed_suggestions_in_the_drafted_pages(self):
        from collateral.composition import compose

        self.make_ready()
        deal = Deal.objects.get(id=self.deal['_id'])
        questions = Question.objects.filter(interview__deal=deal, kind='question')
        questions.update(answer=None, answer_state='open', confirmed_at=None)
        suggested = questions.filter(prompt__icontains='product').first()
        confirmed = questions.filter(prompt__icontains='employee').first()
        Question.objects.filter(id=suggested.id).update(answer='AI GUESS about the owners', answer_state='prefilled',
                                                        prefill_source='AI draft from the website', confirmed_at=None)
        Question.objects.filter(id=confirmed.id).update(answer='Seller confirmed this fact', answer_state='confirmed',
                                                        confirmed_at=timezone.now())
        text = '\n'.join(f"{p['title']}\n{p['body']}" for p in compose(deal)['pages'])
        self.assertNotIn('Seller Interview:', text)
        self.assertNotIn('Financial review version', text)
        self.assertNotIn('AI GUESS', text)
        self.assertIn('Seller confirmed this fact', text)
