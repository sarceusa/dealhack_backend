"""Step 2: one status per deal, named as in the client's workflow email (Interview Generated, Interview Edited, Interview
Sent to Client, Client Completing Interview, Interview Submitted, Financials Ready, CIM in Development, CIM Ready for
Review; then CIM Approved, Listing Content Approved, Launched), and a "Sent" that is only claimed once the email
provider accepted the invitation. Runs against PostgreSQL like every other test."""
from datetime import datetime
from unittest import mock

from django.test import Client, override_settings

from deals.models import Deal
from interviews.models import Interview
from interviews.services import bump, progress
from operations.models import EmailMessage

from .tests_cim import PAGES
from .tests_financials import GOOD
from .tests_listings import ListingTestBase

FLOW = ['Queued', 'Accepted by the email provider', 'Opened by the client', 'Client completing', 'Submitted']


@override_settings(EMAIL_DELIVERS=True)
class DealStatusTest(ListingTestBase):
    def payload(self):
        return self.client.get(self.url).json()['deal']

    def status(self):
        return self.payload()['status']

    def shows(self, key, label, tone=None):
        status = self.status()
        self.assertEqual((status['key'], status['label']), (key, label), status)
        if tone:
            self.assertEqual(status['tone'], tone, status)
        return status

    def interview(self):
        return Interview.objects.get(id=self.deal['interview']['_id'])

    def approve(self):
        self.assertEqual(self.send('post', f'{self.url}/interview/approve').status_code, 200)

    def invite(self):
        response = self.send('post', f'{self.url}/interview/invite')
        self.assertEqual(response.status_code, 200, response.content)
        return response

    def token(self, response):
        return response.json()['sellerUrl'].rsplit('/', 1)[-1]

    # ---- the interview -----------------------------------------------------------------------------

    def test_a_new_deal_shows_interview_generated_on_the_deal_and_in_the_list(self):
        self.shows('interview_generated', 'Interview Generated')
        row = next(d for d in self.client.get('/api/deals').json()['deals'] if d['_id'] == self.deal['_id'])
        self.assertEqual(row['status']['label'], 'Interview Generated')

    def test_an_edited_or_approved_interview_shows_interview_edited(self):
        Interview.objects.filter(id=self.interview().id).update(status='edited')
        self.shows('interview_edited', 'Interview Edited')
        self.approve()
        self.shows('interview_edited', 'Interview Edited')

    def test_while_the_invitation_waits_for_the_email_provider_nothing_says_sent(self):
        self.approve()
        with override_settings(JOBS_INLINE=False):  # the email job waits for the worker
            self.invite()
        status = self.shows('interview_edited', 'Interview Edited')
        self.assertEqual(status['detail'], 'Sending to the client…')
        invite = self.payload()['interview']['invite']
        self.assertEqual((invite['state'], invite['label'], invite['acceptedAt']), ('prepared', 'Queued', None))

    def test_once_the_provider_accepts_the_email_it_is_sent_at_the_acceptance_time(self):
        self.approve()
        self.invite()
        email = EmailMessage.objects.get(kind='interview_invite')
        status = self.shows('interview_sent', 'Interview Sent to Client')
        self.assertEqual(datetime.fromisoformat(status['at']), email.accepted_at)
        invite = self.payload()['interview']['invite']
        self.assertEqual(datetime.fromisoformat(invite['acceptedAt']), email.accepted_at)
        self.assertEqual((invite['state'], invite['label'], invite['emailed']),
                         ('accepted', 'Accepted by the email provider', True))
        self.assertEqual([step['label'] for step in invite['flow']], FLOW)  # no "Delivered": there is no provider webhook

    def test_a_development_outbox_never_says_sent(self):
        self.approve()
        with override_settings(EMAIL_DELIVERS=False):
            response = self.invite()
            status = self.shows('interview_outbox', 'Interview Saved to Outbox', 'amber')
            invite = self.payload()['interview']['invite']
        self.assertEqual((invite['label'], invite['emailed']), ('Saved to the development outbox — not emailed', False))
        self.assertIn('not emailed', status['detail'])
        self.assertIn('development outbox', response.json()['notice'])
        self.assertNotIn('emailed to', response.json()['notice'])

    def test_a_failed_invitation_is_not_sent_and_says_why(self):
        self.approve()
        with mock.patch('operations.email.EmailMultiAlternatives.send', side_effect=OSError('connection refused')):
            response = self.invite()
        self.assertEqual(response.json()['noticeTone'], 'error')
        status = self.shows('interview_not_sent', 'Interview Not Sent', 'error')
        self.assertIn('The email server refused the connection', status['detail'])
        self.assertNotIn('OSError', status['detail'])
        self.assertIsNone(self.payload()['interview']['invite']['acceptedAt'])

    def test_a_changed_seller_address_requires_a_resend(self):
        self.approve()
        self.invite()
        Deal.objects.filter(id=self.deal['_id']).update(owner_email='new-owner@acme.test')
        status = self.shows('resend_required', 'Re-send Required', 'error')
        self.assertIn('new-owner@acme.test', status['detail'])

    def test_the_brokers_own_preview_is_not_the_client_opening_the_link(self):
        self.approve()
        token = self.token(self.invite())
        self.assertEqual(self.client.get(f'/api/seller/{token}').status_code, 200)  # signed in: the broker's preview
        self.assertIsNone(self.interview().invite_opened_at)
        self.shows('interview_sent', 'Interview Sent to Client')

        Client().get(f'/api/seller/{token}')  # the client, who has no account
        opened = self.interview().invite_opened_at
        status = self.shows('client_completing', 'Client Completing Interview')
        self.assertEqual(datetime.fromisoformat(status['at']), opened)
        done, total = progress(self.interview())
        self.assertEqual(status['detail'], f'{done} of {total} required answers confirmed')
        self.assertEqual(self.payload()['interview']['invite']['openedAt'], status['at'])

    def test_a_seller_save_that_changes_nothing_keeps_the_interview_sent(self):
        self.approve()
        token = self.token(self.invite())
        seller = Client(enforce_csrf_checks=True)
        questions = seller.get(f'/api/seller/{token}').json()['interview']['questions']
        csrf = {'HTTP_X_CSRFTOKEN': seller.cookies['csrftoken'].value}
        unchanged = [{'id': q['id'], 'answer': q['answer'], 'confirmed': q['confirmed'],
                      'notApplicable': q['notApplicable']} for q in questions]
        seller.patch(f'/api/seller/{token}/answers', {'answers': unchanged}, content_type='application/json', **csrf)
        self.assertEqual(self.interview().status, 'sent')
        first = next(i for i, q in enumerate(questions) if q['required'] and q['kind'] == 'question')
        unchanged[first].update(answer='A real answer', confirmed=True)
        seller.patch(f'/api/seller/{token}/answers', {'answers': unchanged}, content_type='application/json', **csrf)
        self.assertEqual(self.interview().status, 'in_progress')
        done, total = progress(self.interview())
        self.assertGreaterEqual(done, 1)
        self.assertEqual(self.status()['detail'], f'{done} of {total} required answers confirmed')

    def test_the_app_says_whether_email_really_goes_out(self):
        self.assertEqual(self.client.get('/api/auth/me').json()['user']['integrations']['email'], {'delivers': True})
        with override_settings(EMAIL_DELIVERS=False):
            self.assertEqual(self.client.get('/api/auth/me').json()['user']['integrations']['email'], {'delivers': False})

    # ---- financials, the CIM and after -------------------------------------------------------------

    def test_submitted_then_financials_ready_only_once_the_review_is_approved(self):
        interview = self.interview()
        bump(interview, status=Interview.Status.SUBMITTED)
        self.shows('interview_submitted', 'Interview Submitted', 'good')
        self.upload_statement()
        body = {'financials': GOOD, 'newerBusiness': True, 'newerBusinessNote': 'Founded 2024; two full years.'}
        self.assertEqual(self.send('patch', f'{self.url}/financials', body).status_code, 200)
        self.shows('interview_submitted', 'Interview Submitted')  # entered, not approved: not ready
        self.assertEqual(self.send('post', f'{self.url}/financials/approve', {'acknowledgeNewer': True}).status_code, 200)
        self.shows('financials_ready', 'Financials Ready', 'good')

    def test_a_cim_waiting_for_production_is_in_development(self):
        self.make_ready()
        with override_settings(JOBS_INLINE=False):
            self.assertEqual(self.send('patch', f'{self.url}/cim', {'pages': PAGES}).status_code, 200)
        self.shows('cim_development', 'CIM in Development')

    def test_a_reviewed_cim_is_ready_then_approved_then_out_of_date(self):
        self.approve_cim()
        self.shows('cim_approved', 'CIM Approved', 'good')
        self.send('patch', f'{self.url}/financials', {'financials': [{**GOOD[0], 'revenue': 999999}, *GOOD[1:]]})
        status = self.shows('cim_outdated', 'CIM Out of Date', 'error')
        self.assertIn('Financials changed', status['detail'])

    def test_a_rendered_and_reviewed_cim_is_ready_for_review(self):
        self.make_ready()
        self.save_pages()
        self.shows('cim_ready', 'CIM Ready for Review')

    def test_listing_content_approved_then_launched(self):
        self.approve_cim()
        self.approve_listing()
        self.shows('listing_approved', 'Listing Content Approved', 'good')
        Deal.objects.filter(id=self.deal['_id']).update(stage='launched')
        self.shows('launched', 'Launched', 'good')
