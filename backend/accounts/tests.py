import io
import shutil
import tempfile
from pathlib import Path

from django.core.management import call_command
from django.test import TestCase, override_settings

from accounts.models import Membership, Organization, User
from deals.permissions import user_role


class SeedTestAccountsTest(TestCase):
    def setUp(self):
        self.media = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        overrides = override_settings(PRIVATE_MEDIA_ROOT=self.media)
        overrides.enable()
        self.addCleanup(overrides.disable)

    def run_seed(self, *args):
        out = io.StringIO()
        call_command('seed_test_accounts', *args, stdout=out)
        return out.getvalue()

    def test_creates_every_role_and_is_idempotent(self):
        self.run_seed('--password', 'shared_password_123')
        brands = Organization.objects.count()
        self.assertEqual(User.objects.filter(email__endswith='@dealhack.test').count(), 1 + 3 * brands)
        self.assertEqual(user_role(User.objects.get(email='owner@dealhack.test')), 'owner')
        self.assertEqual(user_role(User.objects.get(email='admin.website@dealhack.test')), 'admin')
        broker = User.objects.get(email='broker1.website@dealhack.test')
        self.assertEqual(user_role(broker), 'broker')
        self.assertTrue(broker.check_password('shared_password_123'))
        wc = Organization.objects.get(slug='website-closers')
        self.assertEqual(wc.email_recipients['admin'], ['admin.website@dealhack.test'])
        self.assertTrue((self.media / 'test_accounts.csv').exists())

        out = self.run_seed()  # second run: nothing duplicated, passwords kept
        self.assertEqual(User.objects.filter(email__endswith='@dealhack.test').count(), 1 + 3 * brands)
        self.assertEqual(Membership.objects.filter(user=broker).count(), 1)
        broker.refresh_from_db()
        self.assertTrue(broker.check_password('shared_password_123'))
        self.assertIn('unchanged', out)

        self.run_seed('--reset')
        broker.refresh_from_db()
        self.assertFalse(broker.check_password('shared_password_123'))

    def test_keeps_existing_admin_address(self):
        wc = Organization.objects.get(slug='website-closers')
        wc.email_recipients = {'admin': ['real-admin@client.example']}
        wc.save()
        self.run_seed()
        wc.refresh_from_db()
        self.assertEqual(wc.email_recipients['admin'], ['real-admin@client.example'])
