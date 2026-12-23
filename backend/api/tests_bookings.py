"""Meeting reservations on the Meetings page: the broker books a call with a seller (of a deal, or a prospect without
one). Every booking is a Fathom meeting (D71, D76): it needs the broker's Fathom connection and the Zoom, Google Meet or
Teams link the broker pasted (Fathom records only those; it cannot make a call room); the seller and the broker (for the calendar Fathom watches) are emailed an invitation with a calendar file
(.ics); rescheduling sends an update and cancelling a cancellation; Fathom's recording of the call is joined to the
booking. Each broker sees only their own bookings."""
import base64
from datetime import datetime, timedelta, timezone as dt_timezone

from django.test import override_settings

from deals.models import CallRecord, FathomConnection, MeetingBooking
from operations.models import EmailMessage

from .testing import ApiTestBase

START = datetime(2027, 1, 12, 15, 30, tzinfo=dt_timezone.utc)
MEET = 'https://meet.google.com/abc-defg-hij'


def connect_fathom(user):
    return FathomConnection.objects.create(user=user, key_encrypted='x')


def ics_of(message):
    item = next(a for a in message.attachments if a['name'].endswith('.ics'))
    return base64.b64decode(item['content']).decode().replace('\r\n ', '')  # unfolded, as calendar apps read it


@override_settings(ALLOW_PASTED_LINK=True)
class BookingTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal(companyName='Acme Supplies', sellerName='Ann Owner', sellerEmail='ann@acme.test',
                                     website='acme.test')
        connect_fathom(self.broker)

    def book(self, **changes):
        body = {'dealId': self.deal['_id'], 'title': 'Valuation call', 'attendeeName': 'Ann Owner',
                'attendeeEmail': 'ann@acme.test', 'startsAt': START.isoformat(), 'minutes': 45,
                'link': MEET, 'notes': 'Bring the 2025 P&L; we will go through add-backs.',
                'sendInvite': True, **changes}
        return self.send('post', '/api/meetings/bookings', body)

    def test_a_booking_emails_the_seller_a_calendar_invitation(self):
        response = self.book()
        self.assertEqual(response.status_code, 201, response.content)
        booking = response.json()['booking']
        self.assertEqual((booking['deal']['code'], booking['status']), (self.deal['code'], 'scheduled'))
        self.assertTrue(booking['endsAt'].startswith('2027-01-12T16:15'))
        message = EmailMessage.objects.get(kind='meeting_invite')
        self.assertEqual(message.recipients, ['ann@acme.test'])
        self.assertEqual(booking['recording'], 'waiting')
        ics = ics_of(message)
        for line in ('METHOD:REQUEST', 'DTSTART:20270112T153000Z', 'DTEND:20270112T161500Z', 'SEQUENCE:0',
                     'ATTENDEE;CN=Ann Owner;ROLE=REQ-PARTICIPANT;RSVP=TRUE:mailto:ann@acme.test',
                     f'LOCATION:{MEET}', 'SUMMARY:Valuation call'):
            self.assertIn(line, ics)
        self.assertIn('\r\n', base64.b64decode(next(a for a in message.attachments if a['name'].endswith('.ics'))['content']).decode())
        listed = self.client.get('/api/meetings').json()['bookings']
        self.assertEqual([b['title'] for b in listed], ['Valuation call'])

    def test_a_prospect_without_a_deal_can_be_booked(self):
        response = self.book(dealId=None, attendeeName='Pat Prospect', attendeeEmail='pat@prospect.test')
        self.assertEqual(response.status_code, 201, response.content)
        self.assertIsNone(response.json()['booking']['deal'])
        self.assertIn('mailto:pat@prospect.test', ics_of(EmailMessage.objects.get(kind='meeting_invite')))

    def test_rescheduling_sends_an_update_and_cancelling_a_cancellation(self):
        booking = self.book().json()['booking']
        moved = self.send('patch', f"/api/meetings/bookings/{booking['_id']}",
                          {'startsAt': (START + timedelta(days=1)).isoformat(), 'minutes': 30})
        self.assertEqual(moved.status_code, 200, moved.content)
        update = EmailMessage.objects.filter(kind='meeting_invite').order_by('-created_at').first()
        self.assertIn('SEQUENCE:1', ics_of(update))
        self.assertIn('DTSTART:20270113T153000Z', ics_of(update))
        cancelled = self.send('post', f"/api/meetings/bookings/{booking['_id']}/cancel")
        self.assertEqual(cancelled.status_code, 200, cancelled.content)
        notice = EmailMessage.objects.get(kind='meeting_cancel')
        self.assertIn('METHOD:CANCEL', ics_of(notice))
        self.assertIn('STATUS:CANCELLED', ics_of(notice))
        self.assertEqual(self.client.get('/api/meetings').json()['bookings'], [])

    def test_a_booking_without_an_invite_sends_nothing(self):
        self.assertEqual(self.book(sendInvite=False).status_code, 201)
        self.assertFalse(EmailMessage.objects.filter(kind='meeting_invite').exists())

    def test_bad_input_is_refused(self):
        self.assertEqual(self.book(attendeeEmail='not-an-email').status_code, 400)
        self.assertEqual(self.book(minutes=0).status_code, 400)
        self.assertEqual(self.book(title='').status_code, 400)
        self.assertEqual(self.book(startsAt='tomorrow').status_code, 400)
        self.assertFalse(MeetingBooking.objects.exists())

    def test_bookings_are_private_to_their_broker(self):
        booking = self.book().json()['booking']
        self.sign_out()
        self.sign_in('other@example.com')
        self.assertEqual(self.client.get('/api/meetings').json()['bookings'], [])
        self.assertEqual(self.send('patch', f"/api/meetings/bookings/{booking['_id']}", {'minutes': 30}).status_code, 404)
        self.assertEqual(self.send('post', f"/api/meetings/bookings/{booking['_id']}/cancel").status_code, 404)
        self.assertEqual(self.book().status_code, 404)  # another broker's deal

    def test_the_calendar_file_escapes_text_and_folds_long_lines(self):
        from deals.bookings import ics

        booking = MeetingBooking(title='Call; with, Acme\\Co', attendee_name='Ann', attendee_email='ann@acme.test',
                                 starts_at=START, ends_at=START + timedelta(minutes=30), notes='Line one\nLine two ' + 'x' * 200,
                                 uid='abc@dealhack', sequence=0)
        text = ics(booking, organizer=('Bea Broker', 'broker@example.com'))
        self.assertIn('SUMMARY:Call\\; with\\, Acme\\\\Co', text)
        self.assertIn('Line one\\nLine two', text.replace('\r\n ', ''))
        self.assertTrue(all(len(line.encode()) <= 75 for line in text.split('\r\n')))


