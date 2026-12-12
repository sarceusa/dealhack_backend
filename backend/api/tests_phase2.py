"""Prototype G1.6.2, phase 2: seller finish flow and invite states, relaunch plan, relaunch listing checks,
admin package, launch events and the email-blast calendar. Runs against PostgreSQL like every other test."""
from unittest import mock

from django.core import mail
from django.test import Client

from collateral import listing_rules
from collateral.models import Slot
from collateral.relaunch import plan
from deals.models import Deal

from .tests_listings import GOOD, REWORDED, ListingTestBase, next_weekday
from .testing import ApiTestBase

THANK_YOU = ('Thank you. Your completed Seller Interview has been submitted to your broker for further processing. '
             'No additional action is required at this time.')


class SellerFinishTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"
        self.seller = Client(enforce_csrf_checks=True)

    def invite_state(self):
        return self.client.get(self.url).json()['deal']['interview']['invite']['state']

    def seller_send(self, method, path, data=None):
        csrf = self.seller.cookies['csrftoken'].value
        return getattr(self.seller, method)(path, data or {}, content_type='application/json', HTTP_X_CSRFTOKEN=csrf)

    def test_invite_states_and_finish(self):
        self.assertEqual(self.invite_state(), 'draft')
        self.assertEqual(self.send('post', f'{self.url}/interview/approve').status_code, 200)
        token = self.send('post', f'{self.url}/interview/invite').json()['sellerUrl'].rsplit('/', 1)[-1]
        self.assertEqual(self.invite_state(), 'accepted')  # the test mail backend accepts at once

        questions = self.seller.get(f'/api/seller/{token}').json()['interview']['questions']
        self.assertEqual(self.invite_state(), 'opened')

        # Not applicable without a reason is saved (autosave) but still outstanding.
        answers = [{'id': q['id'], 'answer': 'Seller answer', 'confirmed': True, 'notApplicable': False} for q in questions]
        answers[0] = {'id': questions[0]['id'], 'answer': '', 'confirmed': False, 'notApplicable': True, 'naReason': ''}
        self.assertEqual(self.seller_send('patch', f'/api/seller/{token}/answers', {'answers': answers}).status_code, 200)
        self.assertEqual(self.invite_state(), 'in_progress')
        early = self.seller_send('post', f'/api/seller/{token}/submit')
        self.assertEqual(early.status_code, 409)
        outstanding = early.json()['outstanding']
        self.assertEqual([(o['id'], o['number'], o['reason']) for o in outstanding],
                         [(questions[0]['id'], 1, 'Not applicable needs a reason')])

        answers[0]['naReason'] = 'We have no staff'
        self.assertEqual(self.seller_send('patch', f'/api/seller/{token}/answers', {'answers': answers}).status_code, 200)
        done = self.seller_send('post', f'/api/seller/{token}/submit')
        self.assertEqual(done.status_code, 200, done.content)
        self.assertEqual(done.json()['message'], THANK_YOU)
        self.assertEqual(done.json()['interview']['questions'][0]['naReason'], 'We have no staff')
        self.assertEqual(self.invite_state(), 'submitted')

    def test_changed_seller_email_requires_resend(self):
        self.send('post', f'{self.url}/interview/approve')
        self.send('post', f'{self.url}/interview/invite')
        Deal.objects.filter(id=self.deal['_id']).update(owner_email='new-owner@acme.test')
        deal = self.client.get(self.url).json()['deal']
        self.assertEqual(deal['interview']['invite']['state'], 'resend_required')
        self.assertEqual(deal['validity']['invite']['state'], 'stale')
        self.send('post', f'{self.url}/interview/invite')
        self.assertEqual(self.invite_state(), 'accepted')


