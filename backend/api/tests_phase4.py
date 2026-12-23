"""Prototype G1.6.2, phase 4: deal management, documents, permissions, home, interview versions, auth,
financials, CIM, listing, admin and owner consoles. PostgreSQL like every other test."""
from django.core.files.uploadedfile import SimpleUploadedFile

from interviews.models import Interview

from .testing import ApiTestBase


class DealTestBase(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"

    def upload(self, name='a.pdf', content=b'%PDF-1.4 a', category='supporting'):
        return self.client.post(f'{self.url}/files', {'file': SimpleUploadedFile(name, content, content_type='application/pdf'),
                                                      'category': category}, **self.csrf())


class IntakeEditTest(DealTestBase):
    def test_patch_changes_only_sent_fields_and_audits(self):
        from operations.models import AuditEvent

        r = self.send('patch', self.url, {'description': 'Sells premium supplies online', 'askingPrice': '1600000'})
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(sorted(body['changed']), ['askingPrice', 'description'])
        self.assertEqual(body['deal']['description'], 'Sells premium supplies online')
        self.assertEqual(body['deal']['askingPrice'], 1600000.0)
        self.assertEqual(body['deal']['companyName'], 'Acme Supplies')
        self.assertTrue(AuditEvent.objects.filter(action='deal.intake_edited', deal_id=self.deal['_id']).exists())

    def test_patch_validation(self):
        self.assertIn('Company name', self.send('patch', self.url, {'companyName': ' '}).json()['error'])
        self.assertIn('Website', self.send('patch', self.url, {'website': 'not a domain'}).json()['error'])
        self.assertEqual(self.send('patch', self.url, {}).json()['changed'], [])

    def test_other_broker_cannot_patch(self):
        self.sign_out()
        self.sign_in('other@example.com')
        self.assertEqual(self.send('patch', self.url, {'description': 'x'}).status_code, 404)


class RegenerateTest(DealTestBase):
    def test_keeps_matching_answers_and_bumps_version(self):
        interview = Interview.objects.get(deal_id=self.deal['_id'])
        first = interview.questions.filter(is_required=True).first()
        first.answer, first.answer_state = 'Kept answer', 'confirmed'
        first.save()
        version = interview.version
        r = self.send('post', f'{self.url}/interview/regenerate')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIn('earlier answers kept', r.json()['notice'])
        interview.refresh_from_db()
        # Regenerate makes one version; the AI job it queues (inline in tests) adds another for its suggestions.
        self.assertTrue(interview.versions.filter(number=version + 1, snapshot__status='edited').exists())
        self.assertEqual(interview.version, version + 2)
        self.assertEqual(interview.status, 'edited')
        self.assertTrue(interview.questions.filter(prompt=first.prompt, answer='Kept answer', answer_state='confirmed').exists())

    def test_refused_after_sending(self):
        Interview.objects.filter(deal_id=self.deal['_id']).update(status='sent')
        self.assertEqual(self.send('post', f'{self.url}/interview/regenerate').status_code, 409)


class DuplicateTest(DealTestBase):
    def test_finds_same_name_or_website(self):
        hits = self.client.get('/api/deals/duplicates', {'name': 'acme supplies'}).json()['duplicates']
        self.assertEqual([h['_id'] for h in hits], [self.deal['_id']])
        hits = self.client.get('/api/deals/duplicates', {'website': 'https://www.acme.test/'}).json()['duplicates']
        self.assertEqual(len(hits), 1)
        self.assertEqual(self.client.get('/api/deals/duplicates', {'name': 'Other Co'}).json()['duplicates'], [])

    def test_other_brokers_deals_are_not_revealed(self):
        self.sign_out()
        self.sign_in('other@example.com')
        self.assertEqual(self.client.get('/api/deals/duplicates', {'name': 'Acme Supplies'}).json()['duplicates'], [])


class UploadRulesTest(DealTestBase):
    def test_empty_file_rejected(self):
        r = self.upload(content=b'')
        self.assertEqual(r.status_code, 400)
        self.assertIn('empty', r.json()['error'])

    def test_same_content_rejected(self):
        self.assertEqual(self.upload('a.pdf').status_code, 201)
        r = self.upload('copy.pdf')
        self.assertEqual(r.status_code, 409)
        self.assertIn('a.pdf', r.json()['error'])

    def test_category_count_limit(self):
        from . import views

        import io

        from PIL import Image

        def png(shade):  # pictures are checked, so each upload is a real (and different) picture
            buffer = io.BytesIO()
            Image.new('RGB', (8, 8), (shade, 0, 0)).save(buffer, 'PNG')
            return buffer.getvalue()

        views.UPLOAD_LIMITS['image'] = (10, 2)
        self.addCleanup(views.UPLOAD_LIMITS.__setitem__, 'image', (10, 40))
        for i in range(2):
            self.assertEqual(self.upload(f'{i}.png', png(i), 'image').status_code, 201)
        r = self.upload('3.png', png(3), 'image')
        self.assertEqual(r.status_code, 400)
        self.assertIn('Remove one first', r.json()['error'])

    def test_image_size_limit(self):
        r = self.upload('big.png', b'x' * (10 * 1024 * 1024 + 1), 'image')
        self.assertEqual(r.status_code, 400)
        self.assertIn('10 MB', r.json()['error'])


class BrandOptionsTest(ApiTestBase):
    def test_broker_sees_own_brands_owner_sees_all(self):
        from accounts.models import Organization, User

        self.assertEqual(self.sign_in()['brandOptions'], ['Website Closers'])
        self.sign_out()
        User.objects.create_user('own@example.com', password='long_random_password_9', full_name='O', is_owner=True)
        options = self.sign_in('own@example.com')['brandOptions']
        self.assertEqual(options, list(Organization.objects.filter(is_active=True).order_by('name').values_list('name', flat=True)))


class DocumentsTest(DealTestBase):
    def test_remove_uploaded_file(self):
        from operations.models import AuditEvent

        file_id = self.upload('notes.pdf').json()['file']['_id']
        r = self.send('delete', f'{self.url}/files/{file_id}')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertNotIn(file_id, [f['_id'] for f in r.json()['deal']['files']])
        self.assertEqual(self.client.get(f'{self.url}/files/{file_id}').status_code, 404)
        self.assertTrue(AuditEvent.objects.filter(action='file.removed', object_id=file_id).exists())
        # The same content can be uploaded again once the old copy is removed.
        self.assertEqual(self.upload('notes.pdf').status_code, 201)

    def test_file_used_as_evidence_cannot_be_removed(self):
        from deals.models import ResearchItem, StoredFile

        file_id = self.upload('report.pdf').json()['file']['_id']
        ResearchItem.objects.create(deal_id=self.deal['_id'], statement='Grew', source_file=StoredFile.objects.get(id=file_id))
        r = self.send('delete', f'{self.url}/files/{file_id}')
        self.assertEqual(r.status_code, 409)
        self.assertIn('research finding', r.json()['error'])

    def test_generated_file_and_other_broker(self):
        from deals.models import StoredFile

        generated = StoredFile.objects.create(deal_id=self.deal['_id'], category='cim_pdf', storage_key='x/gen.pdf',
                                              original_name='gen.pdf')
        self.assertEqual(self.send('delete', f'{self.url}/files/{generated.id}').status_code, 409)
        file_id = self.upload('mine.pdf').json()['file']['_id']
        self.sign_out()
        self.sign_in('other@example.com')
        self.assertEqual(self.send('delete', f'{self.url}/files/{file_id}').status_code, 404)


class OwnerReadOnlyTest(DealTestBase):
    def setUp(self):
        super().setUp()
        from accounts.models import User

        User.objects.create_user('own@example.com', password='long_random_password_9', full_name='Olive Owner', is_owner=True)
        self.sign_out()
        self.sign_in('own@example.com')

    def test_owner_can_read_but_not_write(self):
        self.assertEqual(self.client.get(self.url).status_code, 200)
        r = self.send('patch', self.url, {'description': 'Owner edit'})
        self.assertEqual(r.status_code, 403)
        self.assertIn('read-only', r.json()['error'])
        self.assertEqual(self.send('post', f'{self.url}/interview/regenerate').status_code, 403)
        self.assertEqual(self.send('post', f'{self.url}/interview/approve').status_code, 403)

    def test_owner_who_brokers_the_deal_can_edit(self):
        r = self.send('post', '/api/deals', {**__import__('api.testing', fromlist=['NEW_DEAL']).NEW_DEAL, 'companyName': 'Own Co'})
        self.assertEqual(r.status_code, 201, r.content)
        own = f"/api/deals/{r.json()['deal']['_id']}"
        self.assertEqual(self.send('patch', own, {'description': 'Mine'}).status_code, 200)


class HomeProgressTest(DealTestBase):
    def test_new_deal_progress_in_list(self):
        row = next(d for d in self.client.get('/api/deals').json()['deals'] if d['_id'] == self.deal['_id'])
        p = row['progress']
        self.assertEqual((p['step'], p['stepCount']), (2, 6))
        self.assertEqual(p['nextAction'], 'Approve the Seller Interview')
        self.assertEqual(p['attention'], [])
        self.assertTrue(0 < p['percent'] < 100)

    def test_failed_email_and_job_need_attention(self):
        from operations.models import EmailMessage, Job

        EmailMessage.objects.create(deal_id=self.deal['_id'], kind='interview_invite', recipients=['a@b.test'],
                                    subject='Your interview', status='failed', error='SMTP refused')
        Job.objects.create(deal_id=self.deal['_id'], kind='cim.render', idempotency_key='t1', status='failed', error='boom')
        keys = [a['key'] for a in self.client.get(self.url).json()['deal']['progress']['attention']]
        self.assertEqual(sorted(keys), ['email', 'job'])

    def test_cascade_is_one_attention_item(self):
        from deals.models import Deal
        from deals.validity import entry, progress

        states = {'intake': entry('current', step=1), 'interview': entry('current', step=2),
                  'invite': entry('current', step=2), 'finReview': entry('current', step=3),
                  'cim': entry('stale', 'Seller Interview answers changed after CIM approval.', 3),
                  'listing': entry('stale', 'The CIM it was approved against is no longer current: x', 4, derived=True),
                  'schedule': entry('stale', 'Listing content changed status: y', 5, derived=True),
                  'package': entry('stale', 'The admin package was prepared from inputs that changed.', 5, derived=True)}
        p = progress(Deal.objects.get(id=self.deal['_id']), states)
        self.assertEqual(p['step'], 3)
        self.assertEqual([(a['key'], a['blocks']) for a in p['attention']], [('cim', ['listing content', 'launch'])])


class InterviewVersionsTest(DealTestBase):
    def questions(self):
        return self.client.get(self.url).json()['deal']['interview']['questions']

    def save(self, rows, **extra):
        return self.send('patch', f'{self.url}/interview', {'questions': rows, **extra})

    def test_list_view_and_restore(self):
        rows = self.questions()
        original = rows[0]['text']
        start = self.client.get(f'{self.url}/interview/versions').json()['current']
        self.assertEqual(self.save([{**rows[0], 'text': 'Changed wording'}] + rows[1:]).status_code, 200)
        listing = self.client.get(f'{self.url}/interview/versions').json()
        self.assertEqual(listing['current'], start + 1)
        self.assertEqual(listing['versions'][0]['number'], start + 1)
        old = self.client.get(f'{self.url}/interview/versions/{start}').json()
        self.assertEqual(old['questions'][0]['text'], original)
        r = self.send('post', f'{self.url}/interview/versions/{start}/restore')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['deal']['interview']['version'], start + 2)
        self.assertEqual(self.questions()[0]['text'], original)
        self.assertEqual(self.client.get(f'{self.url}/interview/versions').json()['versions'][0]['note'], f'Restored from version {start}')
        self.assertEqual(self.send('post', f'{self.url}/interview/versions/{start + 2}/restore').status_code, 409)
        self.assertEqual(self.send('post', f'{self.url}/interview/versions/99/restore').status_code, 409)

    def test_submitted_interview_is_read_only(self):
        rows = self.questions()
        start = self.client.get(f'{self.url}/interview/versions').json()['current']
        self.assertEqual(self.save([{**rows[0], 'text': 'Changed wording'}] + rows[1:]).status_code, 200)
        Interview.objects.filter(deal_id=self.deal['_id']).update(status='submitted')
        edited = [{**rows[0], 'answer': 'Corrected answer'}] + rows[1:]
        self.assertEqual(self.save(edited).status_code, 409)
        self.assertEqual(self.save(edited, correctionNote='Seller confirmed by phone').status_code, 409)
        self.assertEqual(self.send('post', f'{self.url}/interview/versions/{start}/restore', {'note': 'x'}).status_code, 409)
        self.assertEqual(self.questions()[0]['text'], 'Changed wording')
        self.assertEqual(Interview.objects.get(deal_id=self.deal['_id']).status, 'submitted')

    def test_blocks_allow_na_and_confirm(self):
        rows = self.questions()
        rows[0] = {**rows[0], 'answer': 'Confirmed by broker', 'confirmed': True, 'allowNa': False}
        rows.insert(1, {'text': 'Please read before answering', 'section': rows[0]['section'], 'kind': 'note', 'answer': 'x'})
        rows.insert(2, {'text': 'List your suppliers', 'section': rows[0]['section'], 'kind': 'table', 'columns': ['Name', 'Share']})
        self.assertEqual(self.save(rows).status_code, 200)
        saved = self.questions()
        self.assertEqual((saved[0]['answerState'], saved[0]['allowNa']), ('confirmed', False))
        self.assertEqual((saved[1]['kind'], saved[1]['answer'], saved[1]['required']), ('note', '', False))
        self.assertEqual((saved[2]['kind'], saved[2]['columns']), ('table', ['Name', 'Share']))


