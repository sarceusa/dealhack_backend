import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings

from accounts.models import Membership, Organization, User
from deals.models import Deal, StoredFile
from operations.models import AuditEvent

PASSWORD = 'long_random_password_9'
NEW_DEAL = {
    'companyName': 'Acme Supplies', 'brand': 'Website Closers', 'sellerName': 'Ann Owner',
    'sellerEmail': 'ann@acme.test', 'businessType': 'E-commerce', 'description': 'Sells supplies online',
    'website': 'acme.test', 'askingPrice': '1500000', 'earnings': '400000', 'openPrice': False,
    'firstCall': {'transcript': 'We talked about growth.', 'summary': '', 'link': 'https://meet.test/abc', 'notes': ''},
}


class ApiTest(TestCase):
    def setUp(self):
        self.wc = Organization.objects.get(slug='website-closers')
        self.sf = Organization.objects.get(slug='sellerforce')
        self.broker = self.make_user('broker@example.com', 'Bea Broker', self.wc, 'broker')
        self.other = self.make_user('other@example.com', 'Oscar Other', self.wc, 'broker')
        self.admin = self.make_user('admin@example.com', 'Ada Admin', self.wc, 'admin')
        self.client = Client(enforce_csrf_checks=True)

    def make_user(self, email, name, org, role):
        user = User.objects.create_user(email, password=PASSWORD, full_name=name)
        Membership.objects.create(user=user, organization=org, role=role)
        return user

    def csrf(self):
        self.client.get('/api/auth/me')
        return {'HTTP_X_CSRFTOKEN': self.client.cookies['csrftoken'].value}

    def sign_in(self, email):
        response = self.client.post('/api/auth/login', {'email': email, 'password': PASSWORD}, content_type='application/json', **self.csrf())
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['user']

    def create_deal(self, **changes):
        return self.client.post('/api/deals', {**NEW_DEAL, **changes}, content_type='application/json', **self.csrf())

    def test_login_flow(self):
        self.assertEqual(self.client.get('/api/auth/me').status_code, 401)
        user = self.sign_in('broker@example.com')
        self.assertEqual((user['name'], user['role'], user['brand']), ('Bea Broker', 'broker', 'Website Closers'))
        self.assertEqual(self.client.get('/api/auth/me').json()['user']['email'], 'broker@example.com')
        self.client.post('/api/auth/logout', **self.csrf())
        self.assertEqual(self.client.get('/api/auth/me').status_code, 401)

    def test_wrong_password(self):
        response = self.client.post('/api/auth/login', {'email': 'broker@example.com', 'password': 'nope'}, content_type='application/json', **self.csrf())
        self.assertEqual(response.status_code, 401)

    def test_csrf_required(self):
        response = self.client.post('/api/auth/login', {'email': 'broker@example.com', 'password': PASSWORD}, content_type='application/json')
        self.assertEqual(response.status_code, 403)

    def test_requires_sign_in(self):
        self.assertEqual(self.client.get('/api/deals').status_code, 401)

    def test_create_and_read_deal(self):
        self.sign_in('broker@example.com')
        response = self.create_deal()
        self.assertEqual(response.status_code, 201, response.content)
        deal = response.json()['deal']
        self.assertEqual(deal['code'], 'WC-0001')
        self.assertEqual(deal['brokerName'], 'Bea Broker')
        self.assertEqual(deal['interview']['status'], 'generated')
        self.assertEqual(deal['firstCall']['transcript'], 'We talked about growth.')
        self.assertEqual(deal['firstCall']['link'], 'https://meet.test/abc')
        self.assertEqual(deal['earnings'], 400000.0)
        self.assertTrue(deal['interview']['questions'])
        self.assertEqual(self.create_deal().json()['deal']['code'], 'WC-0002')
        self.assertEqual(len(self.client.get('/api/deals').json()['deals']), 2)
        detail = self.client.get(f"/api/deals/{deal['_id']}").json()['deal']
        self.assertEqual(detail['cim']['versions'], [])
        self.assertTrue(AuditEvent.objects.filter(action='deal.created').exists())

    def test_minimal_deal_without_optional_fields(self):
        self.sign_in('broker@example.com')
        response = self.create_deal(website='', askingPrice='', earnings='', firstCall={})
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()['deal']['website'], '')

    def test_validation(self):
        self.sign_in('broker@example.com')
        self.assertEqual(self.create_deal(companyName='').status_code, 400)
        bad_email = self.create_deal(sellerEmail='not-an-email')
        self.assertEqual(bad_email.status_code, 400)
        self.assertIn('Seller email:', bad_email.json()['error'])
        self.assertEqual(self.create_deal(askingPrice='-5').status_code, 400)
        self.assertEqual(self.create_deal(brand='SellerForce').status_code, 403)  # not a member
        self.assertEqual(Deal.objects.count(), 0)

    def test_deal_visibility(self):
        self.sign_in('broker@example.com')
        deal_id = self.create_deal().json()['deal']['_id']
        self.client.post('/api/auth/logout', **self.csrf())
        self.sign_in('other@example.com')
        self.assertEqual(self.client.get(f'/api/deals/{deal_id}').status_code, 404)
        self.assertEqual(self.client.get('/api/deals').json()['deals'], [])
        self.client.post('/api/auth/logout', **self.csrf())
        self.sign_in('admin@example.com')
        self.assertEqual(self.client.get(f'/api/deals/{deal_id}').status_code, 200)
        self.assertEqual(self.client.get('/api/deals/stats/summary').json()['total'], 1)

    def test_file_upload(self):
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        with override_settings(PRIVATE_MEDIA_ROOT=media):
            self.sign_in('broker@example.com')
            deal_id = self.create_deal().json()['deal']['_id']
            good = SimpleUploadedFile('p&l.pdf', b'%PDF-1.4 test', content_type='application/pdf')
            response = self.client.post(f'/api/deals/{deal_id}/files', {'file': good, 'category': 'financial'}, **self.csrf())
            self.assertEqual(response.status_code, 201, response.content)
            stored = StoredFile.objects.get(storage_key__isnull=False)
            self.assertEqual(len(stored.sha256), 64)
            bad = SimpleUploadedFile('run.exe', b'MZ', content_type='application/octet-stream')
            self.assertEqual(self.client.post(f'/api/deals/{deal_id}/files', {'file': bad}, **self.csrf()).status_code, 400)

    def test_unbuilt_endpoint(self):
        self.sign_in('broker@example.com')
        self.assertEqual(self.client.get('/api/not-built-yet').status_code, 501)
