"""Part C3: the launch calendar. APPROVE LISTING CONTENT starts the admin step by itself (5-8): the next free email
blast slot is reserved and the Listing Info for Admin package is emailed; Step 5 can still change the date, channels
and extra dates, and each change sends the package again marked "(Updated)". A taken slot moves to the next free one
(the other period of that day first, then the next business days) instead of being refused (5-11)."""
from datetime import date
from unittest.mock import patch

from django.core import mail
from django.db import connection
from django.test.utils import CaptureQueriesContext

from collateral import listings
from collateral.admin_form import RENEWAL_OPTIONS
from collateral.calendar import LocalCalendar, next_business_day
from collateral.models import Slot
from deals.models import Deal
from operations.models import EmailMessage

from .tests_listings import GOOD, REWORDED, ListingTestBase, next_weekday

ADMIN = 'listings-admin@example.com'


class CalendarBase(ListingTestBase):
    def setUp(self):
        super().setUp()
        self.wc.email_recipients = {'admin': [ADMIN]}
        self.wc.save()

    def admin_emails(self):
        return [m for m in mail.outbox if 'Listing Info for Admin' in m.subject]

    def book(self, day, period):
        """Another deal's reservation."""
        return Slot.objects.create(organization=self.wc, slot_date=day, period=period, status='reserved')

    def approve(self, copy=GOOD):
        self.assertEqual(self.send('patch', f'{self.url}/listings', copy).status_code, 200)
        response = self.send('post', f'{self.url}/listings/approve')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()


class ApprovalSchedulesTest(CalendarBase):
    def test_approving_reserves_the_next_free_slot_and_emails_the_package(self):
        self.approve_cim()
        day, period = LocalCalendar().next_free(self.wc)
        body = self.approve()
        launch = body['deal']['launch']
        self.assertEqual((launch['blastDate'], launch['blastPeriod'], launch['number']), (day.isoformat(), period.upper(), 0))
        self.assertEqual(launch['packages'][0]['trigger'], 'approval')
        [message] = self.admin_emails()
        self.assertEqual(message.to, [ADMIN])
        self.assertTrue(message.attachments[0][0].endswith('.docx'))
        self.assertNotIn('(Updated)', message.subject)
        notice = body['notice']
        self.assertIn('approved', notice)
        self.assertIn(f'{period.upper()} on {day:%a %b %d, %Y}', notice)
        self.assertIn(ADMIN, notice)
        self.assertIn('Step 5', notice)

    def test_a_booked_first_slot_is_skipped(self):
        self.approve_cim()
        day, period = LocalCalendar().next_free(self.wc)
        self.book(day, period)
        launch = self.approve()['deal']['launch']
        self.assertNotEqual((launch['blastDate'], launch['blastPeriod']), (day.isoformat(), period.upper()))
        self.assertTrue(launch['blastDate'])

    def test_changing_the_date_in_step_5_sends_the_package_again_marked_updated(self):
        self.approve_cim()
        self.approve()
        response = self.launch(next_weekday(6), 'PM')
        self.assertEqual(response.status_code, 200, response.content)
        first, second = self.admin_emails()
        self.assertNotIn('(Updated)', first.subject)
        self.assertIn('(Updated)', second.subject)
        self.assertEqual(Slot.objects.exclude(status='released').count(), 1)

    def test_approving_again_keeps_the_reserved_slot_and_resends(self):
        self.approve_cim()
        launch = self.approve()['deal']['launch']
        self.assertEqual(self.send('post', f'{self.url}/listings/reopen').status_code, 200)
        changed = {**GOOD, 'websiteTitle': GOOD['websiteTitle'].replace('Seller Financing', 'Owner Financing')}
        again = self.approve(changed)['deal']['launch']
        self.assertEqual((again['blastDate'], again['blastPeriod']), (launch['blastDate'], launch['blastPeriod']))
        first, second = self.admin_emails()
        self.assertIn('(Updated)', second.subject)
        self.assertEqual(Slot.objects.exclude(status='released').count(), 1)

    def test_a_change_to_the_copy_alone_is_sent_again(self):
        self.approve_cim()
        self.approve()
        self.assertEqual(self.send('post', f'{self.url}/listings/reopen').status_code, 200)
        self.approve({**GOOD, 'marketplace': GOOD['marketplace'] + ' Fulfilment is handled by a trusted partner.'})
        first, second = self.admin_emails()
        self.assertIn('(Updated)', second.subject)
        self.assertIn('trusted partner', second.alternatives[0][0])

    def test_without_an_admin_address_the_slot_is_still_reserved(self):
        self.wc.email_recipients = {}
        self.wc.save()
        self.approve_cim()
        body = self.approve()
        self.assertTrue(body['deal']['launch']['blastDate'])
        self.assertIn('No administrator address', body['notice'])
        self.assertFalse(EmailMessage.objects.filter(kind='admin_listing').exists())

    def test_a_relaunch_reserves_its_own_slot_on_approval(self):
        self.approve_cim()
        first = self.approve()['deal']['launch']
        self.assertEqual(self.send('post', f'{self.url}/relaunch', {'materialChanges': False}).status_code, 200)
        second = self.approve(REWORDED)['deal']['launch']
        self.assertEqual(second['number'], 1)
        self.assertNotEqual((second['blastDate'], second['blastPeriod']), (first['blastDate'], first['blastPeriod']))
        self.assertIn('(Relaunch)', self.admin_emails()[-1].subject)