class SellerNaTest(DealTestBase):
    def test_na_not_allowed_and_reason_kept_on_undo(self):
        from django.test import Client

        rows = self.client.get(self.url).json()['deal']['interview']['questions']
        rows[0] = {**rows[0], 'allowNa': False}
        self.send('patch', f'{self.url}/interview', {'questions': rows})
        self.send('post', f'{self.url}/interview/approve')
        token = self.send('post', f'{self.url}/interview/invite').json()['sellerUrl'].rsplit('/', 1)[-1]
        seller = Client(enforce_csrf_checks=True)
        qs = seller.get(f'/api/seller/{token}').json()['interview']['questions']
        csrf = {'HTTP_X_CSRFTOKEN': seller.cookies['csrftoken'].value}
        patch = lambda answers: seller.patch(f'/api/seller/{token}/answers', {'answers': answers}, content_type='application/json', **csrf)
        self.assertEqual(patch([{'id': qs[0]['id'], 'notApplicable': True, 'naReason': 'n/a'}]).status_code, 400)
        self.assertEqual(patch([{'id': qs[1]['id'], 'notApplicable': True, 'naReason': 'We have none'}]).status_code, 200)
        after = patch([{'id': qs[1]['id'], 'answer': '', 'notApplicable': False}]).json()['interview']['questions'][1]
        self.assertFalse(after['notApplicable'])
        self.assertEqual(after['naReason'], 'We have none')