@override_settings(ALLOW_PASTED_LINK=True)
class FathomBookingTest(ApiTestBase):
    """D71: a booking is made "with Fathom" and Fathom's recording of the call comes back to it."""

    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal(companyName='Acme Supplies', sellerName='Ann Owner', sellerEmail='ann@acme.test',
                                     website='acme.test')
        connect_fathom(self.broker)

    def book(self, **changes):
        body = {'dealId': self.deal['_id'], 'title': 'Valuation call', 'attendeeName': 'Ann Owner',
                'attendeeEmail': 'ann@acme.test', 'startsAt': START.isoformat(), 'minutes': 45, 'link': MEET, **changes}
        return self.send('post', '/api/meetings/bookings', body)

    def recording(self, recording_id=1, start=START, email='ann@acme.test', user=None):
        from deals import fathom

        connection = (user or self.broker).fathom
        meeting = {'recording_id': recording_id, 'title': 'Valuation call', 'recording_start_time': start.isoformat(),
                   'recording_end_time': (start + timedelta(minutes=40)).isoformat(), 'share_url': f'https://fathom.video/share/{recording_id}',
                   'default_summary': {'markdown_formatted': '## Summary\nRevenue grew 20%.'},
                   'calendar_invitees': [{'name': 'Bea', 'email': self.broker.email, 'is_external': False},
                                         {'name': 'Ann', 'email': email, 'is_external': True}]}
        return fathom.ingest(connection, meeting)[0]

    def test_booking_needs_a_connected_fathom_account(self):
        FathomConnection.objects.all().delete()
        response = self.book()
        self.assertEqual(response.status_code, 400)
        self.assertIn('Connect Fathom', response.json()['error'])
        self.assertFalse(MeetingBooking.objects.exists())

    def test_booking_needs_the_call_link_fathom_can_record(self):
        for link in ('', 'https://example.com/room', 'https://meet.google.com.evil.test/x', 'javascript:alert(1)'):
            response = self.book(link=link)
            self.assertEqual(response.status_code, 400, link)
        self.assertIn('Zoom, Google Meet or Teams', response.json()['error'])
        for link in (MEET, 'https://us02web.zoom.us/j/123456789', 'https://teams.microsoft.com/l/meetup-join/abc',
                     'https://teams.live.com/meet/123'):
            self.assertEqual(self.book(link=link).status_code, 201, link)

    def test_the_invitation_carries_the_join_link(self):
        self.book()
        message = EmailMessage.objects.get(kind='meeting_invite')
        self.assertIn(MEET, message.body_html)
        self.assertIn('Join the call', message.body_html)

    def test_the_broker_gets_a_copy_of_the_invitation_for_their_calendar(self):
        self.book()
        copy = EmailMessage.objects.get(kind='meeting_copy')
        self.assertEqual(copy.recipients, [self.broker.email])
        ics = ics_of(copy)
        self.assertIn('METHOD:REQUEST', ics)
        self.assertIn(f'mailto:{self.broker.email}', ics)
        self.assertIn('Fathom', copy.body_text)

    def test_the_broker_can_download_the_calendar_file(self):
        booking = self.book().json()['booking']
        response = self.client.get(f"/api/meetings/bookings/{booking['_id']}/ics")
        self.assertEqual(response.status_code, 200)
        self.assertIn('text/calendar', response['Content-Type'])
        self.assertIn(b'BEGIN:VEVENT', response.content)
        self.sign_out()
        self.sign_in('other@example.com')
        self.assertEqual(self.client.get(f"/api/meetings/bookings/{booking['_id']}/ics").status_code, 404)

    def test_fathoms_recording_is_joined_to_the_booking_and_filed_to_its_deal(self):
        booking = self.book(dealId=None, attendeeEmail='pat@prospect.test', attendeeName='Pat').json()['booking']
        MeetingBooking.objects.filter(id=booking['_id']).update(deal_id=self.deal['_id'])
        record = self.recording(start=START + timedelta(minutes=3), email='pat@prospect.test')
        booked = MeetingBooking.objects.get(id=booking['_id'])
        self.assertEqual(booked.call_id, record.id)
        record.refresh_from_db()
        self.assertEqual(str(record.deal_id), self.deal['_id'])
        listed = self.client.get('/api/meetings').json()
        entry = listed['bookings'][0]
        self.assertEqual(entry['recording'], 'recorded')
        self.assertEqual(entry['call']['shareUrl'], 'https://fathom.video/share/1')
        self.assertIn('Revenue grew', entry['call']['summary'])
        self.assertEqual([m['_id'] for m in listed['meetings'] if m.get('bookingId')], [str(record.id)])

    def test_a_recording_outside_the_window_or_with_other_people_is_not_joined(self):
        booking = self.book().json()['booking']
        self.recording(1, START - timedelta(minutes=45))          # too early
        self.recording(2, START + timedelta(minutes=50))          # after the meeting ended
        self.recording(3, START + timedelta(minutes=5), email='someone@else.test')  # not the seller
        self.assertIsNone(MeetingBooking.objects.get(id=booking['_id']).call_id)

    def test_the_closest_recording_wins_and_a_booking_takes_one(self):
        booking = self.book().json()['booking']
        self.recording(1, START + timedelta(minutes=20))
        first = MeetingBooking.objects.get(id=booking['_id']).call
        self.recording(2, START + timedelta(minutes=2))
        self.assertEqual(MeetingBooking.objects.get(id=booking['_id']).call_id, first.id)  # already joined: kept

    def test_another_brokers_recording_is_never_joined(self):
        booking = self.book().json()['booking']
        other = self.make_user('rec@example.com', 'Rae Other', self.wc, 'broker')
        connect_fathom(other)
        self.recording(5, START, user=other)
        self.assertIsNone(MeetingBooking.objects.get(id=booking['_id']).call_id)

    def test_a_booking_made_after_the_call_was_imported_is_joined_when_saved(self):
        record = self.recording(9, START + timedelta(minutes=1))
        booking = self.book().json()['booking']
        self.assertEqual(MeetingBooking.objects.get(id=booking['_id']).call_id, record.id)

    def test_a_meeting_long_past_with_no_recording_is_marked_not_recorded(self):
        booking = self.book(startsAt=(datetime.now(dt_timezone.utc) - timedelta(hours=5)).isoformat()).json()['booking']
        self.assertEqual(booking['recording'], 'missed')
        soon = self.book(startsAt=(datetime.now(dt_timezone.utc) - timedelta(minutes=50)).isoformat()).json()['booking']
        self.assertEqual(soon['recording'], 'waiting')