class TakenSlotTest(CalendarBase):
    def setUp(self):
        super().setUp()
        self.approve_cim()
        self.approve()
        mail.outbox.clear()

    def test_a_taken_slot_moves_to_the_other_period_of_that_day(self):
        day = next_weekday(6)
        self.book(day, 'pm')
        response = self.launch(day, 'PM')
        self.assertEqual(response.status_code, 200, response.content)
        launch = response.json()['deal']['launch']
        self.assertEqual((launch['blastDate'], launch['blastPeriod']), (day.isoformat(), 'AM'))
        notice = response.json()['notice']
        self.assertIn(f'PM email blast on {day:%a %b %d, %Y} was already booked', notice)
        self.assertIn(f'AM on {day:%a %b %d, %Y} was reserved instead', notice)

    def test_a_fully_booked_day_moves_to_the_next_business_day(self):
        day = next_weekday(6)
        self.book(day, 'pm')
        self.book(day, 'am')
        response = self.launch(day, 'PM')
        self.assertEqual(response.status_code, 200, response.content)
        launch = response.json()['deal']['launch']
        self.assertEqual((launch['blastDate'], launch['blastPeriod']), (next_business_day(day).isoformat(), 'PM'))

    def test_an_extra_blast_on_a_taken_slot_moves_too(self):
        main, extra = next_weekday(6), next_weekday(10)
        self.assertEqual(self.launch(main, 'PM').status_code, 200)
        self.book(extra, 'am')
        response = self.send('post', f'{self.url}/launch/blasts', {'blastDate': extra.isoformat(), 'blastPeriod': 'AM'})
        self.assertEqual(response.status_code, 200, response.content)
        blasts = response.json()['deal']['launch']['extraBlasts']
        self.assertEqual([(b['date'], b['period']) for b in blasts], [(extra.isoformat(), 'PM')])
        self.assertIn('reserved instead', response.json()['notice'])

    def test_a_move_from_this_afternoon_never_lands_on_this_morning(self):
        today = date(2031, 1, 8)  # a Wednesday; this afternoon is booked
        self.book(today, 'pm')
        with patch('collateral.calendar.brand_today', return_value=today):
            self.assertEqual(LocalCalendar().suggest(self.wc, today, 'pm'), (date(2031, 1, 9), 'pm'))
            # A later day still offers its other period first.
            self.book(date(2031, 1, 10), 'pm')
            self.assertEqual(LocalCalendar().suggest(self.wc, date(2031, 1, 10), 'pm'), (date(2031, 1, 10), 'am'))


class PackageTruthTest(CalendarBase):
    """The broker is told what actually happened to the admin email, and the administrator's acknowledgement stands
    while the package they received is unchanged."""

    def test_moving_to_the_other_period_of_the_same_day_is_not_sent_again(self):
        self.approve_cim()
        launch = self.approve()['deal']['launch']
        other = 'PM' if launch['blastPeriod'] == 'AM' else 'AM'
        response = self.send('patch', f'{self.url}/launch', {'blastDate': launch['blastDate'], 'blastPeriod': other,
                                                             'channels': launch['channels'], 'renewalInstructions': ''})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['deal']['launch']['blastPeriod'], other)
        self.assertEqual(len(self.admin_emails()), 1)  # the admin email gives the date only, so nothing changed for them
        notice = response.json()['notice']
        self.assertIn('unchanged', notice)
        self.assertIn('not sent again', notice)
        self.assertNotIn('sent to', notice)

    def test_preparing_an_unchanged_package_keeps_the_admin_acknowledgement(self):
        self.approve_cim()
        self.approve()
        self.sign_in('admin@example.com')
        self.assertEqual(self.send('post', f'{self.url}/launch/events', {'kind': 'admin_ack'}).status_code, 200)
        self.sign_in()
        response = self.send('post', f'{self.url}/launch/package')
        self.assertEqual(response.status_code, 200, response.content)
        states = {s['label']: s['state'] for s in response.json()['deal']['launchStates']}
        self.assertEqual(states['Administrative acknowledgement'], 'done')
        self.assertEqual(len(self.admin_emails()), 1)
        self.assertIn('not sent again', response.json()['notice'])


