"""D107: a revision request is analysed by the AI and carried out, whatever part of the CIM it is about: page text,
a page title, a fact on the opening page, a picture or the logo; what cannot be done comes back with the AI's reason."""
import json
from unittest import mock

from django.test import override_settings

from collateral import cim as cim_service
from collateral.deck import facts_for
from collateral.models import CimVersion
from deals.models import Deal, StoredFile

from .tests_autopicture import png_shade
from .tests_cim import CimTestBase, fake_renders

OPENING = [{'key': 'executive-summary', 'title': 'Executive Summary', 'body': 'A trusted maker of oat breakfasts.',
            'snapshot': [['Founded', '2016'], ['Team', '300+ people']]},
           {'title': 'Our Customers', 'body': 'Repeat customers order every month.'}]
SITE = [{'url': 'https://oats.test/logo.png', 'page': 'https://oats.test/', 'alt': 'Oats logo', 'logo': True, 'shared': False},
        {'url': 'https://oats.test/hero.jpg', 'page': 'https://oats.test/', 'alt': '', 'logo': False, 'shared': True}]
SIZES = {'logo.png': (600, 200), 'hero.jpg': (2400, 1500)}


class RevisionPlanTest(CimTestBase):
    def setUp(self):
        super().setUp()
        self.make_ready()
        Deal.objects.filter(id=self.deal['_id']).update(website='oats.test/?utm_source=chatgpt.com')
        self.assertEqual(self.save_pages(OPENING).status_code, 200)

    def ask(self, plans, instruction, page=None):
        """Send a revision; the planning call answers with plans[0], then plans[1] … (one per call)."""
        from operations.ai import MockProvider

        original, calls = MockProvider.complete, []

        def complete(provider, model, system, prompt, task_type, **kwargs):
            if task_type != 'cim_revision_plan':
                return original(provider, model, system, prompt, task_type, **kwargs)
            calls.append(prompt)
            return json.dumps(plans[min(len(calls), len(plans)) - 1]), 10, 10
        with mock.patch.object(MockProvider, 'complete', complete), fake_renders():
            response = self.send('post', f'{self.url}/cim/revisions', {'instruction': instruction, 'page': page})
        return response, calls

    def latest(self):
        return CimVersion.objects.order_by('-number').first()

    def test_a_fact_on_the_opening_page_is_hidden_or_changed(self):
        response, calls = self.ask([{'actions': [{'type': 'fact', 'label': 'Website', 'value': ''}]}], 'remove {utm_source}', page=1)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn('oats.test', calls[0])  # the AI sees the facts as shown, with the deal's Website
        deal = Deal.objects.get(id=self.deal['_id'])
        self.assertNotIn('Website', [label for label, _v in facts_for(deal, self.latest().pages)])
        self.assertIn('facts', response.json()['notice'])
        self.assertEqual(self.latest().number, 2)
        response, _ = self.ask([{'actions': [{'type': 'fact', 'label': 'Website', 'value': 'oats.test'}]}], 'show the plain address')
        self.assertIn(('Website', 'oats.test'), facts_for(deal, self.latest().pages))

    def test_a_page_title_is_changed_and_a_title_too_long_is_refused(self):
        response, _ = self.ask([{'actions': [{'type': 'title', 'page': 2, 'title': 'Loyal Customers'}]}], 'Rename page 2 to Loyal Customers')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.latest().pages[1]['title'], 'Loyal Customers')
        long = ' '.join(['Remarkably'] * 20)
        response, _ = self.ask([{'actions': [{'type': 'title', 'page': 2, 'title': long}]}, {'actions': [{'type': 'title', 'page': 2, 'title': long}]}],
                               'Make the title much longer')
        self.assertEqual(response.status_code, 409)
        self.assertIn('title', response.json()['error'].lower())

    @override_settings(CIM_WEBSITE_PICTURES=True)
    def test_the_logo_is_taken_from_the_website(self):
        with mock.patch('deals.website.site_pictures', return_value={'pictures': SITE, 'error': ''}), \
                mock.patch('deals.website.fetch_picture', side_effect=lambda url: png_shade(*SIZES[url.rsplit('/', 1)[1]], shade=60)):
            response, _ = self.ask([{'actions': [{'type': 'picture', 'place': 'logo', 'from': 'website'}]}], 'I think u can use logo of this company from website')
        self.assertEqual(response.status_code, 200, response.content)
        logo = StoredFile.objects.get(deal_id=self.deal['_id'], cim_use='logo')
        self.assertTrue(logo.provenance.get('logo'))
        self.assertIn('logo', response.json()['notice'].lower())

    def test_a_picture_request_is_accepted_not_refused_up_front(self):
        response, _ = self.ask([{'actions': [{'type': 'cannot', 'reason': 'There is no picture on page 2 to remove.'}]}], 'Remove the image on page 2')
        self.assertNotIn('Revisions change the text', response.content.decode())

    def test_what_cannot_be_done_comes_back_with_the_ais_reason(self):
        reason = 'Figures come from the approved financial review: change them with Edit figures.'
        response, _ = self.ask([{'actions': [{'type': 'cannot', 'reason': reason}]}], 'make revenue 20M')
        self.assertEqual(response.status_code, 409)
        self.assertIn(reason.rstrip('.'), response.json()['error'])
        self.assertEqual(self.latest().number, 1)

    def test_an_invalid_plan_is_sent_back_with_its_problem(self):
        good = {'actions': [{'type': 'title', 'page': 2, 'title': 'Loyal Customers'}]}
        response, calls = self.ask([{'actions': [{'type': 'title', 'page': 9, 'title': 'X'}]}, good], 'Rename the customers page')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(len(calls), 2)
        self.assertIn('page 9', calls[1])
        self.assertEqual(self.latest().pages[1]['title'], 'Loyal Customers')

    def test_the_plan_checker(self):
        files = {'f1'}
        check = lambda actions, page=None: cim_service.plan_problem({'actions': actions}, {1, 2}, files, page)  # noqa: E731
        self.assertIsNone(check([{'type': 'text', 'pages': [1, 2]}]))
        self.assertIn('page 9', check([{'type': 'text', 'pages': [9]}]))
        self.assertIn('file', check([{'type': 'picture', 'place': 'logo', 'file': 'other'}]))
        self.assertIsNone(check([{'type': 'picture', 'place': 'cover', 'file': None}]))
        self.assertIn('44', check([{'type': 'fact', 'label': 'Website', 'value': 'x' * 45}]))
        self.assertIn('page 1', check([{'type': 'text', 'pages': [1]}], page=2))  # a one-page request changes that page's text only
        self.assertIsNotNone(check([{'type': 'unknown'}]))
        self.assertIsNotNone(check([]))
