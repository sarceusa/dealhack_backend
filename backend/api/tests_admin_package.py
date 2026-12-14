"""Part C1: the admin package as the brand's approved Listing Info emails have it (Step 5) and the 24-hour listing
reminder's recipients (4-13)."""
import io
import json
from datetime import timedelta
from unittest import mock

import docx
from django.core import mail
from django.test import SimpleTestCase
from django.utils import timezone

from accounts.models import Organization
from collateral.admin_form import _ordinal
from collateral.listings import remind_stale
from deals.models import Deal
from operations.email import friendly_error
from operations.models import ChangeProposal, EmailMessage

from .tests_listings import GOOD, OVERVIEW, ListingTestBase, next_weekday

ADMIN, OWNER = 'listings-admin@example.com', 'owner@example.com'
DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'


def short(day):
    return f'{day:%b} {_ordinal(day.day)}'


class AdminPackageBase(ListingTestBase):
    def setUp(self):
        super().setUp()
        self.wc.email_recipients = {'admin': [ADMIN], 'owner': [OWNER]}
        self.wc.save()

    def ready(self):
        self.approve_cim()
        self.approve_listing()
        mail.outbox.clear()

    def payload(self):
        return self.client.get(self.url).json()['deal']

    def form_lines(self):
        """The Listing Info for Admin form's paragraphs, as text."""
        file_id = self.payload()['listings']['formFileId']
        response = self.client.get(f'{self.url}/files/{file_id}')
        return [p.text for p in docx.Document(io.BytesIO(b''.join(response.streaming_content))).paragraphs]

    def admin_emails(self):
        return [m for m in mail.outbox if 'Listing Info for Admin' in m.subject]


class AdminEmailTest(AdminPackageBase):
    def test_goes_to_the_admins_and_the_owner_with_the_broker_in_copy(self):
        self.ready()
        self.assertEqual(self.launch().status_code, 200)
        [message] = self.admin_emails()
        self.assertEqual(message.to, [ADMIN, OWNER])
        self.assertEqual(message.cc, ['broker@example.com'])

    def test_the_owner_alone_still_gets_the_package(self):
        self.wc.email_recipients = {'owner': [OWNER]}
        self.wc.save()
        self.ready()
        response = self.launch()
        self.assertEqual(response.status_code, 200)
        self.assertEqual([m.to for m in self.admin_emails()], [[OWNER]])
        self.assertIn(OWNER, response.json()['notice'])

    def test_carries_the_copy_the_links_and_the_form(self):
        self.ready()
        self.launch()
        [message] = self.admin_emails()
        html = message.alternatives[0][0]
        self.assertIn('This premium outdoor brand has served loyal customers since 2016.', html)
        self.assertIn('Marketplace Content', html)
        self.assertIn('Company Overview', html)
        self.assertIn(OVERVIEW['operations'], html)
        for step in (2, 3, 5):
            self.assertIn(f"http://front.test/deals/{self.deal['_id']}?step={step}", html)
        [attachment] = message.attachments
        name, content, mime = attachment[0], attachment[1], attachment[2]
        self.assertTrue(name.endswith('_Listing_Info_for_Admin_launch0.docx'), name)
        self.assertEqual(mime, DOCX)
        text = '\n'.join(p.text for p in docx.Document(io.BytesIO(content)).paragraphs)
        self.assertIn('BBS Listing:', text)
        self.assertNotIn('attached to the deal record', html)

    def test_one_blast_date_is_written_like_the_approved_emails(self):
        self.ready()
        day = next_weekday()
        self.launch(day, 'PM')
        self.assertIn(f'Email Blast:\t{short(day)}', self.form_lines())
        html = self.admin_emails()[0].alternatives[0][0]
        self.assertIn(short(day), html)
        self.assertNotIn('PM - ', html)

    def test_extra_blast_dates_reach_the_form_and_go_out_again(self):
        self.ready()
        day, extra = next_weekday(), next_weekday(10)
        self.launch(day, 'PM')
        added = self.send('post', f'{self.url}/launch/blasts', {'blastDate': extra.isoformat(), 'blastPeriod': 'AM'})
        self.assertEqual(added.status_code, 200, added.content)
        both = f'PM - {short(day)} | AM - {short(extra)}'
        self.assertIn(f'Email Blast:\t{both}', self.form_lines())
        # Approval already sent the package (cleared in ready()), so both of these are updates.
        first, second = self.admin_emails()
        self.assertIn('(Updated)', first.subject)
        self.assertIn('(Updated)', second.subject)
        self.assertNotIn(both, first.alternatives[0][0])
        self.assertIn(both, second.alternatives[0][0])
        slot_id = self.payload()['launch']['extraBlasts'][0]['_id']
        self.assertEqual(self.send('delete', f'{self.url}/launch/blasts/{slot_id}').status_code, 200)
        self.assertIn(f'Email Blast:\t{short(day)}', self.form_lines())
        self.assertEqual(len(self.admin_emails()), 3)

    def test_an_open_price_is_printed_after_the_blast_line(self):
        Deal.objects.filter(id=self.deal['_id']).update(price_type='open')
        self.ready()
        lines = self.form_lines()
        labels = [line.split('\t')[0] for line in lines]
        self.assertIn('Asking Price:\tOpen', lines)
        self.assertEqual(labels.index('Asking Price:'), labels.index('Email Blast:') + 1)

    def test_a_priced_deal_has_no_asking_price_line(self):
        self.ready()
        self.assertFalse([line for line in self.form_lines() if line.startswith('Asking Price')])

    def test_the_brand_line_can_be_set(self):
        self.wc.listing_rules = {**(self.wc.listing_rules or {}), 'representation_brand': 'WebsiteClosers.com'}
        self.wc.save()
        self.ready()
        self.assertIn('WebsiteClosers.com', self.form_lines())