class TierOverrideKeptTest(CalendarBase):
    """An administrator's tier override stands until its inputs (price type, asking price, verified SDE) change: a
    re-approval of edited copy keeps it, and the Diamond renewal choice with it."""
    REASON = 'Owner approved Diamond placement in the engagement letter'

    def setUp(self):
        super().setUp()
        self.approve_cim()
        self.approve()
        evidence = self.upload_statement('broker-agreement.pdf', 'supporting')
        self.sign_in('admin@example.com')
        response = self.send('post', f'{self.url}/launch/tier', {'tierOverride': 'diamond', 'reason': self.REASON,
                                                                 'evidenceFileId': evidence['_id']})
        self.assertEqual(response.status_code, 200, response.content)
        self.sign_in()
        launch = self.client.get(self.url).json()['deal']['launch']
        saved = self.send('patch', f'{self.url}/launch', {'blastDate': launch['blastDate'], 'blastPeriod': launch['blastPeriod'],
                                                          'channels': launch['channels'], 'renewalInstructions': RENEWAL_OPTIONS[1]})
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertEqual(self.send('post', f'{self.url}/listings/reopen').status_code, 200)
        self.edited = {**GOOD, 'marketplace': GOOD['marketplace'] + ' Fulfilment is handled by a trusted partner.'}

    def test_reapproving_keeps_the_override_and_the_renewal_choice(self):
        deal = self.approve(self.edited)['deal']
        self.assertEqual(deal['listings']['tier'], 'diamond')
        self.assertEqual(deal['listings']['tierOverride']['reason'], self.REASON)
        self.assertEqual(deal['launch']['renewalInstructions'], RENEWAL_OPTIONS[1])
        self.assertEqual(deal['validity']['schedule']['state'], 'current')
        self.assertIn(f'Diamond ({RENEWAL_OPTIONS[1]})', self.admin_emails()[-1].alternatives[0][0])

    def test_an_override_made_against_other_inputs_is_not_carried(self):
        Deal.objects.filter(id=self.deal['_id']).update(asking_price=2500000)
        deal = self.approve(self.edited)['deal']
        self.assertIsNone(deal['listings']['tierOverride'])
        self.assertEqual(deal['listings']['tier'], deal['listings']['computedTier'])


class LaunchLockTest(CalendarBase):
    """Approval, Step 5 and relaunch all change a deal's launches and blast slots. Each first locks the deal row, so a
    second request (a double click, a second tab) waits for the first to commit and then reads its result, instead of
    both releasing the same old slot and leaving two main blasts for one launch."""

    def assert_locks_deal_first(self, action):
        with CaptureQueriesContext(connection) as queries:
            action()
        sql = [q['sql'] for q in queries.captured_queries]
        lock = next((i for i, s in enumerate(sql) if 'FOR UPDATE' in s), None)
        self.assertIsNotNone(lock, 'no row is locked')
        self.assertIn('"deals_deal"', sql[lock])
        first = next(i for i, s in enumerate(sql) if '"collateral_launch"' in s or '"collateral_slot"' in s)
        self.assertLess(lock, first)

    def test_every_launch_change_locks_the_deal_first(self):
        deal = lambda: Deal.objects.get(id=self.deal['_id'])  # noqa: E731
        self.approve_cim()
        self.assertEqual(self.send('patch', f'{self.url}/listings', GOOD).status_code, 200)
        self.assert_locks_deal_first(lambda: listings.approve(deal(), self.broker))
        self.assert_locks_deal_first(lambda: listings.save_launch(deal(), {
            'blastDate': next_weekday(6).isoformat(), 'blastPeriod': 'PM', 'channels': ['Website'],
            'renewalInstructions': ''}, self.broker))
        self.assert_locks_deal_first(lambda: listings.add_blast(
            deal(), {'blastDate': next_weekday(10).isoformat(), 'blastPeriod': 'AM'}, self.broker))
        extra = Slot.objects.get(is_extra=True, status='reserved')
        self.assert_locks_deal_first(lambda: listings.remove_blast(deal(), extra.id, self.broker))
        self.assert_locks_deal_first(lambda: listings.prepare_package(deal(), self.broker))
        self.assert_locks_deal_first(lambda: listings.relaunch(deal(), {'materialChanges': False}, self.broker))
