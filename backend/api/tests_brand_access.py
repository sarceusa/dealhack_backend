"""Who may create deals in which brokerage brand, and what the API and /auth/me say about it."""
from accounts.models import Membership, Organization, User
from deals.models import Deal

from .testing import NEW_DEAL, PASSWORD, ApiTestBase

NO_BRAND = "isn't linked to an active brokerage brand"


class BrandAccessTest(ApiTestBase):
    def post_deal(self, **changes):
        return self.client.post('/api/deals', {**NEW_DEAL, **changes}, content_type='application/json', **self.csrf())

    def test_inactive_membership_gets_a_clear_403(self):
        Membership.objects.filter(user=self.broker).update(is_active=False)
        self.sign_in()
        r = self.post_deal()
        self.assertEqual(r.status_code, 403)
        self.assertIn(NO_BRAND, r.json()['error'])
        self.assertEqual(Deal.objects.count(), 0)

    def test_user_without_membership_gets_a_clear_403(self):
        User.objects.create_user('lone@example.com', password=PASSWORD, full_name='Lone Broker')
        self.sign_in('lone@example.com')
        r = self.post_deal()
        self.assertEqual(r.status_code, 403)
        self.assertIn(NO_BRAND, r.json()['error'])

    def test_other_brand_names_the_brands_the_user_can_use(self):
        self.sign_in()
        r = self.post_deal(brand='SellerForce')
        self.assertEqual(r.status_code, 403)
        self.assertIn("can't create deals for SellerForce", r.json()['error'])
        self.assertIn('You can use: Website Closers', r.json()['error'])

    def test_switched_off_brand_is_named_as_switched_off(self):
        Organization.objects.filter(id=self.wc.id).update(is_active=False)
        self.sign_in()
        r = self.post_deal()
        self.assertEqual(r.status_code, 400)
        self.assertIn('Website Closers is switched off', r.json()['error'])

    def test_unknown_brand(self):
        self.sign_in()
        r = self.post_deal(brand='Nope Brokers')
        self.assertEqual(r.status_code, 400)
        self.assertIn('Unknown brokerage brand', r.json()['error'])

    def test_member_creates_in_own_brand(self):
        self.sign_in()
        self.assertEqual(self.post_deal().status_code, 201)

    def test_me_ignores_inactive_memberships_and_switched_off_brands(self):
        Membership.objects.create(user=self.broker, organization=self.sf, role='broker')
        Organization.objects.filter(id=self.wc.id).update(is_active=False)
        user = self.sign_in()
        self.assertEqual(user['brand'], 'SellerForce')
        self.assertEqual(user['brands'], ['SellerForce'])
        self.assertEqual(user['brandOptions'], ['SellerForce'])

    def test_me_for_inactive_membership_has_no_brand(self):
        Membership.objects.filter(user=self.broker).update(is_active=False)
        user = self.sign_in()
        self.assertEqual((user['brand'], user['brands'], user['brandOptions']), ('', [], []))