class ChannelTest(AdminPackageBase):
    def launch_with(self, channels=None):
        body = {'blastDate': next_weekday().isoformat(), 'blastPeriod': 'PM', 'renewalInstructions': ''}
        if channels is not None:
            body['channels'] = channels
        return self.send('patch', f'{self.url}/launch', body)

    def test_the_default_is_the_brand_setting_without_the_email_blast(self):
        self.ready()
        self.assertEqual(self.payload()['launchDefaults']['channels'], ['Website', 'Facebook', 'Instagram', 'BizBuySell'])
        self.wc.listing_rules = {**(self.wc.listing_rules or {}), 'channels': ['Website', 'BizBuySell']}
        self.wc.save()
        self.assertEqual(self.payload()['launchDefaults']['channels'], ['Website', 'BizBuySell'])
        self.assertEqual(self.launch_with().status_code, 200)
        self.assertEqual(self.payload()['launch']['channels'], ['Website', 'BizBuySell'])

    def test_etc_only_when_every_standard_channel_is_approved(self):
        self.ready()
        self.launch_with(['Website', 'Facebook', 'Instagram', 'BizBuySell'])
        self.assertIn('Approved:\tWebsite, Facebook, Instagram, BBS, etc.', self.form_lines())
        self.launch_with(['Website', 'BizBuySell'])
        self.assertIn('Approved:\tWebsite, BBS', self.form_lines())


class TierRefreshTest(AdminPackageBase):
    def test_a_price_change_makes_the_schedule_stale_until_saved_again(self):
        self.ready()
        day = next_weekday()
        self.launch(day)
        self.assertEqual(self.payload()['validity']['schedule']['state'], 'current')
        Deal.objects.filter(id=self.deal['_id']).update(asking_price=8_000_000)
        schedule = self.payload()['validity']['schedule']
        self.assertEqual(schedule['state'], 'stale')
        self.assertIn('Diamond', schedule['reason'])
        self.assertEqual(self.launch(day).status_code, 200)
        deal = self.payload()
        self.assertEqual(deal['validity']['schedule']['state'], 'current')
        self.assertEqual(deal['listings']['tier'], 'diamond')
        self.assertTrue(any(line.startswith('BBS Listing:\tDiamond') for line in self.form_lines()))


class FailedEmailTest(AdminPackageBase):
    def test_a_failed_admin_email_says_so_in_plain_words(self):
        self.ready()
        with mock.patch('operations.email.EmailMultiAlternatives.send',
                        side_effect=ConnectionRefusedError(10061, 'No connection could be made')):
            self.launch()
        deal = self.payload()
        row = next(r for r in deal['launchStates'] if r['label'] == 'Provider acceptance')
        self.assertEqual(row['state'], 'failed')
        self.assertIn('The email server refused the connection', row['detail'])
        self.assertNotIn('ConnectionRefusedError', json.dumps(deal))
        failed = EmailMessage.objects.filter(kind='admin_listing').order_by('-created_at').first()  # after approval's
        self.assertIn('ConnectionRefusedError', failed.error)

    def test_an_accepted_admin_email_shows_when(self):
        self.ready()
        self.launch()
        row = next(r for r in self.payload()['launchStates'] if r['label'] == 'Provider acceptance')
        self.assertEqual(row['state'], 'done')


