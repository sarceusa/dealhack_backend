"""The CIM's storyline, evidence rules and brand separation (D88)."""
import json

from django.test import SimpleTestCase

from accounts.models import Organization
from collateral.branding import brand_content, named_brand
from collateral.facts import fact, facts_of
from collateral.writer import page_request, reply_problem, story_problem

from .testing import ApiTestBase

CARDS = [{'title': f'Reason {chr(65 + n)}', 'text': 'Repeat buyers place 47% of orders, so sales do not depend on new visitors.'} for n in range(5)]


def reply(**changes):
    data = {'template': 'highlights', 'headline': '', 'lede': 'Repeat buyers place 47% of orders', 'paragraphs': [],
            'cards': CARDS, 'stats': [], 'steps': [], 'timeline': [], 'chart': None, 'table': None,
            'takeaway': {'label': 'Why it matters', 'text': 'Repeat demand supports the business.'}, 'sources': []}
    return json.dumps({**data, **changes})


MATERIAL = 'Repeat buyers place 47% of orders. Founded in 2016. Own website 52%, retail 40%, marketplaces 8%.'


class ReplyRuleTest(SimpleTestCase):
    def problem(self, text, templates=('highlights',), **kwargs):
        return reply_problem(text, MATERIAL, templates=templates, **kwargs)

    def test_a_specific_reply_passes(self):
        self.assertIsNone(self.problem(reply()))

    def test_empty_praise_is_sent_back(self):
        self.assertIn('empty praise', self.problem(reply(lede='A business with strong growth potential')))

    def test_test_data_wording_and_for_sale_claims_never_reach_a_buyer(self):
        for words in ('Demo data shows repeat orders', 'An illustrative sales mix', 'The company is for sale',
                      'This fictional scenario covers the company'):
            with self.subTest(words=words):
                self.assertIn('internal wording', self.problem(reply(lede=words)))

    def test_a_chart_needs_figures_from_the_facts(self):
        chart = {'title': 'Sales by channel', 'items': [{'label': 'Own website', 'value': '52%'}, {'label': 'Retail', 'value': '40%'},
                                                        {'label': 'Marketplaces', 'value': '8%'}]}
        good = reply(template='chart', cards=CARDS[:2], chart=chart)
        self.assertIsNone(self.problem(good, ('chart',)))
        chart['items'][0]['value'] = '61%'
        self.assertIn('61%', self.problem(reply(template='chart', cards=CARDS[:2], chart=chart), ('chart',)))

    def test_a_matrix_keeps_the_columns_asked_for(self):
        table = {'columns': ['Initiative', 'Why it matters'], 'rows': [['Retail', 'Reach'], ['Refills', 'Repeat']]}
        text = reply(template='compare', cards=[], table=table)
        self.assertIn('exactly the columns', self.problem(text, ('compare',), table=('Initiative', 'Why it matters', 'Today')))


class FactTest(SimpleTestCase):
    def test_an_estimate_is_marked_and_its_label_and_caveats_removed(self):
        found = fact('Churn', 'DEMO DATA | Illustrative monthly churn: 5.0%. Cohort-level survival has not been verified.')
        self.assertEqual(found, {'question': 'Churn', 'answer': 'Monthly churn: 5.0%.', 'status': 'unverified'})
        self.assertEqual(fact('Founded', 'Founded in 2016 by Brian.'), {'question': 'Founded', 'answer': 'Founded in 2016 by Brian.'})

    def test_a_real_sellers_answer_is_never_cut(self):
        text = 'The lease must be confirmed with the landlord. We have not published prices.'
        self.assertEqual(fact('Lease', text)['answer'], text)

    def test_a_note_about_the_document_is_no_fact(self):
        self.assertEqual(facts_of([{'question': 'Anything else?', 'answer': 'DEMO DATA | This document is a simulated fixture, not a '
                                                                              'seller disclosure.'}]), [])

    def test_the_page_request_carries_its_message_thesis_and_industry(self):
        page = {'key': 'customers-market', 'title': 'Customers & Market', 'section': 'Company Overview'}
        story = {'thesis': 'A repeat-driven brand.', 'highlights': [], 'messages': {'customers-market': 'Buyers come back'}}
        playbook = {'name': 'Consumer packaged goods', 'emphasis': ['repeat purchasing'], 'kpis': ['Repeat order rate'], 'focus': {}}
        prompt, material, _refs = page_request(page, [{'question': 'Repeat', 'answer': '47% repeat'}], {'name': 'Oat Co'}, [], {}, [],
                                               False, templates=('grid',), story=story, playbook=playbook)
        payload = json.loads(prompt.split('\n', 1)[1])
        self.assertEqual(payload['page']['message'], 'Buyers come back')
        self.assertEqual(payload['story']['thesis'], 'A repeat-driven brand.')
        self.assertEqual(payload['industry']['kpis'], ['Repeat order rate'])
        self.assertIn('A repeat-driven brand.', material)


class StorylineTest(SimpleTestCase):
    GOOD = {'thesis': 'Oat Co sells oatmeal to repeat buyers, who place 47% of orders.',
            'highlights': [{'title': f'Reason {chr(65 + n)}', 'evidence': 'Repeat buyers place 47% of orders.'} for n in range(5)],
            'messages': {'customers-market': 'Repeat buyers place 47% of orders'}}

    def test_a_grounded_story_passes_and_an_invented_figure_or_page_does_not(self):
        keys = {'customers-market'}
        self.assertIsNone(story_problem(json.dumps(self.GOOD), keys, MATERIAL))
        self.assertIn('90%', story_problem(json.dumps({**self.GOOD, 'thesis': 'Buyers place 90% of orders again.'}), keys, MATERIAL))
        self.assertIn('page keys', story_problem(json.dumps({**self.GOOD, 'messages': {'other': 'x'}}), keys, MATERIAL))


class BrandSeparationTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.own = Organization.objects.get(slug='dealpipe')

    def content(self, **rules):
        self.own.writing_rules = rules
        self.own.save()
        return brand_content(self.own)

    def test_another_brokerage_is_recognised_without_its_final_s_or_space(self):
        self.assertEqual(named_brand('Presented by Website Closer', ['Website Closers']), 'Website Closers')
        self.assertEqual(named_brand('Presented by websiteclosers.com', ['Website Closers']), 'Website Closers')
        self.assertIsNone(named_brand('Presented by DealPipe', ['Website Closers'], 'DealPipe'))

    def test_text_naming_another_brokerage_is_left_out_and_critical(self):
        brand = self.content(cimNotice='Website Closer', cimAbout='Website Closer')
        self.assertNotIn('website closer', brand['notice'].lower())
        self.assertEqual(brand['about'], '')
        self.assertIn('critical', [severity for severity, _m in brand['findings']])
        self.assertIn('DealPipe', brand['notice'])  # the standard notice, in this brand's name

    def test_a_full_notice_is_used_as_written_and_a_short_one_completed(self):
        full = 'Confidentiality: ' + 'This memorandum is confidential and for evaluation only. ' * 5
        self.assertEqual(self.content(cimNotice=full, cimAbout='A brokerage.')['notice'], full.strip())
        short = self.content(cimNotice='Confidential.', cimAbout='A brokerage.')
        # its text opens the titled first box, never a box without a title
        self.assertTrue(short['notice'].startswith('Confidentiality: Confidential. This memorandum'))
        self.assertIn('No offer:', short['notice'])
        self.assertEqual([s for s, _m in short['findings']], ['minor'])


class BrandSettingsApiTest(ApiTestBase):
    def patch(self, data):
        return self.send('patch', f'/api/admin/brands/{self.wc.id}', data)

    def test_the_owner_sets_contacts_font_cover_and_source_notes(self):
        self.broker.is_owner = True
        self.broker.save()
        self.sign_in()
        response = self.patch({'cimContact': {'name': ' Ann  Lee ', 'email': 'ann@example.com', 'phone': ''}, 'cimFont': 'Arial',
                               'cimCoverStyle': 'solid', 'cimSourceNotes': 'none', 'cimFooter': 'Strictly confidential'})
        self.assertEqual(response.status_code, 200, response.content)
        brand = response.json()['brand']
        self.assertEqual(brand['cimContact'], {'name': 'Ann Lee', 'email': 'ann@example.com'})
        self.assertEqual((brand['cimFont'], brand['cimCoverStyle'], brand['cimSourceNotes']), ('Arial', 'solid', 'none'))
        self.wc.refresh_from_db()
        self.assertEqual(self.wc.writing_rules['cimFooter'], 'Strictly confidential')
        self.assertEqual(self.patch({'cimFont': 'Papyrus'}).status_code, 400)
        self.assertEqual(self.patch({'cimContact': {'email': 'not an email'}}).status_code, 400)

    def test_an_administrators_change_waits_for_the_owner(self):
        self.sign_in('admin@example.com')
        response = self.patch({'cimFont': 'Arial'})
        self.assertEqual(response.status_code, 200, response.content)
        self.wc.refresh_from_db()
        self.assertNotEqual(self.wc.writing_rules.get('cimFont'), 'Arial')
        self.assertIn('cimFont', response.json()['brand']['pendingChanges']['changes'])


class DamageTest(SimpleTestCase):
    def test_a_correction_may_not_cut_words_or_gut_a_layout(self):
        from collateral.editor import _damaged
        from collateral.modules import shortened, to_text

        steps = {'steps': [{'title': f'Step {c}', 'text': 'Done by the team.'} for c in 'ABCD']}
        page = {'template': 'flow', 'body': to_text(steps)}
        self.assertIn('at least 3 steps', _damaged(page, to_text({'steps': steps['steps'][:1]})))
        self.assertIsNone(_damaged(page, to_text({'steps': steps['steps'][:3]})))
        self.assertIn('longer than 40', shortened('## Figures\n\u2022 8%-12% | Management-estimated typical affiliate commission rate | Sales'))
        self.assertIsNone(shortened(to_text({**steps, 'takeaway': {'label': 'Pace', 'text': 'Four steps.'}})))

    def test_a_figure_tile_shows_digits(self):
        from collateral.writer import parse_reply

        stats = [{'value': v, 'label': 'Clinics', 'note': ''} for v in ('five', 'Twenty-five', '87%', 'five to seven')]
        found = parse_reply(json.dumps({'template': 'stats-cards', 'lede': 'x', 'stats': stats}))['modules']['stats']
        self.assertEqual([s['value'] for s in found], ['5', '25', '87%', 'five to seven'])

    def test_a_website_in_square_brackets_is_put_in_round_ones(self):
        from collateral.writer import _tidy

        self.assertEqual(_tidy('SellerForce presents Cedar Row [cedarrow.example], a clinic.'),
                         'SellerForce presents Cedar Row (cedarrow.example), a clinic.')
        self.assertEqual(_tidy('Cedar Row [insert name]'), 'Cedar Row [insert name]')  # still caught as a placeholder
