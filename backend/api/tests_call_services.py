"""Bookings that create their own call (D81): the broker chooses Zoom (the company's Zoom account, set up once by an
administrator), Google Meet or Microsoft Teams (each broker connects their own account in Preferences), or pastes a
link. DealHack creates, changes and cancels the meeting there; Google and Outlook send the invitation themselves.
No service is ever called: urlopen is faked."""
import io
import json
import urllib.error
import urllib.parse
from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from deals.models import CallConnection, MeetingBooking
from operations.models import EmailMessage

from .testing import ApiTestBase
from .tests_bookings import START, connect_fathom

ZOOM = dict(ZOOM_ACCOUNT_ID='acct', ZOOM_CLIENT_ID='zid', ZOOM_CLIENT_SECRET='zsecret')
GOOGLE = dict(GOOGLE_OAUTH_CLIENT_ID='gid', GOOGLE_OAUTH_CLIENT_SECRET='gsecret')
MICROSOFT = dict(MS_OAUTH_CLIENT_ID='mid', MS_OAUTH_CLIENT_SECRET='msecret', MS_OAUTH_TENANT='common')
JOIN = 'https://us02web.zoom.us/j/123456789'
HANGOUT = 'https://meet.google.com/xyz-abcd-efg'
TEAMS = 'https://teams.microsoft.com/l/meetup-join/abc'


class Reply(io.BytesIO):
    def __init__(self, data, status=200):
        super().__init__(json.dumps(data).encode() if data is not None else b'')
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(url, code, body=None):
    return urllib.error.HTTPError(url, code, 'error', {}, io.BytesIO(json.dumps(body or {}).encode()))


class FakeServices:
    """Answers like Zoom, Google and Microsoft; records every request."""

    def __init__(self, zoom_user=True, google_expired=False, google_refuses=False):
        self.calls, self.zoom_user, self.google_expired, self.google_refuses = [], zoom_user, google_expired, google_refuses

    def __call__(self, request, timeout=None):
        url, method = request.full_url, request.get_method()
        body = request.data.decode() if request.data else ''
        self.calls.append((method, url, body, dict(request.header_items())))
        host, path = urllib.parse.urlsplit(url).hostname, urllib.parse.urlsplit(url).path
        if host == 'zoom.us' and path == '/oauth/token':
            return Reply({'access_token': 'zoom-token', 'expires_in': 3600})
        if host == 'api.zoom.us':
            if path.startswith('/v2/users/') and path.endswith('/meetings'):
                if not self.zoom_user:
                    raise http_error(url, 404, {'code': 1001, 'message': 'User does not exist'})
                return Reply({'id': 987654, 'join_url': JOIN}, 201)
            if path.startswith('/v2/meetings/'):
                return Reply(None, 204)
        if host == 'oauth2.googleapis.com' and path == '/revoke':
            return Reply(None)
        if host == 'oauth2.googleapis.com' and path == '/token':
            return Reply({'access_token': 'g-access-2' if 'refresh_token' in body else 'g-access',
                          'refresh_token': 'g-refresh', 'expires_in': 3600})
        if host == 'openidconnect.googleapis.com':
            return Reply({'email': 'broker@gmail.test'})
        if host == 'www.googleapis.com':
            if self.google_refuses:
                raise http_error(url, 403, {'error': {'message': 'Calendar usage limits exceeded.'}})
            if method == 'POST':
                return Reply({'id': 'gevent1', 'hangoutLink': HANGOUT})
            return Reply({'id': 'gevent1', 'hangoutLink': HANGOUT} if method == 'PATCH' else None, 200 if method == 'PATCH' else 204)
        if host == 'login.microsoftonline.com':
            return Reply({'access_token': 'm-access', 'refresh_token': 'm-refresh', 'expires_in': 3600})
        if host == 'graph.microsoft.com':
            if path == '/v1.0/me':
                return Reply({'mail': 'broker@outlook.test', 'userPrincipalName': 'broker@outlook.test'})
            if method == 'POST' and path == '/v1.0/me/events':
                return Reply({'id': 'mevent1', 'onlineMeeting': {'joinUrl': TEAMS}}, 201)
            return Reply({'id': 'mevent1', 'onlineMeeting': {'joinUrl': TEAMS}} if method == 'PATCH' else None,
                         200 if method == 'PATCH' else 202)
        raise AssertionError(f'unexpected request {method} {url}')

    def find(self, method, part):
        return [c for c in self.calls if c[0] == method and part in c[1]]


