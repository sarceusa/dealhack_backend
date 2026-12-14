"""SEC-01 groundwork (docs/SECURITY_PRECHECK.md): every API view checks access, and only the intended pages are served
without signing in."""
from django.http import JsonResponse
from django.test import Client, SimpleTestCase, override_settings
from django.urls import Resolver404, resolve

from .access_inventory import PUBLIC, describe, inventory
from .views import api_view


@api_view('GET')
def unchecked(request, deal_id):
    """Reads a deal without get_deal() (a test fixture; the helper is only named here)."""
    # get_deal(request, deal_id) is what a real view would call.
    return JsonResponse({'deal': str(deal_id), 'by': request.user.email})


class AccessInventoryTest(SimpleTestCase):
    def test_every_api_view_checks_access_or_is_public_by_design(self):
        rows = inventory()
        self.assertGreater(len(rows), 100)
        self.assertEqual([(r['route'], r['flag']) for r in rows if r['flag']], [])
        self.assertEqual({r['name'] for r in rows if r['kind'] == 'public'}, set(PUBLIC))
        sellers = {r['route'] for r in rows if r['kind'] == 'seller link'}
        self.assertTrue(sellers)
        self.assertTrue(all(route.startswith('api/seller/<str:token>') for route in sellers))

    def test_djangos_own_account_pages_are_not_served(self):
        # The app has its own sign-in and password reset (api/auth/...); Django's built-in pages were a second,
        # unused way in (a password reset outside the app's outbox and audit trail).
        for path in ('/accounts/login/', '/accounts/password_reset/', '/accounts/reset/MQ/set-password/'):
            with self.subTest(path=path), self.assertRaises(Resolver404):
                resolve(path)

    def test_with_the_https_redirect_on_the_health_check_still_answers_over_http(self):
        # Railway checks /healthz/ over plain HTTP; every other path is sent to HTTPS (DJANGO_SECURE_SSL_REDIRECT=1).
        with override_settings(SECURE_SSL_REDIRECT=True):
            client = Client()
            self.assertEqual(client.get('/healthz/').status_code, 200)
            response = client.get('/api/auth/login')
            self.assertEqual(response.status_code, 301)
            self.assertTrue(response['Location'].startswith('https://'))


class DetectionTest(SimpleTestCase):
    def test_a_check_named_only_in_a_comment_or_docstring_does_not_count(self):
        row = describe(unchecked)
        self.assertNotIn('deal', row['checks'])
        self.assertTrue(row['flag'])

    def test_using_request_user_is_own_account_only_for_listed_views(self):
        self.assertNotEqual(describe(unchecked)['kind'], 'own account')

    def test_routes_outside_the_api_are_inventoried_too(self):
        rows = {r['route']: r for r in inventory()}
        self.assertEqual(rows['healthz/']['kind'], 'public')
        self.assertEqual(rows['references/']['kind'], 'staff only')
        self.assertEqual(rows['references/<str:reference_id>/']['kind'], 'staff only')
        self.assertEqual(rows['admin/']['kind'], 'django admin')
        self.assertFalse(any(route.startswith('admin/') and route != 'admin/' for route in rows))
