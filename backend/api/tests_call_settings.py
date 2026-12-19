"""Booking without a link (D83): the owner sets up the company's call services once in the owner console (Zoom's
Server-to-Server app, Google's and Microsoft's OAuth apps; secrets encrypted, never shown again), DealHack makes the
meeting for every booking, and a new booking cannot carry a pasted link unless ALLOW_PASTED_LINK is on. Google and
Microsoft can be connected from the booking form itself (a popup that reports back). No service is ever called."""
import json
import urllib.parse
from unittest import mock

from django.test import override_settings

from accounts.models import User
from deals.models import MeetingBooking
from operations.models import AuditEvent, CallServiceSettings

from .testing import PASSWORD, ApiTestBase
from .tests_bookings import START, connect_fathom
from .tests_call_services import JOIN, FakeServices, http_error

NO_ENV = dict(ZOOM_ACCOUNT_ID='', ZOOM_CLIENT_ID='', ZOOM_CLIENT_SECRET='', GOOGLE_OAUTH_CLIENT_ID='',
              GOOGLE_OAUTH_CLIENT_SECRET='', MS_OAUTH_CLIENT_ID='', MS_OAUTH_CLIENT_SECRET='')
ZOOM_FORM = {'zoom': {'accountId': 'acct-1', 'clientId': 'zid-1', 'clientSecret': 'zoom-secret-1'}}


@override_settings(**NO_ENV)
class CallSettingsTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_user('owner@example.com', password=PASSWORD, full_name='Olga Owner', is_owner=True)
        self.fake = FakeServices()
        patcher = mock.patch('deals.callservices.urllib.request.urlopen', self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        from deals import callservices

        callservices._zoom_token.update(value='', until=0)

    def save(self, body):
        return self.send('put', '/api/owner/call-services', body)

    def test_only_the_owner_sets_up_call_services(self):
        self.sign_in()  # a broker
        self.assertEqual(self.client.get('/api/owner/call-services').status_code, 403)
        self.assertEqual(self.save(ZOOM_FORM).status_code, 403)

    def test_the_owner_saves_zoom_and_the_secret_is_encrypted_and_never_shown(self):
        self.sign_in('owner@example.com')
        response = self.save(ZOOM_FORM)
        self.assertEqual(response.status_code, 200, response.content)
        shown = json.dumps(response.json())
        self.assertNotIn('zoom-secret-1', shown)
        self.assertEqual(response.json()['zoom']['clientSecretSet'], True)
        self.assertEqual(response.json()['zoom']['accountId'], 'acct-1')
        self.assertEqual(response.json()['zoom']['ready'], True)
        row = CallServiceSettings.objects.get()
        self.assertNotIn('zoom-secret-1', row.zoom_client_secret_encrypted)
        self.assertTrue(AuditEvent.objects.filter(action='call_services.changed').exists())
        self.assertNotIn('zoom-secret-1', json.dumps(list(AuditEvent.objects.values_list('data', flat=True))))

    def test_an_empty_secret_keeps_the_stored_one(self):
        self.sign_in('owner@example.com')
        self.save(ZOOM_FORM)
        self.save({'zoom': {'accountId': 'acct-2', 'clientId': 'zid-1', 'clientSecret': ''}})
        from deals import callservices

        self.assertEqual(callservices.zoom_credentials(), ('acct-2', 'zid-1', 'zoom-secret-1'))

    def test_testing_zoom_says_whether_the_company_app_works(self):
        self.sign_in('owner@example.com')
        self.save(ZOOM_FORM)
        ok = self.send('post', '/api/owner/call-services/test/zoom').json()
        self.assertEqual(ok['ok'], True)
        token = self.fake.find('POST', 'zoom.us/oauth/token')[-1]
        self.assertIn('account_id=acct-1', token[1])
        from deals import callservices

        callservices._zoom_token.update(value='', until=0)

        def refuse(request, timeout=None):
            raise http_error(request.full_url, 401, {'reason': 'Invalid client_id or client_secret'})

        with mock.patch('deals.callservices.urllib.request.urlopen', refuse):
            failed = self.send('post', '/api/owner/call-services/test/zoom').json()
        self.assertEqual(failed['ok'], False)
        self.assertIn('Zoom refused', failed['message'])

    def test_the_last_test_result_is_kept_and_a_new_save_clears_it(self):
        self.sign_in('owner@example.com')
        self.save(ZOOM_FORM)
        self.assertEqual(self.client.get('/api/owner/call-services').json()['zoom']['test'], None)
        self.send('post', '/api/owner/call-services/test/zoom')
        tested = self.client.get('/api/owner/call-services').json()['zoom']['test']
        self.assertEqual(tested['ok'], True)
        self.assertTrue(tested['at'])
        self.save({'zoom': {'clientSecret': 'a-new-secret'}})
        self.assertEqual(self.client.get('/api/owner/call-services').json()['zoom']['test'], None)  # test it again

    def test_google_and_microsoft_show_the_redirect_url_to_register(self):
        self.sign_in('owner@example.com')
        self.save({'google': {'clientId': 'gid', 'clientSecret': 'gsecret'}})
        data = self.client.get('/api/owner/call-services').json()
        self.assertTrue(data['google']['ready'])
        self.assertTrue(data['google']['redirectUrl'].endswith('/api/connections/google/callback'))
        self.assertFalse(data['microsoft']['ready'])

    def test_a_broker_books_on_zoom_with_the_owner_console_set_up_and_no_link(self):
        self.sign_in('owner@example.com')
        self.save(ZOOM_FORM)
        self.sign_out()
        self.sign_in()
        connect_fathom(self.broker)
        body = {'title': 'Valuation call', 'attendeeEmail': 'ann@acme.test', 'startsAt': START.isoformat(),
                'minutes': 30, 'provider': 'zoom'}
        response = self.send('post', '/api/meetings/bookings', body)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()['booking']['link'], JOIN)
        self.assertTrue(self.fake.find('POST', 'zoom.us/oauth/token')[-1][3]['Authorization'].startswith('Basic '))


