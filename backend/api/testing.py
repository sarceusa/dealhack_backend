"""Shared helpers for API tests: CSRF-enforcing client, seeded brands, sign-in and deal creation."""
import shutil
import tempfile

from django.test import Client, TestCase, override_settings

from accounts.models import Membership, Organization, User

PASSWORD = 'long_random_password_9'
BRAND_TEXT = {'cimNotice': 'This memorandum is confidential. It is provided for evaluating a possible purchase only. It may not be '
                           'copied or shared. The information comes from the company and has not been verified; buyers rely on '
                           'their own investigation and advisers.',
              'cimAbout': 'A business brokerage that represents owners of online and traditional companies.'}
NEW_DEAL = {
    'companyName': 'Acme Supplies', 'brand': 'Website Closers', 'sellerName': 'Ann Owner',
    'sellerEmail': 'ann@acme.test', 'businessType': 'E-commerce', 'description': 'Sells supplies online',
    'website': 'acme.test', 'askingPrice': '1500000', 'earnings': '400000', 'openPrice': False,
    'firstCall': {'transcript': 'We talked about growth.', 'summary': '', 'link': 'https://meet.test/abc', 'notes': ''},
}


@override_settings(UNSPLASH_ACCESS_KEY='')  # no photo service from a test, whatever .env has; a class may set its own
class ApiTestBase(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        overrides = override_settings(
            PRIVATE_MEDIA_ROOT=self.media, JOBS_INLINE=True, JOBS_INLINE_BACKGROUND=False, FRONTEND_ORIGIN='http://front.test',
            EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
            CIM_AUTODRAFT=False,  # tests that need the automatic first CIM draft turn it on
            LISTING_AUTODRAFT=False,  # likewise the automatic first listing draft
        )
        overrides.enable()
        self.addCleanup(overrides.disable)
        self.wc = Organization.objects.get(slug='website-closers')
        self.sf = Organization.objects.get(slug='sellerforce')
        for org in (self.wc, self.sf):  # a configured brand: its CIM Important Notice and About Us text (owner console)
            org.writing_rules = {**(org.writing_rules or {}), **BRAND_TEXT}
            org.save(update_fields=['writing_rules'])
        self.broker = self.make_user('broker@example.com', 'Bea Broker', self.wc, 'broker')
        self.other = self.make_user('other@example.com', 'Oscar Other', self.wc, 'broker')
        self.admin = self.make_user('admin@example.com', 'Ada Admin', self.wc, 'admin')
        self.client = Client(enforce_csrf_checks=True)

    def make_user(self, email, name, org, role):
        user = User.objects.create_user(email, password=PASSWORD, full_name=name)
        Membership.objects.create(user=user, organization=org, role=role)
        return user

    def csrf(self):
        if 'csrftoken' not in self.client.cookies:
            self.client.get('/api/auth/me')
        return {'HTTP_X_CSRFTOKEN': self.client.cookies['csrftoken'].value}

    def sign_in(self, email='broker@example.com'):
        response = self.client.post('/api/auth/login', {'email': email, 'password': PASSWORD},
                                    content_type='application/json', **self.csrf())
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['user']

    def sign_out(self):
        self.client.post('/api/auth/logout', **self.csrf())

    def create_deal(self, **changes):
        response = self.client.post('/api/deals', {**NEW_DEAL, **changes}, content_type='application/json', **self.csrf())
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()['deal']

    def send(self, method, url, data=None, **extra):
        return getattr(self.client, method)(url, data or {}, content_type='application/json', **self.csrf(), **extra)

    def upload_statement(self, name='statements.pdf', category='financial'):
        """Upload a document to the deal at self.url and return its client file record."""
        from django.core.files.uploadedfile import SimpleUploadedFile

        upload = SimpleUploadedFile(name, b'%PDF-1.4 statements ' + name.encode(), content_type='application/pdf')
        response = self.client.post(f'{self.url}/files', {'file': upload, 'category': category}, **self.csrf())
        assert response.status_code == 201, response.content
        return next(f for f in response.json()['deal']['files'] if f['name'] == name)