class PasswordResetTest(ApiTestBase):
    def link_parts(self):
        import re

        from django.core import mail

        body = mail.outbox[-1].alternatives[0][0]
        uid, token = re.search(r'/reset-password/([^/]+)/([^"\s]+)"', body).groups()
        return uid, token

    def test_forgot_and_reset(self):
        from django.core import mail

        from operations.models import EmailMessage

        r = self.send('post', '/api/auth/password/forgot', {'email': 'BROKER@example.com'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        stored = EmailMessage.objects.get(kind='password_reset')
        self.assertNotIn('/reset-password/', stored.body_html)  # the link is never stored
        uid, token = self.link_parts()
        url = f'/api/auth/password/reset/{uid}/{token}'
        self.assertEqual(self.client.get(url).json()['email'], 'broker@example.com')
        self.assertEqual(self.send('post', url, {'password': 'short'}).status_code, 400)
        self.assertEqual(self.send('post', url, {'password': 'a brand new passphrase 42'}).status_code, 200)
        self.assertEqual(self.client.get(url).status_code, 410)  # one use only
        r = self.send('post', '/api/auth/login', {'email': 'broker@example.com', 'password': 'a brand new passphrase 42'})
        self.assertEqual(r.status_code, 200)

    def test_unknown_email_same_answer_no_mail(self):
        from django.core import mail

        r = self.send('post', '/api/auth/password/forgot', {'email': 'nobody@example.com'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(self.client.get('/api/auth/password/reset/xx/yy').status_code, 410)


class FinancialsPhase4Test(DealTestBase):
    THREE = [{'year': y, 'revenue': 1000000 + i, 'grossProfit': 600000, 'sde': 300000, 'ebitda': 250000,
              'brokerVerified': True} for i, y in enumerate((2023, 2024, 2025))]

    def statement(self):
        r = self.upload('pl.pdf', b'%PDF-1.4 p&l', 'financial')
        return r.json()['file']['_id']

    def test_cogs_must_match_gross_profit(self):
        self.statement()
        rows = [{**r, 'cogs': 500000} for r in self.THREE]  # 1,000,000 - 500,000 != 600,000
        reasons = self.send('patch', f'{self.url}/financials', {'financials': rows}).json()['financial']['reasons']
        self.assertTrue(any('COGS' in r for r in reasons), reasons)
        rows = [{**r, 'cogs': r['revenue'] - 600000} for r in self.THREE]
        body = self.send('patch', f'{self.url}/financials', {'financials': rows}).json()
        self.assertFalse(any('COGS' in r for r in body['financial']['reasons']))
        self.assertEqual(body['deal']['financials'][0]['cogs'], 400000.0)

    def test_source_document_per_year(self):
        file_id = self.statement()
        rows = [{**self.THREE[0], 'sourceFileId': file_id}] + self.THREE[1:]
        body = self.send('patch', f'{self.url}/financials', {'financials': rows}).json()
        first = body['deal']['financials'][0]
        self.assertEqual((first['sourceFileId'], first['sourceFileName']), (file_id, 'pl.pdf'))
        bad = [{**self.THREE[0], 'sourceFileId': '00000000-0000-0000-0000-000000000000'}]
        self.assertEqual(self.send('patch', f'{self.url}/financials', {'financials': bad}).status_code, 400)

    def test_newer_business_acknowledgement_and_require_review(self):
        self.statement()
        two = self.THREE[1:]
        self.send('patch', f'{self.url}/financials', {'financials': two, 'newerBusiness': True, 'newerBusinessNote': 'Opened 2024'})
        r = self.send('post', f'{self.url}/financials/approve')
        self.assertEqual(r.status_code, 400)
        self.assertIn('newer business', r.json()['error'])
        self.assertEqual(self.send('post', f'{self.url}/financials/approve', {'acknowledgeNewer': True}).status_code, 200)
        self.assertEqual(self.send('post', f'{self.url}/financials/require-review', {'reason': 'x'}).status_code, 400)
        r = self.send('post', f'{self.url}/financials/require-review', {'reason': 'Seller sent restated 2025 figures'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['deal']['validity']['finReview']['state'], 'stale')
        self.assertEqual(self.send('post', f'{self.url}/financials/require-review', {'reason': 'again please'}).status_code, 409)


class CimPhase4Test(DealTestBase):
    """Composition with reasons, automatic first draft, outline download, older versions, render retry."""

    def make_ready(self, approve=True):
        from django.utils import timezone

        from interviews.services import bump

        from .tests_financials import GOOD

        interview = Interview.objects.get(id=self.deal['interview']['_id'])
        interview.questions.update(answer_state='confirmed', answer='We sell online with loyal repeat customers.',
                                   confirmed_at=timezone.now())
        bump(interview, status=Interview.Status.SUBMITTED, submitted_at=timezone.now())
        if approve:
            self.upload_statement()
            self.send('patch', f'{self.url}/financials', {'financials': GOOD, 'newerBusiness': True,
                                                          'newerBusinessNote': 'Founded 2024; two full years.'})
            return self.send('post', f'{self.url}/financials/approve', {'acknowledgeNewer': True})

    def test_composition_lists_required_pages_with_reasons(self):
        body = self.client.get(f'{self.url}/cim/composition').json()
        titles = [p['title'] for p in body['pages']]
        self.assertIn('Executive Summary', titles)
        self.assertTrue(all(p['reason'] for p in body['pages']))
        self.assertTrue(all(p['kind'] == 'required' for p in body['pages'][:8]))
        self.assertTrue(all(e['reason'] for e in body['excluded']))
        self.assertFalse(body['autodraftReady'])

    def test_autodraft_waits_for_both_approvals_and_runs_once(self):
        from django.test import override_settings
        from unittest import mock

        from collateral import cim as cim_service
        from operations.models import Job

        with override_settings(CIM_AUTODRAFT=True), mock.patch('collateral.render.soffice_path', return_value=None):
            self.make_ready(approve=False)
            self.assertFalse(cim_service.queue_autodraft(Interview.objects.get(id=self.deal['interview']['_id']).deal))
            r = self.make_ready()
            self.assertEqual(r.status_code, 200, r.content)
            self.assertIn('draft', r.json()['notice'].lower())
            from deals.models import Deal

            deal = Deal.objects.get(id=self.deal['_id'])
            self.assertEqual(deal.cim_versions.count(), 1)
            self.assertIsNone(cim_service.queue_autodraft(deal))  # a CIM exists now
            self.assertEqual(Job.objects.filter(kind='cim_autodraft', deal=deal).count(), 1)

    def test_manual_draft_outline_and_versions(self):
        from unittest import mock

        self.make_ready()
        with mock.patch('collateral.render.soffice_path', return_value=None):
            r = self.send('post', f'{self.url}/cim/draft')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.send('post', f'{self.url}/cim/draft').status_code, 409)
        outline = self.client.get(f'{self.url}/cim/outline.txt')
        self.assertEqual(outline.status_code, 200)
        self.assertIn('attachment', outline['Content-Disposition'])
        self.assertIn('Executive Summary', outline.content.decode())
        number = r.json()['deal']['cim']['number']
        version = self.client.get(f'{self.url}/cim/versions/{number}').json()
        self.assertTrue(version['pages'])
        self.assertEqual(self.client.get(f'{self.url}/cim/versions/999').status_code, 404)

    def test_retry_render_only_for_blocked_job(self):
        from unittest import mock

        from .tests_cim import fake_renders

        self.assertEqual(self.send('post', f'{self.url}/cim/render/retry').status_code, 404)
        self.make_ready()
        with mock.patch('collateral.render.soffice_path', return_value=None):
            self.send('post', f'{self.url}/cim/draft')
        cim = self.client.get(self.url).json()['deal']['cim']
        self.assertIn(cim['render']['status'], ('blocked', 'failed'))
        with fake_renders():
            r = self.send('post', f'{self.url}/cim/render/retry')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIn('rendered', r.json()['notice'])
        self.assertEqual(self.send('post', f'{self.url}/cim/render/retry').status_code, 409)

    def test_a_render_left_waiting_for_a_retry_shows_as_failed_and_can_be_retried(self):
        """D96: a render that failed once (LibreOffice timed out) goes back to "queued" for a retry; when no retry comes
        (the dev server has no scheduler, or its thread was lost), it is shown as failed with its reason, not as
        "Waiting to start" for ever, and Retry production runs it again."""
        from datetime import timedelta
        from unittest import mock

        from django.utils import timezone

        from operations.models import Job

        from .tests_cim import fake_renders

        def timeout(job):
            raise RuntimeError('LibreOffice did not finish within 300 seconds')

        self.make_ready()
        with mock.patch.dict('dealhack.tasks.HANDLERS', {'cim_render': timeout}):
            self.send('post', f'{self.url}/cim/draft')
        render = self.client.get(self.url).json()['deal']['cim']['render']
        self.assertEqual(render['status'], 'queued')  # its retry is due
        progress = self.client.get(f'{self.url}/progress').json()
        stage = next(a['stage'] for a in progress['active'] if a['kind'] == 'cim_render')
        self.assertEqual(stage, 'Trying again after a problem: LibreOffice did not finish within 300 seconds')

        Job.objects.filter(kind='cim_render', status='queued').update(updated_at=timezone.now() - timedelta(minutes=30))
        render = self.client.get(self.url).json()['deal']['cim']['render']
        self.assertEqual(render['status'], 'failed')
        self.assertEqual(render['error'], 'LibreOffice did not finish within 300 seconds')  # no Python class name
        progress = self.client.get(f'{self.url}/progress').json()
        self.assertNotIn('cim_render', [a['kind'] for a in progress['active']])
        self.assertIn('LibreOffice did not finish', ' '.join(a.get('blocker', '') for a in progress['attention']))
        with fake_renders():
            r = self.send('post', f'{self.url}/cim/render/retry')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIn('rendered', r.json()['notice'])


from .tests_listings import GOOD as LISTING, ListingTestBase, next_weekday  # noqa: E402


class ListingPhase4Test(ListingTestBase):
    """Listing versions and reopen, distinctive terms, name fragments, brand opener, reminder per version."""

    def test_versions_and_reopen_keep_approved_until_replaced(self):
        self.approve_cim()
        self.assertEqual(self.send('post', f'{self.url}/listings/reopen').status_code, 409)  # nothing approved yet
        self.approve_listing()
        r = self.send('post', f'{self.url}/listings/reopen')
        self.assertEqual(r.status_code, 200, r.content)
        listings = r.json()['deal']['listings']
        self.assertEqual((listings['number'], listings['status']), (2, 'ready'))
        self.assertEqual(listings['marketplace'], LISTING['marketplace'])
        self.assertEqual(self.send('post', f'{self.url}/listings/reopen').status_code, 409)
        rows = self.client.get(f'{self.url}/listings/versions').json()['versions']
        self.assertEqual([(v['number'], v['status']) for v in rows], [(2, 'ready'), (1, 'approved')])
        first = self.client.get(f'{self.url}/listings/versions/1').json()
        self.assertEqual(first['websiteTitle'], LISTING['websiteTitle'])
        self.assertEqual(self.client.get(f'{self.url}/listings/versions/9').status_code, 404)
        self.assertEqual(self.send('post', f'{self.url}/listings/approve').status_code, 200)
        rows = self.client.get(f'{self.url}/listings/versions').json()['versions']
        self.assertEqual([v['status'] for v in rows], ['approved', 'superseded'])

    def test_distinctive_terms_fragments_and_descriptor(self):
        r = self.send('patch', self.url, {'descriptor': 'Premium outdoor gear brand', 'anonymityTerms': 'Trailblazer, trailblazer, X',
                                          'companyName': 'Zephyr Supplies'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['deal']['anonymityTerms'], ['Trailblazer'])
        self.assertEqual(r.json()['deal']['descriptor'], 'Premium outdoor gear brand')
        self.approve_cim()
        copy = {**LISTING, 'marketplace': LISTING['marketplace'] + ' Our Trailblazer line sells best.'}
        issues = self.send('patch', f'{self.url}/listings', copy).json()['issues']
        self.assertTrue(any('distinctive term "Trailblazer"' in i for i in issues), issues)
        # "Zephyr" is a distinctive word of "Zephyr Supplies"; "Supplies" is generic. Fragments only warn.
        copy = {**LISTING, 'marketplace': LISTING['marketplace'] + ' Zephyr quality and fast supplies throughout.'}
        body = self.send('patch', f'{self.url}/listings', copy).json()
        self.assertFalse(any('Zephyr' in i for i in body['deal']['listings']['issues']))  # not blocking
        self.assertTrue(any('part of the company name appears (Zephyr)' in w for w in body['deal']['listings']['warnings']))

    def test_brand_opener_required_when_configured(self):
        self.wc.listing_rules = {**(self.wc.listing_rules or {}), 'opener': 'Website Closers presents'}
        self.wc.save()
        self.approve_cim()
        issues = self.send('patch', f'{self.url}/listings', LISTING).json()['issues']
        self.assertTrue(any('opener' in i for i in issues), issues)
        copy = {**LISTING, 'marketplace': 'Website Closers presents ' + LISTING['marketplace']}
        self.assertFalse(any('opener' in i for i in self.send('patch', f'{self.url}/listings', copy).json()['issues']))

    def test_reminder_once_per_listing_version(self):
        from datetime import timedelta

        from django.utils import timezone

        from collateral.listings import remind_stale

        self.approve_cim()
        later = timezone.now() + timedelta(hours=30)
        self.assertEqual(remind_stale(later), 0)  # 4-13: no listing content waiting yet, so nothing to approve
        self.send('patch', f'{self.url}/listings', LISTING)  # a draft (version 1) now waits
        self.assertEqual(remind_stale(later), 1)
        self.assertEqual(remind_stale(later), 0)


class LaunchPhase4Test(ListingTestBase):
    """Prepare package + history, extra blast dates, holidays, brand time zone, next free slot."""

    def setUp(self):
        super().setUp()
        self.approve_cim()
        self.approve_listing()

    def test_prepare_package_records_history(self):
        # Approval reserved the next free slot and prepared the package (5-8), so it can be prepared again at once.
        self.assertEqual(self.send('post', f'{self.url}/launch/package').status_code, 200)
        self.assertEqual(self.launch().status_code, 200)
        r = self.send('post', f'{self.url}/launch/package')
        self.assertEqual(r.status_code, 200, r.content)
        packages = r.json()['deal']['launch']['packages']
        self.assertEqual([p['trigger'] for p in packages], ['manual', 'schedule', 'manual', 'approval'])
        self.assertTrue(all(p['formFileId'] and 'complete' in p for p in packages))

    def test_extra_blasts(self):
        main = next_weekday(3)
        self.launch(main, 'PM')
        extra = next_weekday(10)
        r = self.send('post', f'{self.url}/launch/blasts', {'blastDate': extra.isoformat(), 'blastPeriod': 'AM'})
        self.assertEqual(r.status_code, 200, r.content)
        launch = r.json()['deal']['launch']
        self.assertEqual(launch['blastDate'], main.isoformat())  # the main slot is unchanged
        self.assertEqual([b['date'] for b in launch['extraBlasts']], [extra.isoformat()])
        # The main slot itself is taken, so the extra blast moves to the other period of that day (5-11).
        moved = self.send('post', f'{self.url}/launch/blasts', {'blastDate': main.isoformat(), 'blastPeriod': 'PM'})
        self.assertEqual(moved.status_code, 200, moved.content)
        self.assertIn('reserved instead', moved.json()['notice'])
        self.assertIn((main.isoformat(), 'AM'), [(b['date'], b['period']) for b in moved.json()['deal']['launch']['extraBlasts']])
        # Moving the main blast keeps the extra ones.
        self.launch(next_weekday(5), 'AM')
        launch = self.client.get(self.url).json()['deal']['launch']
        self.assertEqual(len(launch['extraBlasts']), 2)
        blast = launch['extraBlasts'][0]['_id']
        self.assertEqual(self.send('delete', f'{self.url}/launch/blasts/{blast}').status_code, 200)
        self.assertEqual(self.send('delete', f'{self.url}/launch/blasts/{blast}').status_code, 404)

    def test_holidays_timezone_and_next_free(self):
        holiday = next_weekday(4)
        self.wc.calendar_rules = {'timezone': 'America/Los_Angeles', 'holidays': [holiday.isoformat()]}
        self.wc.save()
        r = self.launch(holiday)
        self.assertEqual(r.status_code, 400)
        self.assertIn('holiday', r.json()['error'])
        month = holiday.strftime('%Y-%m')
        cal = self.client.get(f'{self.url}/calendar?month={month}').json()
        self.assertEqual(cal['timezone'], 'America/Los_Angeles')
        self.assertIn(holiday.isoformat(), cal['holidays'])
        self.assertTrue(cal['nextFree']['date'])
        self.assertNotEqual(cal['nextFree']['date'], holiday.isoformat())


class AdminPhase4Test(DealTestBase):
    """Invites, email detail and retry, brand fields with owner approval, deal registry, production overview."""

    def as_admin(self):
        self.sign_out()
        self.sign_in('admin@example.com')

    def as_owner(self):
        from accounts.models import User

        from .testing import PASSWORD

        if not User.objects.filter(email='owner@example.com').exists():
            User.objects.create_user('owner@example.com', password=PASSWORD, full_name='Olive Owner', is_owner=True)
        self.sign_out()
        self.sign_in('owner@example.com')

    def test_invite_creates_user_membership_and_sends_link(self):
        from django.core import mail

        from accounts.models import Membership, User
        from operations.models import EmailMessage

        self.as_admin()
        url = '/api/admin/users'
        self.assertEqual(self.send('post', url, {'email': 'bad', 'fullName': 'X', 'brandId': str(self.wc.id)}).status_code, 400)
        self.assertEqual(self.send('post', url, {'email': 'n@example.com', 'fullName': 'N', 'brandId': str(self.sf.id)}).status_code, 404)
        self.assertEqual(self.send('post', url, {'email': 'n@example.com', 'fullName': 'N', 'role': 'owner',
                                                 'brandId': str(self.wc.id)}).status_code, 400)
        r = self.send('post', url, {'email': 'New@Example.com', 'fullName': 'Nina New', 'brandId': str(self.wc.id)})
        self.assertEqual(r.status_code, 201, r.content)
        user = User.objects.get(email='new@example.com')
        self.assertFalse(user.has_usable_password())
        self.assertTrue(Membership.objects.filter(user=user, organization=self.wc, role='broker').exists())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('/reset-password/', mail.outbox[0].alternatives[0][0])
        stored = EmailMessage.objects.get(kind='password_invite')
        self.assertNotIn('/reset-password/', stored.body_html)  # the link is never stored
        again = self.send('post', url, {'email': 'new@example.com', 'brandId': str(self.wc.id)})
        self.assertEqual(again.status_code, 409)

    def test_email_detail_and_retry_creates_new_attempt(self):
        from unittest import mock

        from operations.email import queue_email
        from operations.models import EmailMessage

        from deals.models import Deal

        deal = Deal.objects.get(id=self.deal['_id'])
        with mock.patch('operations.email.EmailMultiAlternatives.send', side_effect=OSError('smtp down')):
            failed, _ = queue_email(kind='test', deal=deal, to=['x@example.com'], subject='Hello', template='admin_listing',
                                    context={'brand': 'WC', 'lines': [], 'deal_code': deal.code, 'link': 'http://x'},
                                    dedupe_key='test:1')
        failed.refresh_from_db()
        self.assertEqual(failed.status, 'failed')
        self.as_admin()
        detail = self.client.get(f'/api/admin/emails/{failed.id}').json()['email']
        self.assertTrue(detail['retryable'])
        self.assertIn('smtp down', detail['error'])
        r = self.send('post', f'/api/admin/emails/{failed.id}/retry')
        self.assertEqual(r.status_code, 200, r.content)
        new = EmailMessage.objects.get(id=r.json()['emailId'])
        self.assertEqual((new.status, new.dedupe_key), ('accepted', 'test:1:retry:1'))
        failed.refresh_from_db()
        self.assertEqual(failed.status, 'failed')  # the failure stays on record
        self.assertEqual(self.send('post', f'/api/admin/emails/{failed.id}/retry').status_code, 409)
        self.assertEqual(self.send('post', f'/api/admin/emails/{new.id}/retry').status_code, 409)
        history = self.client.get(f'/api/admin/emails/{new.id}').json()['email']['history']
        self.assertEqual([h['status'] for h in history], ['failed', 'accepted'])

    def test_brand_rules_wait_for_owner_and_rejection_needs_note(self):
        self.as_admin()
        url = f'/api/admin/brands/{self.wc.id}'
        self.assertEqual(self.send('patch', url, {'domain': 'not a domain'}).status_code, 400)
        self.assertEqual(self.send('patch', url, {'channels': ['Fax']}).status_code, 400)
        self.assertEqual(self.send('patch', url, {'calendarRules': {'timezone': 'Mars/Base'}}).status_code, 400)
        r = self.send('patch', url, {'opener': 'Website Closers presents', 'domain': 'https://websiteclosers.com/',
                                     'channels': ['Website', 'BizBuySell'],
                                     'calendarRules': {'timezone': 'America/Chicago', 'holidays': '2026-12-25, 2026-12-24'}})
        self.assertEqual(r.status_code, 200, r.content)
        brand = r.json()['brand']
        self.assertEqual(brand['calendarRules']['holidays'], ['2026-12-24', '2026-12-25'])  # operational: applied now
        self.assertEqual(brand['opener'], '')
        self.assertEqual(brand['pendingChanges']['changes']['domain'], 'websiteclosers.com')
        pid = brand['pendingChanges']['_id']
        self.as_owner()
        self.assertEqual(self.send('patch', f'/api/admin/corrections/{pid}', {'status': 'rejected'}).status_code, 400)
        self.assertEqual(self.send('patch', f'/api/admin/corrections/{pid}', {'status': 'approved'}).status_code, 200)
        self.wc.refresh_from_db()
        self.assertEqual(self.wc.listing_rules['opener'], 'Website Closers presents')
        self.assertEqual(self.wc.listing_rules['channels'], ['Website', 'BizBuySell'])
        # The owner's own edits apply at once.
        r = self.send('patch', url, {'representation': {'Services': {'noun': 'Agency', 'specialty': 'Service Brokers'}}})
        self.assertIsNone(r.json()['brand']['pendingChanges'])
        self.assertEqual(r.json()['brand']['representation']['Services'], {'noun': 'Agency', 'specialty': 'Service Brokers'})

    def test_registry_and_overview(self):
        self.create_deal(companyName='Bravo Widgets', website='bravo.test')
        self.as_admin()
        reg = self.client.get('/api/admin/deals?q=bravo').json()
        self.assertEqual([d['company'] for d in reg['deals']], ['Bravo Widgets'])
        self.assertEqual(len(self.client.get('/api/admin/deals').json()['deals']), 2)
        self.assertEqual(self.client.get('/api/admin/deals?stage=launched').json()['deals'], [])
        overview = self.client.get('/api/admin/overview').json()
        self.assertEqual(overview['total'], 2)
        self.assertEqual(sum(s['count'] for s in overview['stages']), 2)
        self.sign_out()
        self.sign_in()
        self.assertEqual(self.client.get('/api/admin/overview').status_code, 403)


class OwnerPhase4Test(DealTestBase):
    """Global overview, system health, SOW ledger, workflow rules, backup export -> import as a new copy."""

    def setUp(self):
        super().setUp()
        from accounts.models import User

        from .testing import PASSWORD

        User.objects.create_user('owner@example.com', password=PASSWORD, full_name='Olive Owner', is_owner=True)
        self.broker_session = True

    def as_owner(self):
        self.sign_out()
        self.sign_in('owner@example.com')

    def test_owner_only(self):
        for path in ('overview', 'health', 'requirements', 'rules', 'backup/options'):
            self.assertEqual(self.client.get(f'/api/owner/{path}').status_code, 403, path)
        self.assertEqual(self.client.get(f"/api/owner/deals/{self.deal['_id']}/export").status_code, 403)

    def test_overview_health_ledger_rules(self):
        self.as_owner()
        overview = self.client.get('/api/owner/overview').json()
        wc = next(b for b in overview['brands'] if b['brand'] == self.wc.name)
        self.assertEqual(wc['total'], 1)
        health = self.client.get('/api/owner/health').json()
        names = [c['name'] for c in health['checks']]
        self.assertIn('Database', names)
        self.assertEqual(health['checks'][0]['state'], 'ok')
        self.assertIn('PostgreSQL', health['checks'][0]['detail'])
        ledger = self.client.get('/api/owner/requirements').json()
        self.assertTrue(ledger['requirements'] and 'id' in ledger['requirements'][0])
        csv_response = self.client.get('/api/owner/requirements?format=csv')
        self.assertIn('attachment', csv_response['Content-Disposition'])
        rules = self.client.get('/api/owner/rules').json()
        self.assertEqual(rules['decided'][0]['code'], 'D1')
        self.assertTrue(any(q['code'] == 'Q1' for q in rules['open']))

    def test_backup_status_file(self):
        import os
        import tempfile

        from django.test import override_settings

        self.as_owner()
        with tempfile.NamedTemporaryFile(delete=False) as handle:
            path = handle.name
        try:
            with override_settings(BACKUP_STATUS_FILE=path):
                check = next(c for c in self.client.get('/api/owner/health').json()['checks'] if c['name'] == 'Last backup')
                self.assertEqual(check['state'], 'ok')
        finally:
            os.unlink(path)

    def test_export_then_import_creates_new_copy(self):
        import json

        from django.core.files.uploadedfile import SimpleUploadedFile

        from deals.models import Deal
        from interviews.models import Interview

        interview = Interview.objects.get(deal_id=self.deal['_id'])
        q = interview.questions.first()
        q.answer, q.answer_state = 'Exported answer', 'confirmed'
        q.save()
        self.upload_statement()
        rows = [{'year': y, 'revenue': 1000000, 'grossProfit': 600000, 'sde': 300000, 'ebitda': 250000, 'brokerVerified': True}
                for y in (2023, 2024, 2025)]
        self.send('patch', f'{self.url}/financials', {'financials': rows})
        self.as_owner()
        export = self.client.get(f"/api/owner/deals/{self.deal['_id']}/export")
        self.assertEqual(export.status_code, 200)
        data = json.loads(export.content)
        self.assertEqual((data['format'], data['source']['code']), ('dealhack-deal-export', self.deal['code']))
        self.assertEqual(len(data['files']), 1)
        self.assertEqual(self.send('post', '/api/owner/backup/import', {'data': {'format': 'other'}}).status_code, 400)
        upload = SimpleUploadedFile('export.json', export.content, content_type='application/json')
        r = self.client.post('/api/owner/backup/import', {'file': upload}, **self.csrf())
        self.assertEqual(r.status_code, 201, r.content)
        body = r.json()
        self.assertNotEqual(body['code'], self.deal['code'])
        copy = Deal.objects.get(id=body['dealId'])
        original = Deal.objects.get(id=self.deal['_id'])
        self.assertEqual((copy.company_name, copy.broker.email), (original.company_name, 'broker@example.com'))
        self.assertTrue(copy.interviews.get().questions.filter(answer='Exported answer').exists())
        self.assertEqual(copy.financial_reviews.get().lines.filter(metric='revenue').count(), 3)
        self.assertIn('Not copied', ' '.join(body['notes']))
        self.assertEqual(Deal.objects.count(), 2)  # the original is untouched
        original.refresh_from_db()
        self.assertEqual(original.code, self.deal['code'])


class BrandProposalMergeTest(DealTestBase):
    def test_repeated_admin_saves_merge_into_one_pending_proposal(self):
        from operations.models import ChangeProposal

        self.sign_out()
        self.sign_in('admin@example.com')
        url = f'/api/admin/brands/{self.wc.id}'
        self.send('patch', url, {'opener': 'Website Closers presents'})
        body = self.send('patch', url, {'domain': 'websiteclosers.com', 'opener': 'Website Closers proudly presents'}).json()
        self.assertEqual(ChangeProposal.objects.filter(organization=self.wc, status='proposed').count(), 1)
        self.assertEqual(body['brand']['pendingChanges']['changes'],
                         {'opener': 'Website Closers proudly presents', 'domain': 'websiteclosers.com'})


class MembershipRoleTest(DealTestBase):
    """D36/D37: the owner manages administrators and brands; brand admins manage the brokers of their brands."""

    as_admin = AdminPhase4Test.as_admin
    as_owner = AdminPhase4Test.as_owner

    def murl(self, user, org=None):
        from accounts.models import Membership

        return f"/api/admin/memberships/{Membership.objects.get(user=user, organization=org or self.wc).id}"

    def test_admin_manages_brokers_only(self):
        from accounts.models import Membership
        from operations.models import AuditEvent

        self.as_admin()
        self.assertEqual(self.send('patch', self.murl(self.other), {'role': 'admin'}).status_code, 403)
        r = self.send('patch', self.murl(self.other), {'active': False})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(Membership.objects.get(user=self.other, organization=self.wc).is_active)
        self.assertTrue(AuditEvent.objects.filter(action='user.deactivated', object_id=str(self.other.id)).exists())
        self.assertEqual(self.send('patch', self.murl(self.other), {'active': True}).status_code, 200)
        second = self.make_user('admin2@example.com', 'Ann Two', self.wc, 'admin')
        self.assertEqual(self.send('patch', self.murl(second), {'active': False}).status_code, 403)
        self.assertEqual(self.send('patch', self.murl(self.admin), {'role': 'broker'}).status_code, 403)
        users = self.client.get('/api/admin/users').json()['users']
        self.assertTrue(all(b.get('_id') for u in users for b in u['brands']))

    def test_only_owner_creates_admins(self):
        url = '/api/admin/users'
        self.as_admin()
        body = {'email': 'boss@example.com', 'fullName': 'Bo Boss', 'role': 'admin', 'brandId': str(self.wc.id)}
        self.assertEqual(self.send('post', url, body).status_code, 403)
        self.assertEqual(self.send('post', url, {**body, 'role': 'broker'}).status_code, 201)
        self.as_owner()
        self.assertEqual(self.send('post', url, {**body, 'email': 'boss2@example.com'}).status_code, 201)

    def test_owner_changes_roles_and_keeps_one_admin(self):
        from accounts.models import Membership

        self.as_owner()
        self.assertEqual(self.send('patch', self.murl(self.other), {'role': 'owner'}).status_code, 400)
        refused = self.send('patch', self.murl(self.admin), {'active': False})
        self.assertEqual(refused.status_code, 409)
        self.assertIn('at least one active administrator', refused.json()['error'])
        self.assertEqual(self.send('patch', self.murl(self.other), {'role': 'admin'}).status_code, 200)
        self.assertEqual(self.send('patch', self.murl(self.admin), {'role': 'broker'}).status_code, 200)
        self.assertEqual(Membership.objects.get(user=self.admin, organization=self.wc).role, 'broker')

    def test_outside_brand_and_broker_refused(self):
        outsider = self.make_user('sf@example.com', 'Sam Sf', self.sf, 'broker')
        self.assertEqual(self.send('patch', self.murl(self.other), {'active': False}).status_code, 403)  # broker
        self.as_admin()
        self.assertEqual(self.send('patch', self.murl(outsider, self.sf), {'active': False}).status_code, 404)

    def test_owner_creates_and_switches_off_brands(self):
        from accounts.models import Organization
        from operations.models import AuditEvent

        self.as_admin()
        self.assertEqual(self.send('post', '/api/admin/brands', {'name': 'Acme Brokers'}).status_code, 403)
        self.as_owner()
        r = self.send('post', '/api/admin/brands', {'name': 'Acme Brokers'})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()['brand']['slug'], 'acme-brokers')
        self.assertTrue(AuditEvent.objects.filter(action='brand.created').exists())
        self.assertEqual(self.send('post', '/api/admin/brands', {'name': 'acme brokers'}).status_code, 409)
        self.assertEqual(self.send('post', '/api/admin/brands', {'name': 'A'}).status_code, 400)
        acme = Organization.objects.get(slug='acme-brokers')
        self.assertEqual(self.send('patch', f'/api/admin/brands/{acme.id}', {'active': False}).status_code, 200)
        listed = self.client.get('/api/admin/brands').json()['brands']
        acme_row = next(b for b in listed if b['slug'] == 'acme-brokers')
        self.assertFalse(acme_row['active'])  # owner still sees it
        self.assertEqual(acme_row['counts'], {'admins': 0, 'brokers': 0, 'deals': 0})
        wc_row = next(b for b in listed if b['_id'] == str(self.wc.id))
        self.assertGreaterEqual(wc_row['counts']['admins'] + wc_row['counts']['brokers'], 1)
        self.as_admin()
        self.assertEqual(self.send('patch', f'/api/admin/brands/{self.wc.id}', {'active': False}).status_code, 403)


class BrandAccessTest(DealTestBase):
    """D70: the owner moves a person's access to another brand or gives them another brand (SOW 5B, D36)."""

    as_admin = AdminPhase4Test.as_admin
    as_owner = AdminPhase4Test.as_owner
    murl = MembershipRoleTest.murl

    def test_owner_moves_a_broker_without_deals_to_another_brand(self):
        from accounts.models import Membership
        from operations.models import AuditEvent

        self.as_owner()
        r = self.send('patch', self.murl(self.other), {'brandId': str(self.sf.id)})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIn('SellerForce', r.json()['notice'])
        self.assertTrue(Membership.objects.filter(user=self.other, organization=self.sf, role='broker').exists())
        self.assertFalse(Membership.objects.filter(user=self.other, organization=self.wc).exists())
        self.assertTrue(AuditEvent.objects.filter(action='user.brand_changed', object_id=str(self.other.id)).exists())

    def test_a_broker_with_deals_in_the_brand_is_not_moved(self):
        self.as_owner()
        r = self.send('patch', self.murl(self.broker), {'brandId': str(self.sf.id)})  # the broker of self.deal
        self.assertEqual(r.status_code, 409)
        self.assertIn('Add brand access', r.json()['error'])

    def test_moving_keeps_one_admin_per_brand_and_refuses_duplicates(self):
        self.as_owner()
        self.assertEqual(self.send('patch', self.murl(self.admin), {'brandId': str(self.sf.id)}).status_code, 409)
        self.make_user('sfo@example.com', 'Sam Sf', self.sf, 'broker')
        self.assertEqual(self.send('post', f'/api/admin/users/{self.other.id}/memberships', {'brandId': str(self.sf.id), 'role': 'broker'}).status_code, 201)
        self.assertEqual(self.send('patch', self.murl(self.other), {'brandId': str(self.sf.id)}).status_code, 409)  # already there

    def test_owner_adds_another_brand(self):
        from accounts.models import Membership
        from operations.models import AuditEvent

        self.as_owner()
        url = f'/api/admin/users/{self.broker.id}/memberships'
        r = self.send('post', url, {'brandId': str(self.sf.id), 'role': 'broker'})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(set(Membership.objects.filter(user=self.broker).values_list('organization__slug', flat=True)),
                         {'website-closers', 'sellerforce'})
        self.assertTrue(AuditEvent.objects.filter(action='user.brand_added', object_id=str(self.broker.id)).exists())
        self.assertEqual(self.send('post', url, {'brandId': str(self.sf.id), 'role': 'admin'}).status_code, 409)
        self.assertEqual(self.send('post', url, {'brandId': str(self.sf.id), 'role': 'owner'}).status_code, 400)

    def test_only_the_owner_changes_brands_and_nobody_their_own(self):
        self.as_admin()
        self.assertEqual(self.send('patch', self.murl(self.other), {'brandId': str(self.sf.id)}).status_code, 403)
        self.assertEqual(self.send('post', f'/api/admin/users/{self.other.id}/memberships', {'brandId': str(self.sf.id), 'role': 'broker'}).status_code, 403)
        self.as_owner()
        from accounts.models import User

        me = self.send('post', f"/api/admin/users/{User.objects.get(email='owner@example.com').id}/memberships",
                       {'brandId': str(self.sf.id), 'role': 'broker'})
        self.assertEqual(me.status_code, 409)