@override_settings(**NO_ENV)
class NoPastedLinkTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        connect_fathom(self.broker)

    def book(self, **changes):
        body = {'title': 'Valuation call', 'attendeeEmail': 'ann@acme.test', 'startsAt': START.isoformat(),
                'minutes': 30, 'provider': 'link', 'link': 'https://meet.google.com/abc-defg-hij', **changes}
        return self.send('post', '/api/meetings/bookings', body)

    def test_a_new_booking_cannot_carry_a_pasted_link(self):
        response = self.book()
        self.assertEqual(response.status_code, 400)
        self.assertIn('Owner', response.json()['error'])
        self.assertFalse(MeetingBooking.objects.exists())
        with override_settings(ALLOW_PASTED_LINK=True):
            self.assertEqual(self.book().status_code, 201)

    def test_an_earlier_booking_with_a_pasted_link_still_changes_and_cancels(self):
        with override_settings(ALLOW_PASTED_LINK=True):
            booking = self.book().json()['booking']
        moved = self.send('patch', f"/api/meetings/bookings/{booking['_id']}", {'title': 'Second call'})
        self.assertEqual(moved.status_code, 200, moved.content)
        self.assertEqual(self.send('post', f"/api/meetings/bookings/{booking['_id']}/cancel").status_code, 200)

    def test_the_calls_status_says_when_nothing_is_set_up(self):
        calls = self.client.get('/api/connections/calls').json()
        self.assertEqual(calls['choices'], [])
        self.assertEqual(calls['pasteAllowed'], False)


@override_settings(**NO_ENV)
class PopupConnectTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        CallServiceSettings.objects.create(google_client_id='gid', google_client_secret_encrypted=__import__(
            'accounts.crypto', fromlist=['encrypt']).encrypt('gsecret'))
        self.fake = FakeServices()
        patcher = mock.patch('deals.callservices.urllib.request.urlopen', self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_connecting_from_the_booking_form_reports_back_to_it(self):
        start = self.client.get('/api/connections/google/start', {'popup': '1'})
        self.assertEqual(start.status_code, 200, start.content)
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(start.json()['url']).query)['state'][0]
        done = self.client.get('/api/connections/google/callback', {'code': 'c', 'state': state})
        self.assertEqual(done.status_code, 302)
        self.assertIn('/connected.html?', done['Location'])
        self.assertIn('provider=google', done['Location'])
        failed = self.client.get('/api/connections/google/callback', {'code': 'c', 'state': state, 'error': 'access_denied'})
        self.assertIn('/connected.html?', failed['Location'])
        self.assertIn('error=', failed['Location'])