class RelaunchPlanRulesTest(ApiTestBase):
    def errors(self, **data):
        return plan(data)['errors']

    def test_validation(self):
        self.assertIn('at least one area', self.errors(materialChanges=True)[0])
        self.assertIn('marked as having no material changes', self.errors(areas=['operations'])[0])
        self.assertEqual(self.errors(materialChanges=True, areas=['price']), ['Enter the new asking price'])
        self.assertIn('greater than zero', self.errors(materialChanges=True, areas=['price'], newAskingPrice='-5')[0])
        self.assertIn('tick "Asking price"', self.errors(materialChanges=True, areas=['operations'], newAskingPrice='100')[0])
        self.assertIn('Unknown change area', self.errors(materialChanges=True, areas=['weather'])[0])

    def test_effects(self):
        price = plan({'materialChanges': True, 'areas': ['price'], 'newAskingPrice': '$1,250,000'})
        self.assertTrue(price['ok'])
        self.assertFalse(price['effects']['revokeCim'])
        self.assertEqual(price['effects']['nextStep'], 4)
        self.assertEqual(str(price['price']), '1250000.00')
        both = plan({'materialChanges': True, 'areas': ['financials', 'ownership']})['effects']
        self.assertTrue(both['revokeCim'] and both['financialReReview'])
        self.assertEqual([r['area'] for r in both['reopen']], ['ownership'])


class RelaunchFlowTest(ListingTestBase):
    def launched(self):
        self.approve_cim()
        self.approve_listing()
        self.assertEqual(self.launch().status_code, 200)

    def relaunch(self, **data):
        return self.send('post', f'{self.url}/relaunch', {'materialChanges': True, **data})

    def test_invalid_relaunch_creates_nothing(self):
        self.launched()
        response = self.relaunch(areas=['price'])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['errors'], ['Enter the new asking price'])
        self.assertEqual(Deal.objects.get(id=self.deal['_id']).launches.count(), 1)

    def test_price_only_keeps_cim(self):
        self.launched()
        response = self.relaunch(areas=['price'], newAskingPrice='1,250,000')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['nextStep'], 4)
        deal = response.json()['deal']
        self.assertEqual(deal['askingPrice'], 1250000.0)
        self.assertEqual(deal['cim']['status'], 'approved')
        self.assertEqual(deal['validity']['cim']['state'], 'current')
        self.assertEqual(deal['validity']['listing']['state'], 'pending')
        self.assertEqual(deal['relaunches'][0]['areas'], ['price'])
        self.approve_listing(REWORDED)

    def test_financial_relaunch_needs_review_again(self):
        self.launched()
        deal = self.relaunch(areas=['financials']).json()['deal']
        self.assertEqual(deal['cim']['status'], 'withdrawn')
        self.assertEqual(deal['validity']['finReview']['state'], 'stale')
        self.assertFalse(self.client.get(f'{self.url}/readiness').json()['canStartCim'])
        self.assertEqual(self.send('post', f'{self.url}/financials/approve', {'acknowledgeNewer': True}).status_code, 200)
        self.save_pages()
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 200)
        self.approve_listing(REWORDED)


class ListingFigureWarningTest(ListingTestBase):
    def test_unsupported_figure_warns_but_approves(self):
        self.approve_cim()
        copy = {**GOOD, 'marketplace': GOOD['marketplace'] + ' Revenue reached $9.9M last year.'}
        self.assertEqual(self.send('patch', f'{self.url}/listings', copy).status_code, 200)
        listings = self.client.get(self.url).json()['deal']['listings']
        self.assertEqual(listings['issues'], [])
        self.assertTrue(any('$9.9M' in w for w in listings['warnings']))
        self.assertEqual(self.send('post', f'{self.url}/listings/approve').status_code, 200)

    def test_similarity_and_tokens(self):
        self.assertEqual(listing_rules.similarity('one two three four', 'one two three four'), 1.0)
        self.assertLess(listing_rules.similarity(GOOD['marketplace'], REWORDED['marketplace']), 0.6)
        self.assertEqual(listing_rules.figure_tokens('SDE $714,000 on $3.7 M, 22% margin'), ['$714000', '$3.7M', '22%'])