class CallServiceTestBase(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal(companyName='Acme Supplies', sellerName='Ann Owner', sellerEmail='ann@acme.test')
        connect_fathom(self.broker)
        from deals import callservices

        callservices._zoom_token.update(value='', until=0)  # no token kept from another test
        self.fake = FakeServices()
        patcher = mock.patch('deals.callservices.urllib.request.urlopen', self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def book(self, provider, **changes):
        body = {'dealId': self.deal['_id'], 'title': 'Valuation call', 'attendeeName': 'Ann Owner',
                'attendeeEmail': 'ann@acme.test', 'startsAt': START.isoformat(), 'minutes': 45,
                'notes': 'Bring the 2025 P&L.', 'provider': provider, **changes}
        return self.send('post', '/api/meetings/bookings', body)

    def connect(self, provider):
        start = self.client.get(f'/api/connections/{provider}/start')
        self.assertEqual(start.status_code, 200, start.content)
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(start.json()['url']).query)['state'][0]
        return self.client.get(f'/api/connections/{provider}/callback', {'code': 'the-code', 'state': state})


@override_settings(**ZOOM)
class ZoomTest(CallServiceTestBase):
    def test_a_zoom_booking_creates_the_meeting_and_needs_no_link(self):
        response = self.book('zoom')
        self.assertEqual(response.status_code, 201, response.content)
        booking = response.json()['booking']
        self.assertEqual((booking['link'], booking['provider'], booking['providerName']), (JOIN, 'zoom', 'Zoom'))
        token = self.fake.find('POST', 'zoom.us/oauth/token')[0]
        self.assertIn('grant_type=account_credentials', token[1])
        self.assertIn('account_id=acct', token[1])
        self.assertTrue(token[3]['Authorization'].startswith('Basic '))
        created = self.fake.find('POST', '/meetings')[0]
        self.assertIn(f'/v2/users/{self.broker.email}/meetings', created[1])
        sent = json.loads(created[2])
        self.assertEqual((sent['topic'], sent['type'], sent['duration'], sent['start_time']),
                         ('Valuation call', 2, 45, '2027-01-12T15:30:00Z'))
        self.assertEqual(MeetingBooking.objects.get().external_id, '987654')
        invite = EmailMessage.objects.get(kind='meeting_invite')  # Zoom does not invite the seller: DealHack does
        self.assertIn(JOIN, invite.body_html)

    def test_a_broker_without_a_user_in_the_company_zoom_account_is_refused_and_nothing_is_saved(self):
        self.fake.zoom_user = False
        response = self.book('zoom')
        self.assertEqual(response.status_code, 400)
        self.assertIn('Zoom account', response.json()['error'])
        self.assertFalse(MeetingBooking.objects.exists())

    def test_changing_and_cancelling_change_and_delete_the_zoom_meeting(self):
        booking = self.book('zoom').json()['booking']
        later = (START + timedelta(hours=2)).isoformat()
        self.assertEqual(self.send('patch', f"/api/meetings/bookings/{booking['_id']}", {'startsAt': later}).status_code, 200)
        patched = self.fake.find('PATCH', '/v2/meetings/987654')
        self.assertEqual(json.loads(patched[0][2])['start_time'], '2027-01-12T17:30:00Z')
        self.assertEqual(self.send('post', f"/api/meetings/bookings/{booking['_id']}/cancel").status_code, 200)
        self.assertEqual(len(self.fake.find('DELETE', '/v2/meetings/987654')), 1)

    def test_the_call_service_cannot_be_switched_on_an_existing_booking(self):
        booking = self.book('zoom').json()['booking']
        response = self.send('patch', f"/api/meetings/bookings/{booking['_id']}", {'provider': 'link', 'link': HANGOUT})
        self.assertEqual(response.status_code, 400)
        self.assertIn('book again', response.json()['error'])

    def test_the_services_a_broker_can_use(self):
        calls = self.client.get('/api/connections/calls').json()
        self.assertEqual(calls['zoom']['ready'], True)
        self.assertEqual((calls['google']['ready'], calls['google']['available']), (False, False))  # not set up here
        self.assertIn('zoom', calls['choices'])
        self.assertNotIn('link', calls['choices'])  # D83: DealHack makes the meeting; no pasted link
        with override_settings(ZOOM_CLIENT_SECRET=''):
            self.assertNotIn('zoom', self.client.get('/api/connections/calls').json()['choices'])


@override_settings(**ZOOM, **GOOGLE, **MICROSOFT)
class ZoomOnCalendarTest(CallServiceTestBase):
    """D108: with the broker's Google or Outlook calendar connected, a Zoom booking is also an event there; the calendar
    invites the seller, so DealHack sends no email."""

    def test_with_google_connected_the_zoom_meeting_goes_on_google_calendar_and_no_email_is_sent(self):
        self.connect('google')
        response = self.book('zoom')
        self.assertEqual(response.status_code, 201, response.content)
        booking = response.json()['booking']
        self.assertEqual((booking['link'], booking['calendar']), (JOIN, 'google'))
        self.assertEqual(booking['invite'], {'status': 'sent', 'error': '', 'by': 'Google Calendar'})
        event = self.fake.find('POST', 'googleapis.com/calendar/v3/calendars/primary/events')
        self.assertEqual(len(event), 1)
        self.assertIn('sendUpdates=all', event[0][1])
        self.assertNotIn('conferenceData', event[0][1])  # no Meet room: the call is the Zoom meeting
        sent = json.loads(event[0][2])
        self.assertEqual(sent['location'], JOIN)
        self.assertIn(JOIN, sent['description'])
        self.assertEqual(sent['attendees'], [{'email': 'ann@acme.test', 'displayName': 'Ann Owner'}])
        self.assertNotIn('conferenceData', sent)
        self.assertEqual(MeetingBooking.objects.get().calendar_event_id, 'gevent1')
        self.assertFalse(EmailMessage.objects.filter(kind__in=['meeting_invite', 'meeting_copy']).exists())

    def test_with_microsoft_connected_the_zoom_meeting_goes_on_outlook(self):
        self.connect('microsoft')
        booking = self.book('zoom').json()['booking']
        self.assertEqual((booking['calendar'], booking['invite']['by']), ('microsoft', 'Outlook'))
        sent = json.loads(self.fake.find('POST', 'graph.microsoft.com/v1.0/me/events')[0][2])
        self.assertEqual(sent['location'], {'displayName': JOIN})
        self.assertIn(JOIN, sent['body']['content'])
        self.assertNotIn('isOnlineMeeting', sent)  # no Teams room: the call is the Zoom meeting
        self.assertFalse(EmailMessage.objects.filter(kind='meeting_invite').exists())

    def test_without_a_calendar_dealhack_emails_the_invitation_as_before(self):
        booking = self.book('zoom').json()['booking']
        self.assertEqual(booking['calendar'], '')
        self.assertTrue(EmailMessage.objects.filter(kind='meeting_invite').exists())
        self.assertTrue(EmailMessage.objects.filter(kind='meeting_copy').exists())

    def test_a_calendar_that_refuses_leaves_the_booking_and_dealhack_emails_it(self):
        self.connect('google')
        self.fake.google_refuses = True
        response = self.book('zoom')
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()['booking']['calendar'], '')
        self.assertIn('Calendar usage limits exceeded', response.json()['notice'])
        self.assertTrue(EmailMessage.objects.filter(kind='meeting_invite').exists())

    def test_changing_and_cancelling_change_the_calendar_event_too_without_emails(self):
        self.connect('google')
        booking = self.book('zoom').json()['booking']
        later = (START + timedelta(hours=2)).isoformat()
        self.assertEqual(self.send('patch', f"/api/meetings/bookings/{booking['_id']}", {'startsAt': later}).status_code, 200)
        self.assertEqual(len(self.fake.find('PATCH', '/v2/meetings/987654')), 1)
        patched = self.fake.find('PATCH', 'calendars/primary/events/gevent1')
        self.assertEqual(len(patched), 1)
        self.assertIn('sendUpdates=all', patched[0][1])
        self.assertEqual(self.send('post', f"/api/meetings/bookings/{booking['_id']}/cancel").status_code, 200)
        self.assertEqual(len(self.fake.find('DELETE', '/v2/meetings/987654')), 1)
        self.assertEqual(len(self.fake.find('DELETE', 'calendars/primary/events/gevent1')), 1)
        self.assertFalse(EmailMessage.objects.filter(kind__in=['meeting_invite', 'meeting_copy', 'meeting_cancel']).exists())