class FriendlyErrorTest(SimpleTestCase):
    def test_provider_errors_in_plain_words(self):
        cases = {
            'ConnectionRefusedError: [WinError 10061] No connection': 'The email server refused the connection',
            'OSError: connection refused': 'The email server refused the connection',
            'SMTPAuthenticationError: (535, b"bad credentials")': 'The email server rejected the login',
            "SMTPRecipientsRefused: {'x@y.test': (550, b'no such user')}": 'The email server refused the recipient address',
            'SMTPSenderRefused: (553, b"sender")': 'The email server refused the sender address',
            'TimeoutError: timed out': 'The email server did not answer in time',
            'gaierror: [Errno 11001] getaddrinfo failed': 'The email server could not be found',
            'ValueError: something odd': 'The email provider reported an error',
        }
        for raw, expected in cases.items():
            self.assertTrue(friendly_error(raw).startswith(expected), (raw, friendly_error(raw)))
        self.assertEqual(friendly_error(''), '')
        self.assertEqual(friendly_error(None), '')


class ReminderRecipientsTest(AdminPackageBase):
    def test_waits_for_a_draft_then_reminds_the_broker_owner_and_admins(self):
        self.approve_cim()
        later = timezone.now() + timedelta(hours=25)
        self.assertEqual(remind_stale(later), 0)
        self.assertEqual(self.send('patch', f'{self.url}/listings', GOOD).status_code, 200)
        self.assertEqual(remind_stale(later), 1)
        reminder = EmailMessage.objects.get(kind='listing_reminder')
        self.assertEqual(reminder.recipients, ['broker@example.com', ADMIN, OWNER])


class BrandConsoleTest(AdminPackageBase):
    SHEET = '1Z_jNzLAkf_d932O7Ytestsheetid0123456789abcd'

    def test_a_pasted_sheet_link_keeps_only_the_sheet_id(self):
        self.sign_in('admin@example.com')
        link = f'https://docs.google.com/spreadsheets/d/{self.SHEET}/edit?gid=0#gid=0'
        response = self.send('patch', f'/api/admin/brands/{self.wc.id}', {'calendarSheetId': link, 'calendarTab': 'Email blasts'})
        self.assertEqual(response.status_code, 200, response.content)
        org = Organization.objects.get(id=self.wc.id)
        self.assertEqual((org.calendar_sheet_id, org.calendar_tab), (self.SHEET, 'Email blasts'))

    def test_a_link_or_long_text_in_the_calendar_fields_is_a_plain_message(self):
        self.sign_in('admin@example.com')
        link = f'https://docs.google.com/spreadsheets/d/{self.SHEET}/edit?gid=0#gid=0'
        for body in ({'calendarTab': link}, {'calendarTab': 'x' * 101}, {'calendarSheetId': 'https://example.com/not-a-sheet'},
                     {'calendarSheetId': 'y' * 201}):
            response = self.send('patch', f'/api/admin/brands/{self.wc.id}', body)
            self.assertEqual(response.status_code, 400, body)
            self.assertIn('Calendar', response.json()['error'])
        org = Organization.objects.get(id=self.wc.id)
        self.assertIsNone(org.calendar_tab)

    def test_owner_emails_apply_and_the_brand_line_waits_for_the_owner(self):
        self.sign_in('admin@example.com')
        response = self.send('patch', f'/api/admin/brands/{self.wc.id}',
                             {'ownerEmails': 'jason@brand.example', 'representationBrand': 'WebsiteClosers.com'})
        self.assertEqual(response.status_code, 200, response.content)
        org = Organization.objects.get(id=self.wc.id)
        self.assertEqual(org.email_recipients['owner'], ['jason@brand.example'])
        self.assertNotIn('representation_brand', org.listing_rules or {})
        proposal = ChangeProposal.objects.get(organization=org, status='proposed')
        self.assertEqual(proposal.payload['brandChanges']['representationBrand'], 'WebsiteClosers.com')
        brand = next(b for b in self.client.get('/api/admin/brands').json()['brands'] if b['_id'] == str(org.id))
        self.assertEqual((brand['ownerEmails'], brand['representationBrand']), (['jason@brand.example'], ''))

    def test_unchanged_brand_rules_do_not_ask_the_owner(self):
        """The settings form sends every field on autosave: only rules that actually change wait for the owner."""
        self.sign_in('admin@example.com')
        brand = next(b for b in self.client.get('/api/admin/brands').json()['brands'] if b['_id'] == str(self.wc.id))
        response = self.send('patch', f'/api/admin/brands/{self.wc.id}', {
            'ownerEmails': 'jason@brand.example', 'domain': brand['domain'], 'opener': brand['opener'],
            'channels': brand['channels'], 'representationBrand': brand['representationBrand']})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(ChangeProposal.objects.filter(organization=self.wc, status='proposed').exists())
        self.assertNotIn('wait for the owner', response.json()['notice'])