class AdminPackageTest(ListingTestBase):
    def setUp(self):
        super().setUp()
        self.wc.email_recipients = {'admin': ['listings-admin@example.com']}
        self.wc.save()

    def admin_emails(self):
        return [m for m in mail.outbox if 'Listing Info for Admin' in m.subject]

    def test_incomplete_package_reserves_but_does_not_send(self):
        self.approve_cim()
        self.approve_listing()
        mail.outbox.clear()
        # The tier is recomputed when the package is prepared (5-4), so the computed tier is what needs confirmation.
        unconfirmed = ('needs_confirmation', 'Open price; the administrator must confirm the tier')
        with mock.patch('collateral.listing_rules.tier', return_value=unconfirmed):
            response = self.launch()
        self.assertEqual(response.status_code, 200)
        self.assertIn('incomplete', response.json()['notice'])
        self.assertEqual(self.admin_emails(), [])
        self.assertTrue(Slot.objects.exclude(status='released').exists())
        package = response.json()['deal']['launchPackage']
        self.assertFalse(package['complete'])
        self.assertEqual([f['name'] for f in package['missing']], ['BBS listing tier'])

    def test_renewal_from_list_only(self):
        self.approve_cim()
        self.approve_listing()
        response = self.send('patch', f'{self.url}/launch', {'blastDate': next_weekday().isoformat(), 'blastPeriod': 'AM',
                                                              'channels': ['Website'], 'renewalInstructions': 'auto renew forever'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('renewal instruction', response.json()['error'])

    def test_complete_package_events_and_states(self):
        self.approve_cim()
        self.approve_listing()
        mail.outbox.clear()
        deal = self.launch().json()['deal']
        self.assertTrue(deal['launchPackage']['complete'], deal['launchPackage']['missing'])
        self.assertEqual(len(self.admin_emails()), 1)
        states = {s['label']: s['state'] for s in deal['launchStates']}
        self.assertEqual(len(states), 8)
        self.assertEqual(states['Package prepared'], 'done')
        self.assertEqual(states['Email prepared'], 'done')
        self.assertEqual(states['Administrative acknowledgement'], 'pending')
        # No brand calendar (Google Sheet) is written yet: the row never claims one was.
        calendar = next(s for s in deal['launchStates'] if s['label'] == 'Calendar write confirmation')
        self.assertEqual(calendar['state'], 'pending')
        self.assertEqual(calendar['detail'], "Saved in DealHack's calendar — the brand's Google Sheet is not connected yet")

        # Only an administrator records events; publication needs a note and an acknowledgement first.
        self.assertEqual(self.send('post', f'{self.url}/launch/events', {'kind': 'admin_ack'}).status_code, 403)
        self.sign_in('admin@example.com')
        self.assertEqual(self.send('post', f'{self.url}/launch/events', {'kind': 'published', 'note': 'BBS #123'}).status_code, 409)
        self.assertEqual(self.send('post', f'{self.url}/launch/events', {'kind': 'admin_ack'}).status_code, 200)
        self.assertEqual(self.send('post', f'{self.url}/launch/events', {'kind': 'published', 'note': ''}).status_code, 400)
        published = self.send('post', f'{self.url}/launch/events', {'kind': 'published', 'note': 'BBS #123 seen live'})
        self.assertEqual(published.status_code, 200)
        deal = published.json()['deal']
        self.assertEqual(deal['launchStates'][7]['state'], 'done')
        self.assertEqual(deal['stage'], 'launched')

        # Preparing the package again (a new slot) starts without the earlier events.
        self.sign_in()
        deal = self.launch(next_weekday(8), 'AM').json()['deal']
        self.assertEqual(deal['launchStates'][6]['state'], 'pending')
        # The slot reserved on approval, the one saved in Step 5, then the new one.
        self.assertEqual([r['status'] for r in deal['reservations']], ['released', 'released', 'reserved'])


class CalendarTest(ListingTestBase):
    def test_month_view_hides_other_brokers_deals(self):
        self.approve_cim()
        self.approve_listing()
        day = next_weekday()
        self.launch(day)
        month = day.strftime('%Y-%m')
        mine = self.client.get(f'{self.url}/calendar?month={month}').json()
        slot = next(s for s in mine['slots'] if s['date'] == day.isoformat())
        self.assertEqual((slot['period'], slot['dealId']), ('PM', self.deal['_id']))

        self.sign_in('other@example.com')
        other_deal = self.create_deal(companyName='Other Co')
        other = self.client.get(f"/api/deals/{other_deal['_id']}/calendar?month={month}").json()
        hidden = next(s for s in other['slots'] if s['date'] == day.isoformat())
        self.assertEqual((hidden['label'], hidden['dealId']), ('Reserved', None))
        self.assertEqual(self.client.get(f"/api/deals/{other_deal['_id']}/calendar?month=bad").status_code, 400)