@override_settings(**GOOGLE)
class GoogleTest(CallServiceTestBase):
    def test_connecting_google_keeps_the_tokens_encrypted_and_never_shows_them(self):
        start = self.client.get('/api/connections/google/start').json()['url']
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(start).query)
        self.assertTrue(start.startswith('https://accounts.google.com/'))
        self.assertIn('https://www.googleapis.com/auth/calendar.events', query['scope'][0])
        self.assertEqual((query['access_type'][0], query['prompt'][0]), ('offline', 'consent'))
        response = self.connect('google')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/settings?connected=google', response['Location'])
        connection = CallConnection.objects.get(user=self.broker, provider='google')
        self.assertEqual(connection.account_email, 'broker@gmail.test')
        self.assertNotIn('g-access', connection.access_token_encrypted)
        self.assertNotIn('g-refresh', connection.refresh_token_encrypted)
        listed = json.dumps(self.client.get('/api/connections/calls').json())
        self.assertIn('broker@gmail.test', listed)
        self.assertNotIn('g-access', listed)
        self.assertNotIn('g-refresh', listed)

    def test_a_forged_or_old_state_connects_nothing(self):
        response = self.client.get('/api/connections/google/callback', {'code': 'x', 'state': 'forged'})
        self.assertEqual(response.status_code, 302)
        self.assertIn('connectError', response['Location'])
        self.assertFalse(CallConnection.objects.exists())

    def test_a_google_meet_booking_makes_the_calendar_event_and_google_invites_the_seller(self):
        self.connect('google')
        response = self.book('google')
        self.assertEqual(response.status_code, 201, response.content)
        booking = response.json()['booking']
        self.assertEqual((booking['link'], booking['provider'], booking['invite']['by']), (HANGOUT, 'google', 'Google Calendar'))
        created = self.fake.find('POST', 'calendar/v3/calendars/primary/events')[0]
        self.assertIn('conferenceDataVersion=1', created[1])
        self.assertIn('sendUpdates=all', created[1])
        self.assertEqual(created[3]['Authorization'], 'Bearer g-access')
        event = json.loads(created[2])
        self.assertEqual(event['attendees'], [{'email': 'ann@acme.test', 'displayName': 'Ann Owner'}])
        self.assertEqual(event['conferenceData']['createRequest']['conferenceSolutionKey'], {'type': 'hangoutsMeet'})
        self.assertFalse(EmailMessage.objects.filter(kind='meeting_invite').exists())  # one invitation, from Google
        self.assertEqual(self.send('post', f"/api/meetings/bookings/{booking['_id']}/cancel").status_code, 200)
        deleted = self.fake.find('DELETE', 'events/gevent1')
        self.assertEqual(len(deleted), 1)
        self.assertIn('sendUpdates=all', deleted[0][1])

    def test_an_expired_access_token_is_refreshed_first(self):
        self.connect('google')
        CallConnection.objects.filter(provider='google').update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self.book('google').status_code, 201)
        self.assertIn('grant_type=refresh_token', self.fake.find('POST', 'oauth2.googleapis.com/token')[-1][2])
        self.assertEqual(self.fake.find('POST', 'calendar/v3')[0][3]['Authorization'], 'Bearer g-access-2')

    def test_google_must_be_connected_and_only_the_brokers_own_connection_counts(self):
        response = self.book('google')
        self.assertEqual(response.status_code, 400)
        self.assertIn('Connect Google', response.json()['error'])
        other = self.make_user('other.broker@example.com', 'Oli Other', self.wc, 'broker')
        CallConnection.objects.create(user=other, provider='google', account_email='x@gmail.test',
                                      access_token_encrypted='x', refresh_token_encrypted='x', expires_at=timezone.now())
        self.assertEqual(self.book('google').status_code, 400)

    def test_disconnecting_removes_the_connection(self):
        self.connect('google')
        self.assertEqual(self.send('delete', '/api/connections/google').status_code, 200)
        self.assertFalse(CallConnection.objects.exists())


