"""OWN-03: each CIM correction is classified as company, industry, brand or platform scope (suggested automatically,
changeable by the broker), and owner learning groups repeated corrections by that scope."""
from collateral import cim as cim_service
from collateral.models import ReviewItem
from deals.models import Deal
from operations.models import ChangeProposal

from .tests_cim import CimTestBase
from .tests_phase3 import DealTestBase


class ClassifyScopeTest(DealTestBase):
    def scope(self, text):
        return cim_service.classify_scope(text, Deal.objects.get(id=self.deal['_id']))

    def test_the_deals_own_names_and_figures_are_company_scope(self):
        self.assertEqual(self.scope('Call Acme Supplies a retailer, not a wholesaler'), 'company')
        self.assertEqual(self.scope('Show the $1.2M revenue figure in the highlights'), 'company')
        self.assertEqual(self.scope('Always say Acme Supplies has loyal customers'), 'company')

    def test_industry_brand_and_platform_wording(self):
        self.assertEqual(self.scope('For e-commerce businesses, lead with repeat customers'), 'industry')
        self.assertEqual(self.scope('Explain the niche better, as for every business in this industry'), 'industry')
        self.assertEqual(self.scope('Use our brand colours on the cover page'), 'brand')
        self.assertEqual(self.scope('The logo is too small'), 'brand')
        self.assertEqual(self.scope('Always put the financial summary before the highlights'), 'platform')
        self.assertEqual(self.scope('Never use exclamation marks in any CIM'), 'platform')

    def test_anything_else_is_company_scope(self):
        self.assertEqual(self.scope('Make this page shorter'), 'company')


class RevisionScopeTest(CimTestBase):
    def test_the_scope_is_suggested_and_the_broker_can_change_it(self):
        self.make_ready()
        self.save_pages()
        deal = Deal.objects.get(id=self.deal['_id'])
        item = cim_service.request_revision(deal, 'Use our brand colours on the cover page', self.broker, page=1)
        self.assertEqual(item.scope, 'brand')
        item = cim_service.request_revision(deal, 'Use our brand colours on the cover page', self.broker, page=1,
                                            scope='company')
        self.assertEqual(item.scope, 'company')
        response = self.send('post', f'{self.url}/cim/revisions', {'instruction': 'Shorten this page', 'page': 1,
                                                                    'scope': 'everywhere'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('scope', response.json()['error'])
        response = self.send('post', f'{self.url}/cim/revisions', {'instruction': 'Shorten this page', 'page': 1,
                                                                    'scope': 'industry'})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(ReviewItem.objects.filter(kind='revision').order_by('-created_at').first().scope, 'industry')
        cim = response.json()['deal']['cim']
        self.assertEqual([s['value'] for s in cim['scopes']], ['company', 'industry', 'brand', 'platform'])
        self.assertEqual(cim['revisionRequests'][0]['scope'], 'industry')


class LearningScopeTest(DealTestBase):
    def setUp(self):
        super().setUp()
        from accounts.models import User

        User.objects.create_user('owner@example.com', password='Correct-horse-9', full_name='Olive Owner', is_owner=True)
        self.first = Deal.objects.get(id=self.deal['_id'])
        self.second = Deal.objects.get(id=self.create_deal(companyName='Second Co')['_id'])
        self.third = Deal.objects.get(id=self.create_deal(companyName='Third Co', businessType='SaaS')['_id'])
        self.sign_out()
        response = self.client.post('/api/auth/login', {'email': 'owner@example.com', 'password': 'Correct-horse-9'},
                                    content_type='application/json', **self.csrf())
        self.assertEqual(response.status_code, 200, response.content)

    def revise(self, deal, scope, category='Phrasing'):
        ReviewItem.objects.create(deal=deal, kind='revision', message='A correction', category=category, scope=scope)

    def rows(self):
        return self.client.get('/api/owner/learning').json()['categories']

    def row(self, scope, category='Phrasing'):
        return next((r for r in self.rows() if r['scope'] == scope and r['category'] == category), None)

    def test_industry_needs_two_deals_of_the_same_industry(self):
        self.revise(self.first, 'industry')
        self.revise(self.third, 'industry')  # SaaS, not E-commerce
        self.assertTrue(all(not r['candidate'] for r in self.rows()))
        self.revise(self.second, 'industry')
        row = self.row('industry')
        self.assertEqual((row['key'], row['deals'], row['candidate']), ('E-commerce', 2, True))
        body = self.send('post', '/api/owner/learning', {'category': 'Phrasing', 'scope': 'industry',
                                                         'key': 'E-commerce'}).json()
        self.assertTrue(next(r for r in body['categories'] if r['key'] == 'E-commerce')['proposed'])
        proposal = ChangeProposal.objects.get(scope='industry')
        self.assertEqual(proposal.payload.get('industry'), 'E-commerce')
        self.assertIn('E-commerce', proposal.title)

    def test_brand_candidates_carry_the_brand(self):
        self.revise(self.first, 'brand')
        self.revise(self.second, 'brand')
        row = self.row('brand')
        self.assertEqual((row['key'], row['label'], row['candidate']), (str(self.wc.id), self.wc.name, True))
        self.assertEqual(self.send('post', '/api/owner/learning', {'category': 'Phrasing', 'scope': 'brand',
                                                                   'key': str(self.wc.id)}).status_code, 200)
        self.assertEqual(ChangeProposal.objects.get(scope='brand').organization_id, self.wc.id)

    def test_company_scope_is_never_a_candidate(self):
        self.revise(self.first, 'company')
        self.revise(self.second, 'company')
        self.assertIsNone(self.row('company'))
        refused = self.send('post', '/api/owner/learning', {'category': 'Phrasing', 'scope': 'company'})
        self.assertEqual(refused.status_code, 409)

    def test_platform_counts_any_two_deals_and_older_requests_without_a_scope(self):
        self.revise(self.first, 'platform')
        self.revise(self.third, None)
        row = self.row('platform')
        self.assertEqual((row['deals'], row['candidate']), (2, True))
        self.assertEqual(self.send('post', '/api/owner/learning', {'category': 'Phrasing'}).status_code, 200)
        self.assertEqual(ChangeProposal.objects.get().scope, 'platform')
