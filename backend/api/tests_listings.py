from datetime import timedelta

from django.core import mail
from django.db import DatabaseError, transaction
from django.test import SimpleTestCase
from django.utils import timezone

from collateral import listing_rules
from collateral.calendar import next_business_day
from collateral.listings import remind_stale
from collateral.models import ListingVersion, Slot
from dealhack.services.quality import bbs_tier_code
from operations.models import EmailMessage

from .tests_cim import CimTestBase

OVERVIEW = {
    'businessModel': 'Direct-to-consumer brand selling premium outdoor gear.',
    'sbaFinancing': '', 'digitalMarketing': 'Organic search and email drive most traffic.',
    'operations': 'Third-party logistics handles fulfilment.', 'growthOpportunities': 'Wholesale and Amazon.',
    'brokerTakeaways': 'Loyal customers and clean books.', 'summary': 'A turnkey brand with room to grow.',
}
GOOD = {
    'marketplace': 'This premium outdoor brand has served loyal customers since 2016.\n\n'
                   'Repeat orders make up a large share of revenue, and the owner works about ten hours a week.',
    'overview': OVERVIEW,
    'websiteTitle': 'Premium Outdoor Gear eCommerce Brand Since 2016 | 22% Repeat Orders | Seller Financing',
    'bbsTitle': 'Premium Outdoor Gear eCom Brand Since 2016 | 22% Repeat Orders',
    'bbsSubtitle': '$98 AOV | Seller Financing',
}

REWORDED = {
    **GOOD,
    'marketplace': 'Built around premium gear for hikers and campers, this online retailer earns steady repeat business.\n\n'
                   'Most sales come back from existing buyers, so a new owner inherits a light weekly workload.',
    'overview': {
        'businessModel': 'An online store for outdoor enthusiasts, shipping its own premium product line.',
        'sbaFinancing': '', 'digitalMarketing': 'Search rankings and a large newsletter list bring in visitors.',
        'operations': 'An outside warehouse partner picks, packs and ships every order.',
        'growthOpportunities': 'Retail partners and marketplaces are untapped.',
        'brokerTakeaways': 'Records are tidy and buyers return often.', 'summary': 'Ready to run, with clear next steps.',
    },
}


def next_weekday(days_ahead=3):
    day = timezone.localdate() + timedelta(days=days_ahead)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


class ListingTestBase(CimTestBase):
    def approve_cim(self):
        self.make_ready()
        self.save_pages()
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 200)

    def approve_listing(self, copy=GOOD):
        self.assertEqual(self.send('patch', f'{self.url}/listings', copy).status_code, 200)
        response = self.send('post', f'{self.url}/listings/approve')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['deal']

    def launch(self, day=None, period='PM'):
        return self.send('patch', f'{self.url}/launch', {'blastDate': (day or next_weekday()).isoformat(),
                                                          'blastPeriod': period, 'channels': ['Website', 'BizBuySell'],
                                                          'renewalInstructions': ''})


class ListingDraftTest(ListingTestBase):
    def test_requires_approved_cim(self):
        self.assertEqual(self.send('patch', f'{self.url}/listings', GOOD).status_code, 409)

    def test_issues_reported_and_block_approval(self):
        self.approve_cim()
        bad = {**GOOD, 'marketplace': 'Acme Supplies sells online.\n- fast shipping\n' + 'x' * 4000,
               'websiteTitle': 'W' * 141, 'overview': {**OVERVIEW, 'summary': ''}}
        response = self.send('patch', f'{self.url}/listings', bad)
        self.assertEqual(response.status_code, 200, response.content)
        issues = ' | '.join(response.json()['issues'])
        for expected in ('4,000', 'paragraphs only', 'not anonymous', 'company name "Acme Supplies"',
                         'exceeds 140', '"Summary" is empty'):
            self.assertIn(expected, issues)
        self.assertEqual(response.json()['deal']['listings']['status'], 'draft')
        refused = self.send('post', f'{self.url}/listings/approve')
        self.assertEqual(refused.status_code, 409)
        self.assertTrue(refused.json()['issues'])

    def test_leaked_domain_and_owner(self):
        self.approve_cim()
        leaky = {**GOOD, 'overview': {**OVERVIEW, 'summary': 'Visit acme.test today.'},
                 'bbsSubtitle': 'Run by Ann Owner'}
        issues = ' | '.join(self.send('patch', f'{self.url}/listings', leaky).json()['issues'])
        self.assertIn('website "acme.test"', issues)
        self.assertIn('owner name "Ann Owner"', issues)

    def test_save_then_approve(self):
        self.approve_cim()
        saved = self.send('patch', f'{self.url}/listings', GOOD).json()
        self.assertEqual(saved['issues'], [])
        self.assertEqual(saved['deal']['listings']['status'], 'ready')
        self.assertEqual(saved['deal']['listings']['bbsTitle'], GOOD['bbsTitle'])
        deal = self.approve_listing()
        listings = deal['listings']
        self.assertEqual(listings['status'], 'approved')
        self.assertEqual(listings['tier'], 'showcase')
        self.assertEqual(deal['stage'], 'admin')
        form = self.client.get(f"{self.url}/files/{listings['formFileId']}")
        self.assertEqual(form.status_code, 200)
        import io

        import docx

        text = '\n'.join(p.text for p in docx.Document(io.BytesIO(b''.join(form.streaming_content))).paragraphs)
        self.assertIn('BBS Listing:', text)
        self.assertIn('This Company is Represented by:', text)
        self.assertIn('Technology, Internet & eCommerce Business Brokers', text)
        version = ListingVersion.objects.get(status='approved')
        version.marketplace = 'tampered'
        with self.assertRaisesMessage(DatabaseError, 'approved versions are locked'), transaction.atomic():
            version.save()
        # Editing after approval starts a new draft version; the approved one stays.
        again = self.send('patch', f'{self.url}/listings', GOOD).json()['deal']['listings']
        self.assertEqual((again['number'], again['status']), (2, 'ready'))