@override_settings(ALLOW_PASTED_LINK=True)
class InviteDeliveryTest(ApiTestBase):
    """The meeting window shows whether the invitation really went out, and a failed one can be sent again."""

    def setUp(self):
        super().setUp()
        self.sign_in()
        connect_fathom(self.broker)
        self.booking = self.send('post', '/api/meetings/bookings', {
            'title': 'Valuation call', 'attendeeEmail': 'pat@prospect.test', 'startsAt': START.isoformat(), 'minutes': 30,
            'link': MEET}).json()['booking']

    def listed(self):
        return self.client.get('/api/meetings').json()['bookings'][0]

    def test_a_delivered_invitation_says_so(self):
        self.assertEqual(self.listed()['invite']['status'], 'accepted')

    def test_a_refused_invitation_shows_the_reason_in_plain_words(self):
        EmailMessage.objects.filter(kind='meeting_invite').update(
            status='failed', error='ResendError: Resend HTTP 403 validation_error: You can only send testing emails to your own email address')
        invite = self.listed()['invite']
        self.assertEqual(invite['status'], 'failed')
        self.assertIn('verify the sending domain', invite['error'])
        self.assertNotIn('ResendError', invite['error'])

    def test_a_failed_invitation_can_be_sent_again(self):
        EmailMessage.objects.filter(kind__in=['meeting_invite', 'meeting_copy']).update(status='failed', error='ResendError: x')
        response = self.send('post', f"/api/meetings/bookings/{self.booking['_id']}/resend")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['booking']['invite']['status'], 'accepted')
        self.assertEqual(EmailMessage.objects.filter(kind='meeting_invite').count(), 2)
        self.assertEqual(EmailMessage.objects.filter(kind='meeting_copy').count(), 2)

    def test_nothing_to_send_again_when_it_went_out(self):
        self.assertEqual(self.send('post', f"/api/meetings/bookings/{self.booking['_id']}/resend").status_code, 409)

    def test_another_broker_cannot_resend(self):
        self.sign_out()
        self.sign_in('other@example.com')
        self.assertEqual(self.send('post', f"/api/meetings/bookings/{self.booking['_id']}/resend").status_code, 404)