@override_settings(**MICROSOFT)
class MicrosoftTest(CallServiceTestBase):
    def test_a_teams_booking_makes_an_online_outlook_meeting_and_cancels_it(self):
        response = self.connect('microsoft')
        self.assertIn('/settings?connected=microsoft', response['Location'])
        self.assertEqual(CallConnection.objects.get(provider='microsoft').account_email, 'broker@outlook.test')
        booking = self.book('microsoft').json()['booking']
        self.assertEqual((booking['link'], booking['providerName']), (TEAMS, 'Microsoft Teams'))
        event = json.loads(self.fake.find('POST', '/v1.0/me/events')[0][2])
        self.assertEqual((event['isOnlineMeeting'], event['onlineMeetingProvider']), (True, 'teamsForBusiness'))
        self.assertEqual(event['attendees'][0]['emailAddress']['address'], 'ann@acme.test')
        self.assertFalse(EmailMessage.objects.filter(kind='meeting_invite').exists())  # Outlook invites the seller
        self.send('post', f"/api/meetings/bookings/{booking['_id']}/cancel")
        self.assertEqual(len(self.fake.find('POST', '/v1.0/me/events/mevent1/cancel')), 1)


@override_settings(ALLOW_PASTED_LINK=True)
class PastedLinkTest(CallServiceTestBase):
    def test_a_pasted_link_still_needs_a_link_fathom_records(self):
        self.assertEqual(self.book('link').status_code, 400)
        self.assertEqual(self.book('link', link=HANGOUT).status_code, 201)
        self.assertEqual(self.book('', link=HANGOUT).status_code, 201)  # older clients send no provider

    def test_a_service_that_is_not_set_up_is_refused(self):
        response = self.book('zoom')
        self.assertEqual(response.status_code, 400)
        self.assertIn('Zoom', response.json()['error'])