class LaunchTest(ListingTestBase):
    def setUp(self):
        super().setUp()
        self.wc.email_recipients = {'admin': ['listings-admin@example.com']}
        self.wc.save()

    def test_requires_approved_listing(self):
        self.assertEqual(self.launch().status_code, 409)

    def test_reserve_slot_and_email_admin(self):
        self.approve_cim()
        self.approve_listing()
        mail.outbox.clear()
        day = next_weekday()
        response = self.launch(day)
        self.assertEqual(response.status_code, 200, response.content)
        launch = response.json()['deal']['launch']
        self.assertEqual((launch['blastDate'], launch['blastPeriod'], launch['number']), (day.isoformat(), 'PM', 0))
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ['listings-admin@example.com'])
        self.assertIn('broker@example.com', message.cc)
        html = message.alternatives[0][0]
        self.assertIn('Showcase', html)
        self.assertIn(f'{day:%b} {day.day}', html)  # one blast: "Dec 4th", as in the approved emails
        self.assertIn('Website, BBS', html)
        self.assertNotIn('Website, BBS, etc.', html)  # a restricted channel list is exact
        # Saving the same package again does not resend.
        self.assertEqual(self.launch(day).status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(Slot.objects.exclude(status='released').count(), 1)

    def test_bad_dates(self):
        self.approve_cim()
        self.approve_listing()
        saturday = timezone.localdate() + timedelta(days=(5 - timezone.localdate().weekday()) % 7 or 7)
        self.assertEqual(self.launch(saturday).status_code, 400)
        past = timezone.localdate() - timedelta(days=7)
        self.assertEqual(self.launch(past).status_code, 400)

    def test_double_booking_moves_to_the_next_free_slot(self):
        self.approve_cim()
        self.approve_listing()
        day = next_weekday(6)  # clear of the slot approval reserved
        Slot.objects.create(organization=self.wc, slot_date=day, period='pm', status='reserved')
        Slot.objects.create(organization=self.wc, slot_date=day, period='am', status='reserved')
        moved = self.launch(day, 'PM')
        self.assertEqual(moved.status_code, 200, moved.content)
        self.assertIn('already booked', moved.json()['notice'])
        launch = moved.json()['deal']['launch']
        self.assertEqual((launch['blastDate'], launch['blastPeriod']), (next_business_day(day).isoformat(), 'PM'))

    def test_no_admin_address_still_reserves(self):
        self.wc.email_recipients = {}
        self.wc.save()
        self.approve_cim()
        self.approve_listing()
        response = self.launch()
        self.assertEqual(response.status_code, 200)
        self.assertIn('No administrator address', response.json()['notice'])
        self.assertFalse(EmailMessage.objects.filter(kind='admin_listing').exists())


class RelaunchTest(ListingTestBase):
    def test_relaunch_flow(self):
        self.assertEqual(self.send('post', f'{self.url}/relaunch', {'materialChanges': False}).status_code, 409)
        self.approve_cim()
        self.approve_listing()
        self.assertEqual(self.launch().status_code, 200)

        response = self.send('post', f'{self.url}/relaunch', {'materialChanges': False, 'notes': 'Price drop'})
        self.assertEqual(response.status_code, 200, response.content)
        deal = response.json()['deal']
        self.assertEqual(deal['stage'], 'listing')
        self.assertEqual(deal['relaunches'], [{'number': 1, 'materialChanges': False, 'notes': 'Price drop',
                                               'areas': [], 'newAskingPrice': None, 'reopen': [],
                                               'createdAt': deal['relaunches'][0]['createdAt']}])
        # The relaunch needs a freshly approved listing before its launch slot.
        self.assertEqual(self.launch(next_weekday(10)).status_code, 409)
        # The same copy again is refused: a relaunch must be materially re-worded (below 60% similar).
        self.assertEqual(self.send('patch', f'{self.url}/listings', GOOD).status_code, 200)
        same = self.send('post', f'{self.url}/listings/approve')
        self.assertEqual(same.status_code, 409)
        self.assertIn('100% similar', same.json()['error'])
        compare = self.client.get(self.url).json()['deal']['listings']['relaunchCompare']
        self.assertFalse(compare['ok'])
        self.approve_listing(REWORDED)
        self.assertEqual(self.launch(next_weekday(10)).status_code, 200)

    def test_material_changes_need_cim_again(self):
        self.approve_cim()
        self.approve_listing()
        self.launch()
        missing = self.send('post', f'{self.url}/relaunch', {'materialChanges': True})
        self.assertEqual(missing.status_code, 400)
        self.assertIn('at least one area', missing.json()['errors'][0])
        deal = self.send('post', f'{self.url}/relaunch', {'materialChanges': True, 'areas': ['operations']}).json()['deal']
        self.assertEqual(deal['stage'], 'cim')
        self.assertEqual(deal['cim']['status'], 'withdrawn')
        blocked = self.send('patch', f'{self.url}/listings', GOOD)
        self.assertEqual(blocked.status_code, 409)
        self.assertIn('Approve the CIM', blocked.json()['error'])
        self.save_pages()
        # The reopened Seller Interview answers block the CIM until the broker confirms them.
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 409)
        self.assertEqual(self.send('post', f'{self.url}/relaunch/reopen/operations/confirm').status_code, 200)
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 200)
        self.assertEqual(self.send('patch', f'{self.url}/listings', GOOD).status_code, 200)