ZOOM = 'https://us05web.zoom.us/j/81234567890?pwd=AbC123'


@override_settings(ALLOW_PASTED_LINK=True)
class BookedCallWithoutTheSellerTest(ApiTestBase):
    """D95: Fathom lists the guests of the calendar event it recorded from. When that event came from a calendar file
    (guests dropped) only the broker is listed, so a booked call is joined to its booking by the meeting link it was
    held on, and a recorded prospect booking becomes a deal folder when automatic folders are on."""

    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal(companyName='Acme Supplies', sellerName='Ann Owner', sellerEmail='ann@acme.test',
                                     website='acme.test')
        self.connection = connect_fathom(self.broker)

    def book(self, **changes):
        body = {'dealId': None, 'title': 'Oats Overnight First Call', 'attendeeName': 'Qween',
                'attendeeEmail': 'qween@gmail.com', 'startsAt': START.isoformat(), 'minutes': 15, 'link': ZOOM, **changes}
        response = self.send('post', '/api/meetings/bookings', body)
        self.assertEqual(response.status_code, 201, response.content)
        return MeetingBooking.objects.get(id=response.json()['booking']['_id'])

    def ingest(self, recording_id=7, start=START + timedelta(minutes=7), url='https://us05web.zoom.us/j/81234567890',
               invitees=None):
        from deals import fathom

        meeting = {'recording_id': recording_id, 'title': 'Oats Overnight test2', 'recording_start_time': start.isoformat(),
                   'recording_end_time': (start + timedelta(minutes=4)).isoformat(), 'meeting_url': url,
                   'share_url': f'https://fathom.video/share/{recording_id}',
                   'default_summary': {'markdown_formatted': '## Topics\n### Business Overview\n- They make overnight oats.\n## Next Steps\n- Send the questionnaire.'},
                   'calendar_invitees': invitees if invitees is not None else
                   [{'name': 'Bea', 'email': self.broker.email, 'is_external': False}]}
        return fathom.ingest(self.connection, meeting)[0]

    def test_a_booked_call_is_joined_by_its_meeting_link_when_fathom_lists_only_the_broker(self):
        booking = self.book(dealId=self.deal['_id'], attendeeEmail='ann@acme.test')
        record = self.ingest()
        self.assertIsNotNone(record)
        booking.refresh_from_db()
        self.assertEqual(booking.call_id, record.id)
        self.assertEqual(str(record.deal_id), self.deal['_id'])

    def test_the_same_link_at_another_time_is_not_joined(self):
        booking = self.book()
        self.assertIsNone(self.ingest(start=START + timedelta(days=1)))  # a personal room reused the next day
        booking.refresh_from_db()
        self.assertIsNone(booking.call_id)

    def test_another_meeting_link_is_not_joined(self):
        booking = self.book()
        self.assertIsNone(self.ingest(url='https://us05web.zoom.us/j/99999999999'))
        booking.refresh_from_db()
        self.assertIsNone(booking.call_id)

    def test_a_recorded_prospect_booking_becomes_a_deal_folder_when_automatic_folders_are_on(self):
        from deals.models import Deal, StoredFile

        self.connection.auto_create = True
        self.connection.save()
        booking = self.book()
        record = self.ingest()
        booking.refresh_from_db()
        record.refresh_from_db()
        deal = Deal.objects.get(owner_email='qween@gmail.com')
        self.assertEqual((deal.company_name, deal.owner_name, deal.broker_id), ('Oats Overnight', 'Qween', self.broker.id))
        self.assertEqual((booking.deal_id, booking.call_id, record.deal_id), (deal.id, record.id, deal.id))
        self.assertTrue(StoredFile.objects.filter(deal=deal, category='first_call', source_platform='fathom').exists())
        self.assertIn('overnight oats', deal.description)
        self.assertNotIn('questionnaire', deal.description)  # the call's next steps are not the business (D98)

    def test_a_recorded_prospect_booking_waits_on_meetings_when_automatic_folders_are_off(self):
        from deals.models import Deal

        before = Deal.objects.count()
        booking = self.book()
        record = self.ingest()
        booking.refresh_from_db()
        self.assertEqual((booking.call_id, booking.deal_id, record.deal_id), (record.id, None, None))
        self.assertEqual(Deal.objects.count(), before)

    def test_a_prospect_booking_with_a_seller_already_on_a_deal_is_filed_to_that_deal(self):
        from deals.models import Deal

        self.connection.auto_create = True
        self.connection.save()
        before = Deal.objects.count()
        booking = self.book(attendeeEmail='ann@acme.test', attendeeName='Ann Owner')
        record = self.ingest()
        booking.refresh_from_db()
        self.assertEqual(Deal.objects.count(), before)
        self.assertEqual((str(record.deal_id), str(booking.deal_id)), (self.deal['_id'], self.deal['_id']))

    def test_a_call_with_no_outside_guest_is_listed_as_skipped_once(self):
        self.assertIsNone(self.ingest())
        self.assertIsNone(self.ingest())  # read again by "Import past calls"
        skipped = self.client.get('/api/meetings').json()['skippedCalls']
        self.assertEqual([s['title'] for s in skipped], ['Oats Overnight test2'])
        self.assertTrue(skipped[0]['startedAt'].startswith('2027-01-12T15:37'))
        self.assertFalse(CallRecord.objects.exists())

    def test_the_folder_name_leaves_out_call_words(self):
        from deals.fathom import company_from_title

        for title, company in (('Oats Overnight First Call', 'Oats Overnight'), ('Oats Overnight First Call1', 'Oats Overnight'),
                               ('Intro call - Acme Supplies', 'Acme Supplies'), ('Oats Overnight test2', 'Oats Overnight test2'),
                               ('Acme: discovery meeting', 'Acme'), ('Call with Pat Lee', 'Pat Lee')):
            self.assertEqual(company_from_title(title), company, title)

    def test_the_meeting_key_names_the_meeting_whatever_the_link_carries(self):
        from deals.bookings import meeting_key

        same = [('https://us05web.zoom.us/j/81234567890?pwd=AbC', 'https://zoom.us/j/81234567890'),
                ('https://meet.google.com/abc-defg-hij?authuser=0', 'https://meet.google.com/ABC-DEFG-HIJ'),
                ('https://teams.microsoft.com/l/meetup-join/19%3ameeting_x%40thread.v2/0?context=1',
                 'https://teams.microsoft.com/l/meetup-join/19:meeting_x@thread.v2/0')]
        for a, b in same:
            self.assertTrue(meeting_key(a) and meeting_key(a) == meeting_key(b), a)
        self.assertNotEqual(meeting_key('https://zoom.us/j/81234567890'), meeting_key('https://zoom.us/j/81234567891'))
        for nothing in ('', None, 'https://fathom.video/calls/945643222', 'https://zoom.us/', 'https://meet.google.com/new',
                        'https://zoom.us.evil.test/j/81234567890', 'not a link'):
            self.assertEqual(meeting_key(nothing), '', nothing)
