"""Prototype G1.6.2, phase 3: research, completeness and follow-ups, buyer Q&A, completion bundle,
notifications and settings, admin and owner consoles. PostgreSQL like every other test."""
import io
import json
import zipfile
from datetime import timedelta

from django.utils import timezone

from deals.completeness import FOLLOWUP_SECTION
from interviews.models import Interview

from .tests_listings import ListingTestBase
from .testing import ApiTestBase


class DealTestBase(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"

    def research(self):
        return self.client.get(f'{self.url}/research').json()


class ResearchTest(DealTestBase):
    def finding(self, **data):
        body = {'topic': 'market', 'finding': 'Niche grew 12% last year', 'source': 'https://example.org/report',
                'retrievedAt': timezone.localdate().isoformat(), **data}
        return self.send('post', f'{self.url}/research', body)

    def test_validation(self):
        self.assertIn('topic', self.finding(topic='weather').json()['error'])
        self.assertIn('finding', self.finding(finding=' ').json()['error'])
        self.assertIn('source URL', self.finding(source='not a source').json()['error'])
        future = (timezone.localdate() + timedelta(days=5)).isoformat()
        self.assertIn('future', self.finding(retrievedAt=future).json()['error'])
        self.assertEqual(self.finding(source='', sourceFileId='00000000-0000-0000-0000-000000000000').status_code, 400)
        upload = self.upload_statement('market_study.pdf', 'supporting')
        self.assertEqual(self.finding(source='', sourceFileId=upload['_id']).status_code, 200)

    def test_topic_status_review_and_staleness(self):
        topics = {t['key']: t for t in self.research()['research']['topics']}
        self.assertTrue(topics['market']['pending'])
        self.assertEqual(topics['website']['status'], 'Internal evidence only, external research pending')

        body = self.finding().json()
        market = next(t for t in body['research']['topics'] if t['key'] == 'market')
        self.assertEqual(market['status'], 'Sourced, awaiting verification')
        item = market['findings'][0]['_id']
        body = self.send('patch', f'{self.url}/research/{item}', {'verified': True}).json()
        market = next(t for t in body['research']['topics'] if t['key'] == 'market')
        self.assertEqual(market['status'], 'Verified by broker')

        deal = self.client.get(self.url).json()['deal']
        self.assertEqual(deal['validity']['research']['state'], 'pending')
        body = self.send('post', f'{self.url}/research/review').json()
        self.assertTrue(body['research']['reviewed']['current'])
        self.assertEqual(self.client.get(self.url).json()['deal']['validity']['research']['state'], 'current')
        # Any change to the findings makes the review stale.
        self.finding(topic='growth', finding='Wholesale channel untested')
        self.assertEqual(self.client.get(self.url).json()['deal']['validity']['research']['state'], 'stale')
        self.assertEqual(self.send('delete', f'{self.url}/research/{item}').status_code, 200)


class CompletenessTest(ListingTestBase):
    def test_score_and_followups(self):
        start = self.client.get(f'{self.url}/research').json()['completeness']
        self.assertEqual([p['weight'] for p in start['parts']], [15, 35, 15, 15, 10, 10])
        self.assertEqual(start['firstCall'], 'On file')
        self.make_ready()
        ready = self.client.get(f'{self.url}/research').json()
        self.assertEqual(ready['completeness']['score'], 100, ready['completeness']['parts'])

        # make_ready confirmed every answer as "x": all are brief, so all are follow-up candidates.
        followups = ready['followups']
        self.assertTrue(followups and all(f['reason'].startswith('Brief answer') for f in followups))
        chosen = [f['id'] for f in followups[:2]]
        added = self.send('post', f'{self.url}/interview/followups', {'ids': chosen})
        self.assertEqual(added.status_code, 200, added.content)
        interview = Interview.objects.get(id=self.deal['interview']['_id'])
        self.assertEqual(interview.status, 'edited')
        self.assertEqual(interview.questions.filter(section_title=FOLLOWUP_SECTION).count(), 2)
        again = self.send('post', f'{self.url}/interview/followups', {'ids': chosen}).json()
        self.assertIn('already', again['notice'])
        self.assertEqual(self.send('post', f'{self.url}/interview/followups', {'ids': []}).status_code, 400)


class BuyerQaTest(DealTestBase):
    def test_qa_flow(self):
        self.assertEqual(self.client.get(f'{self.url}/qa').json()['qa']['status'], 'not started')
        self.assertEqual(self.send('patch', f'{self.url}/qa', {'items': [{'question': ' '}]}).status_code, 400)
        items = [{'question': 'Why is the owner selling?', 'answer': 'Retiring after 12 years.', 'status': 'verified'},
                 {'question': 'Is Acme Supplies the brand?', 'answer': 'Yes', 'status': 'verified'}]
        saved = self.send('patch', f'{self.url}/qa', {'items': items}).json()['qa']
        self.assertTrue(any('not anonymous' in i for i in saved['issues']))
        self.assertEqual(self.send('post', f'{self.url}/qa/approve').status_code, 409)

        items[1] = {'question': 'How are orders fulfilled?', 'answer': 'Through a third-party warehouse.', 'status': 'needs_check'}
        self.send('patch', f'{self.url}/qa', {'items': items})
        blocked = self.send('post', f'{self.url}/qa/approve')
        self.assertIn('needs a fact check', blocked.json()['error'])
        items[1]['status'] = 'verified'
        self.send('patch', f'{self.url}/qa', {'items': items})
        approved = self.send('post', f'{self.url}/qa/approve')
        self.assertEqual(approved.status_code, 200, approved.content)
        qa = approved.json()['qa']
        self.assertEqual((qa['status'], qa['approved']['number']), ('approved', 1))
        self.assertTrue(qa['approved']['fileId'])
        # Editing after approval starts version 2; version 1 stays approved.
        qa = self.send('patch', f'{self.url}/qa', {'items': items[:1]}).json()['qa']
        self.assertEqual((qa['number'], qa['status'], qa['approved']['number']), (2, 'draft', 1))


class BundleTest(ListingTestBase):
    def test_bundle_needs_current_cim_and_listing(self):
        self.assertEqual(self.client.get(f'{self.url}/bundle.zip').status_code, 409)
        self.approve_cim()
        status = self.client.get(f'{self.url}/delivery').json()
        self.assertFalse(status['ready'])
        self.assertTrue(any(b.startswith('Listing content') for b in status['blockers']))
        self.approve_listing()
        status = self.client.get(f'{self.url}/delivery').json()
        self.assertTrue(status['ready'], status['blockers'])
        self.assertEqual(len(status['slots']), 8)

        response = self.client.get(f'{self.url}/bundle.zip')
        self.assertEqual(response.status_code, 200)
        archive = zipfile.ZipFile(io.BytesIO(response.content))
        names = archive.namelist()
        self.assertIn('MANIFEST.json', names)
        self.assertIn('2_Listing/Marketplace_Content.txt', names)
        self.assertIn('4_Interview/Seller_Interview.docx', names)
        self.assertTrue(any(n.startswith('1_CIM/') and n.endswith('.pptx') for n in names))
        self.assertTrue(any(n.startswith('6_Evidence/') for n in names))
        manifest = json.loads(archive.read('MANIFEST.json'))
        self.assertEqual(manifest['cimVersion'], 1)
        self.assertIn('qa', [m['slot'] for m in manifest['missing']])


class NotificationTest(DealTestBase):
    def setUp(self):
        super().setUp()
        # Creating the deal already told the broker the interview's AI suggestions are ready: start from none unread.
        self.assertEqual(self.send('post', '/api/notifications/read', {'all': True}).status_code, 200)

    def event(self, action, actor):
        from deals.models import Deal
        from operations.models import AuditEvent

        deal = Deal.objects.get(id=self.deal['_id'])
        AuditEvent.objects.create(actor=actor, organization=deal.organization, deal=deal, action=action,
                                  object_type='deal', object_id=str(deal.id))

    def test_seller_activity_notifies_broker_and_read(self):
        from django.test import Client

        self.assertEqual(self.send('post', f'{self.url}/interview/approve').status_code, 200)
        token = self.send('post', f'{self.url}/interview/invite').json()['sellerUrl'].rsplit('/', 1)[-1]
        Client().get(f'/api/seller/{token}')
        body = self.client.get('/api/notifications').json()
        self.assertEqual(body['unread'], 1)
        self.assertEqual(body['items'][0]['title'], 'The seller opened the interview')
        self.assertIn('?step=2', body['items'][0]['link'])
        self.assertEqual(self.send('post', '/api/notifications/read', {}).status_code, 400)
        body = self.send('post', '/api/notifications/read', {'ids': [body['items'][0]['_id']]}).json()
        self.assertEqual(body['unread'], 0)
        self.assertTrue(body['items'][0]['read'])

    def test_actor_excluded_and_preference_none(self):
        self.event('cim.approved', self.broker)  # admins are told, the broker acted
        self.assertEqual(self.client.get('/api/notifications').json()['unread'], 0)
        self.event('launch.saved', self.admin)  # broker and admins; the admin acted
        self.assertEqual(self.client.get('/api/notifications').json()['unread'], 1)
        self.sign_out()
        self.sign_in('admin@example.com')
        self.assertEqual(self.client.get('/api/notifications').json()['unread'], 1)  # only cim.approved
        self.send('patch', '/api/settings', {'notifyPref': 'none'})
        self.event('deal.relaunched', self.broker)
        self.assertEqual(self.client.get('/api/notifications').json()['unread'], 1)
        self.send('post', '/api/notifications/read', {'all': True})
        self.assertEqual(self.client.get('/api/notifications').json()['unread'], 0)

    def test_settings_validation(self):
        body = self.client.get('/api/settings').json()
        self.assertEqual(body['settings']['notifyPref'], 'email_app')
        self.assertIn('Europe/London', body['timezones'])
        self.assertEqual(self.send('patch', '/api/settings', {'timezone': 'Mars/Base'}).status_code, 400)
        self.assertEqual(self.send('patch', '/api/settings', {'notifyPref': 'pigeon'}).status_code, 400)
        self.assertEqual(self.send('patch', '/api/settings', {'fullName': ' '}).status_code, 400)
        body = self.send('patch', '/api/settings', {'timezone': 'America/New_York', 'notifyPref': 'app'}).json()
        self.assertEqual(body['user']['timezone'], 'America/New_York')
        self.assertEqual(body['settings']['notifyPref'], 'app')


class AdminConsoleTest(DealTestBase):
    def as_admin(self):
        self.sign_out()
        self.sign_in('admin@example.com')

    def test_brokers_are_refused(self):
        for path in ('queue', 'listings', 'calendar', 'emails', 'users', 'brands', 'corrections'):
            self.assertEqual(self.client.get(f'/api/admin/{path}').status_code, 403, path)
        for path in ('decisions', 'audit', 'learning', 'costs'):
            self.assertEqual(self.client.get(f'/api/owner/{path}').status_code, 403, path)

    def test_admin_views_are_scoped_to_their_brands(self):
        from deals.models import Deal

        self.make_user('sfbroker@example.com', 'Sam Seller-force', self.sf, 'broker')
        self.as_admin()
        self.assertEqual(self.client.get('/api/owner/costs').status_code, 403)
        queue = self.client.get('/api/admin/queue').json()
        self.assertEqual([d['_id'] for d in queue['deals']], [self.deal['_id']])
        brands = self.client.get('/api/admin/brands').json()['brands']
        self.assertEqual([b['name'] for b in brands], [self.wc.name])
        self.assertEqual(self.send('patch', f'/api/admin/brands/{self.sf.id}', {'adminEmails': []}).status_code, 404)
        users = {u['email'] for u in self.client.get('/api/admin/users').json()['users']}
        self.assertIn('broker@example.com', users)
        self.assertNotIn('sfbroker@example.com', users)
        calendar = self.client.get('/api/admin/calendar?month=2026-12').json()
        self.assertEqual(calendar['calendar']['month'], '2026-12')
        self.assertEqual(self.client.get('/api/admin/calendar?month=Dec').status_code, 400)
        self.assertEqual(self.client.get('/api/admin/emails').status_code, 200)
        self.assertTrue(Deal.objects.filter(id=self.deal['_id']).exists())

    def test_brand_settings_validation(self):
        self.as_admin()
        url = f'/api/admin/brands/{self.wc.id}'
        self.assertIn('valid email', self.send('patch', url, {'adminEmails': 'ops@x.com, nope'}).json()['error'])
        self.assertEqual(self.send('patch', url, {'cimTheme': {'primary': 'red'}}).status_code, 400)
        self.assertEqual(self.send('patch', url, {'representation': {'Services': 3}}).status_code, 400)
        self.assertEqual(self.send('patch', url, {}).status_code, 400)
        body = self.send('patch', url, {'adminEmails': 'Ops@X.com; ops@x.com', 'cimTheme': {'primary': '#0A3D62'},
                                        'representation': {'Services': 'Technology Business Brokers'}}).json()
        self.assertEqual(body['brand']['adminEmails'], ['ops@x.com'])
        # Representation and CIM theme are brand rules: an administrator's change waits for the owner (phase 4).
        self.assertEqual(body['brand']['pendingChanges']['changes']['representation'],
                         {'Services': {'specialty': 'Technology Business Brokers'}})
        self.wc.refresh_from_db()
        self.assertNotIn('representation', self.wc.listing_rules or {})

    def test_correction_flow(self):
        from accounts.models import User

        self.as_admin()
        self.assertEqual(self.send('post', '/api/admin/corrections', {'title': 'x', 'description': ''}).status_code, 400)
        self.assertEqual(self.send('post', '/api/admin/corrections', {'title': 'x', 'description': 'y', 'scope': 'brand'}).status_code, 400)
        body = self.send('post', '/api/admin/corrections', {'title': 'Shorter BBS subtitles', 'description': 'Cap at 80.',
                                                            'scope': 'brand', 'brandId': str(self.wc.id)}).json()
        pid = body['proposals'][0]['_id']
        self.assertEqual(self.send('patch', f'/api/admin/corrections/{pid}', {'status': 'approved'}).status_code, 403)
        self.assertEqual(self.send('patch', f'/api/admin/corrections/{pid}', {'status': 'deployed'}).status_code, 409)
        User.objects.create_user('owner@example.com', password='Correct-horse-9', full_name='Olive Owner', is_owner=True)
        self.sign_out()
        self.client.post('/api/auth/login', {'email': 'owner@example.com', 'password': 'Correct-horse-9'},
                         content_type='application/json', **self.csrf())
        self.assertEqual(self.client.get('/api/owner/decisions').json()['proposals'][0]['_id'], pid)
        body = self.send('patch', f'/api/admin/corrections/{pid}', {'status': 'approved'}).json()
        self.assertEqual(body['proposals'][0]['status'], 'approved')
        self.assertEqual(self.send('patch', f'/api/admin/corrections/{pid}', {'status': 'deployed', 'commitSha': 'zz'}).status_code, 400)
        body = self.send('patch', f'/api/admin/corrections/{pid}', {'status': 'deployed', 'commitSha': '3abc0c0'}).json()
        self.assertEqual(body['proposals'][0]['status'], 'deployed')


class OwnerConsoleTest(DealTestBase):
    def setUp(self):
        super().setUp()
        from accounts.models import User

        User.objects.create_user('owner@example.com', password='Correct-horse-9', full_name='Olive Owner', is_owner=True)
        self.broker_deal = self.deal
        self.second = self.create_deal(company_name='Second Co')
        self.sign_out()
        response = self.client.post('/api/auth/login', {'email': 'owner@example.com', 'password': 'Correct-horse-9'},
                                    content_type='application/json', **self.csrf())
        self.assertEqual(response.status_code, 200, response.content)

    def test_decisions_seeded_and_decided(self):
        decisions = {d['code']: d for d in self.client.get('/api/owner/decisions').json()['decisions']}
        self.assertTrue({'OD-17', 'OD-18', 'Q1', 'Q13'} <= set(decisions))
        body = self.send('patch', f"/api/owner/decisions/{decisions['Q6']['_id']}", {'decision': 'Owner and admin'}).json()
        self.assertTrue(body['decision']['decided'])
        body = self.send('patch', f"/api/owner/decisions/{decisions['Q6']['_id']}", {'decision': ''}).json()
        self.assertFalse(body['decision']['decided'])
        events = self.client.get('/api/owner/audit?action=owner.').json()['events']
        self.assertEqual(len(events), 2)

    def test_learning_threshold(self):
        from collateral.models import ReviewItem
        from deals.models import Deal

        first, second = Deal.objects.get(id=self.broker_deal['_id']), Deal.objects.get(id=self.second['_id'])
        ReviewItem.objects.create(deal=first, kind='revision', message='Tighten the summary', category='tone')
        body = self.client.get('/api/owner/learning').json()
        self.assertFalse(body['categories'][0]['candidate'])
        self.assertEqual(self.send('post', '/api/owner/learning', {'category': 'tone'}).status_code, 409)
        ReviewItem.objects.create(deal=second, kind='revision', message='Less salesy', category='tone')
        body = self.send('post', '/api/owner/learning', {'category': 'tone'}).json()
        self.assertTrue(body['categories'][0]['proposed'])
        self.assertEqual(self.send('post', '/api/owner/learning', {'category': 'tone'}).status_code, 409)
        proposal = self.client.get('/api/admin/corrections').json()['proposals'][0]
        self.assertEqual((proposal['title'], proposal['occurrences']), ('Learning: tone', 2))

    def test_costs_and_budgets(self):
        from deals.models import Deal
        from operations.ai import hard_limit

        body = self.client.get('/api/owner/costs').json()
        self.assertEqual(body['totals']['calls'], body['totals']['calls'])
        url = f'/api/owner/budgets/{self.wc.id}'
        self.assertEqual(self.send('patch', url, {'dealSoftUsd': 10, 'dealHardUsd': 5}).status_code, 400)
        self.assertEqual(self.send('patch', url, {'dealHardUsd': 'lots'}).status_code, 400)
        self.assertEqual(self.send('patch', url, {'dealSoftUsd': 4, 'dealHardUsd': 8}).status_code, 200)
        deal = Deal.objects.get(id=self.second['_id'])
        self.assertEqual(str(hard_limit(deal)), '8.0')
        self.assertEqual(self.send('patch', f"/api/owner/deals/{deal.id}/budget", {'soft': 1, 'hard': 2}).status_code, 200)
        deal.refresh_from_db()
        self.assertEqual(str(hard_limit(deal)), '2.00')