class ReminderTest(ListingTestBase):
    def test_reminder_once_after_24_hours(self):
        self.approve_cim()
        self.assertEqual(self.send('patch', f'{self.url}/listings', GOOD).status_code, 200)  # content is waiting
        self.assertEqual(remind_stale(), 0)
        later = timezone.now() + timedelta(hours=25)
        self.assertEqual(remind_stale(later), 1)
        self.assertEqual(remind_stale(later), 0)
        self.assertEqual(EmailMessage.objects.filter(kind='listing_reminder').count(), 1)

    def test_no_reminder_when_listing_approved(self):
        self.approve_cim()
        self.approve_listing()
        self.assertEqual(remind_stale(timezone.now() + timedelta(hours=25)), 0)


class RuleUnitTest(SimpleTestCase):
    def test_bbs_follows_website(self):
        self.assertTrue(listing_rules.bbs_follows_website(
            'SBA Pre-Qualified eCommerce Brand | Japanese Knives | 16-Year Brand | 40% Repeat Customers',
            'SBA Pre-Qual eCom Brand | Japanese Knives | 16-Year Brand'))
        self.assertFalse(listing_rules.bbs_follows_website('Premium Sunglasses Brand', 'Dental Marketing Agency for Sale'))

    def test_tier_codes(self):
        self.assertEqual(bbs_tier_code(7_000_001)[0], 'diamond')
        self.assertEqual(bbs_tier_code(7_000_000)[0], 'showcase')
        self.assertEqual(bbs_tier_code(None, 2_000_001, True)[0], 'diamond')
        self.assertEqual(bbs_tier_code(None, 2_000_000, True)[0], 'showcase')
        self.assertEqual(bbs_tier_code()[0], 'needs_confirmation')

    def test_bullets_detected(self):
        self.assertTrue(listing_rules.BULLET_RE.search('Intro\n• point'))
        self.assertTrue(listing_rules.BULLET_RE.search('Intro\n1. point'))
        self.assertFalse(listing_rules.BULLET_RE.search('Revenue grew 20% - a record.'))
