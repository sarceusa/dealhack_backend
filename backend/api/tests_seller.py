from datetime import timedelta

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.utils import timezone

from interviews.models import Interview
from operations.models import EmailMessage, Job

from .testing import ApiTestBase


class SellerFlowTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"
        self.seller = Client(enforce_csrf_checks=True)

    def invite(self):
        self.assertEqual(self.send('post', f'{self.url}/interview/approve').status_code, 200)
        response = self.send('post', f'{self.url}/interview/invite')
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        token = body['sellerUrl'].rsplit('/', 1)[-1]
        self.assertTrue(body['sellerUrl'].startswith('http://front.test/seller/'))
        return token, body

    def seller_send(self, method, path, data=None):
        csrf = self.seller.cookies['csrftoken'].value
        return getattr(self.seller, method)(path, data or {}, content_type='application/json', HTTP_X_CSRFTOKEN=csrf)

    def test_invite_requires_approval(self):
        self.assertEqual(self.send('post', f'{self.url}/interview/invite').status_code, 409)

    def test_invite_sends_one_email_and_marks_sent(self):
        token, body = self.invite()
        self.assertEqual(body['deal']['interview']['status'], 'sent')
        self.assertTrue(body['deal']['interview']['sentAt'])
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['ann@acme.test'])
        self.assertIn(token, mail.outbox[0].alternatives[0][0])
        email = EmailMessage.objects.get(kind='interview_invite')
        self.assertEqual(email.status, 'accepted')
        self.assertEqual(Job.objects.get(kind='deliver_email').status, 'succeeded')
        self.assertEqual(body['deal']['emails'][0]['status'], 'accepted')

    def test_new_link_replaces_old(self):
        old, _ = self.invite()
        new = self.send('post', f'{self.url}/interview/invite').json()['sellerUrl'].rsplit('/', 1)[-1]
        self.assertEqual(self.seller.get(f'/api/seller/{old}').status_code, 404)
        self.assertEqual(self.seller.get(f'/api/seller/{new}').status_code, 200)

    def test_expired_link(self):
        token, _ = self.invite()
        Interview.objects.update(invite_expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self.seller.get(f'/api/seller/{token}').status_code, 410)

    def test_unknown_link(self):
        self.assertEqual(self.seller.get('/api/seller/not-a-real-token').status_code, 404)

    def test_the_seller_pages_get_the_word_files_cover(self):
        token, _ = self.invite()
        book = self.seller.get(f'/api/seller/{token}').json()['interview']['workbook']
        self.assertEqual((book['mark'], book['company']), ('Website Closers®', 'Acme Supplies'))
        self.assertIn({'label': 'Prepared for', 'value': 'Ann Owner'}, book['details'])
        self.assertEqual(book['version'], Interview.objects.get().version)

    def test_full_seller_completion(self):
        token, _ = self.invite()
        response = self.seller.get(f'/api/seller/{token}')
        self.assertEqual(response.status_code, 200)
        data = response.json()['interview']
        self.assertEqual((data['brand'], data['companyName']), ('Website Closers', 'Acme Supplies'))
        questions = data['questions']

        # Submitting too early lists what is missing.
        early = self.seller_send('post', f'/api/seller/{token}/submit')
        self.assertEqual(early.status_code, 409)
        self.assertIn('required question', early.json()['error'])
        self.assertEqual(len(early.json()['outstanding']), len([q for q in questions if q['required']]))

        answers = []
        for index, q in enumerate(questions):
            if index == 0:
                answers.append({'id': q['id'], 'answer': '', 'confirmed': False, 'notApplicable': True,
                                'naReason': 'We do not sell on marketplaces'})
            else:
                answers.append({'id': q['id'], 'answer': q['answer'] or 'Seller answer', 'confirmed': True, 'notApplicable': False})
        saved = self.seller_send('patch', f'/api/seller/{token}/answers', {'answers': answers})
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertEqual(saved.json()['interview']['status'], 'in_progress')

        suggestion = self.seller_send('post', f'/api/seller/{token}/suggestions', {'text': 'We have a patent', 'answer': 'US1'})
        self.assertEqual(suggestion.status_code, 201)

        upload = SimpleUploadedFile('extra.pdf', b'%PDF-1.4', content_type='application/pdf')
        uploaded = self.seller.post(f'/api/seller/{token}/files', {'file': upload},
                                    HTTP_X_CSRFTOKEN=self.seller.cookies['csrftoken'].value)
        self.assertEqual(uploaded.status_code, 201, uploaded.content)

        mail.outbox.clear()
        done = self.seller_send('post', f'/api/seller/{token}/submit')
        self.assertEqual(done.status_code, 200, done.content)
        self.assertIn('Thank you', done.json()['message'])
        self.assertEqual(done.json()['interview']['status'], 'submitted')
        self.assertEqual([m.to for m in mail.outbox], [['broker@example.com']])

        # Read-only afterwards, but still downloadable.
        self.assertEqual(self.seller_send('patch', f'/api/seller/{token}/answers', {'answers': answers}).status_code, 409)
        self.assertEqual(self.seller.get(f'/api/seller/{token}/interview.docx').status_code, 200)

        deal = self.client.get(self.url).json()['deal']
        self.assertEqual(deal['interview']['status'], 'submitted')
        self.assertEqual(deal['interview']['suggestions'][0]['status'], 'pending')
        self.assertEqual(self.send('patch', f'{self.url}/interview', {'questions': [{'text': 'x'}]}).status_code, 409)

    def seller_upload(self, token, content, name='filled.docx', confirm='1'):
        upload = SimpleUploadedFile(name, content)
        return self.seller.post(f'/api/seller/{token}/import', {'file': upload, 'confirm': confirm},
                                HTTP_X_CSRFTOKEN=self.seller.cookies['csrftoken'].value)

    def test_seller_word_import(self):
        import io

        from docx import Document

        token, _ = self.invite()
        questions = self.seller.get(f'/api/seller/{token}').json()['interview']['questions']
        workbook = self.seller.get(f'/api/seller/{token}/interview.docx').content
        document = Document(io.BytesIO(workbook))
        filled = 0
        for table in document.tables:
            if table.rows[0].cells[0].text != 'Question / Diligence Topic':
                continue  # a table block's grid, not questions (notes, pictures and charts are outside the tables)
            for row in table.rows[1:]:
                row.cells[1].text = 'N/A - no staff' if filled == 0 else f'Seller answer {filled}'
                filled += 1
        buffer = io.BytesIO()
        document.save(buffer)

        # Without the confirmation the answers are filled in but still need confirming.
        unconfirmed = self.seller_upload(token, buffer.getvalue(), confirm='0')
        self.assertEqual(unconfirmed.status_code, 200, unconfirmed.content)
        body = unconfirmed.json()
        self.assertEqual((body['imported'], body['unmatched']), (filled, 0))
        rows = body['interview']['questions']
        self.assertTrue(rows[0]['notApplicable'])
        self.assertEqual(rows[0]['naReason'], 'no staff')
        self.assertTrue(all(q['answer'].startswith('Seller answer') and not q['confirmed'] for q in rows[1:] if q['kind'] != 'note'))
        self.assertEqual(body['interview']['status'], 'in_progress')

        # A blank Word cell (e.g. an older download) does not erase an answer already given on the page.
        blank = Document(io.BytesIO(workbook))
        blank.save(stale := io.BytesIO())
        self.assertEqual(self.seller_upload(token, stale.getvalue()).status_code, 200)
        self.assertEqual(self.seller.get(f'/api/seller/{token}').json()['interview']['questions'][1]['answer'],
                         rows[1]['answer'])

        confirmed = self.seller_upload(token, buffer.getvalue()).json()
        self.assertTrue(all(q['confirmed'] for q in confirmed['interview']['questions'][1:] if q['kind'] != 'note'))
        self.assertEqual(self.seller_send('post', f'/api/seller/{token}/submit').status_code, 200)
        self.assertEqual(len(questions), len(confirmed['interview']['questions']))

        self.assertEqual(self.seller_upload(token, buffer.getvalue()).status_code, 409)  # read-only after submit

    def test_word_upload_confirms_only_suggestions_the_seller_accepted_or_changed(self):
        import io

        from docx import Document

        from interviews.docx_io import SUGGESTED_LABEL
        from interviews.models import Question

        for question in Question.objects.filter(interview__deal_id=self.deal['_id'], kind='question', answer_state='open')[:3]:
            Question.objects.filter(id=question.id).update(answer=f'AI draft {question.position}', answer_state='prefilled',
                                                           prefill_source='AI draft from: business description')
        token, _ = self.invite()
        self.seller.get(f'/api/seller/{token}')
        document = Document(io.BytesIO(self.seller.get(f'/api/seller/{token}/interview.docx').content))
        labelled = [row.cells[1] for table in document.tables for row in table.rows[1:]
                    if row.cells[1].paragraphs[0].text == SUGGESTED_LABEL]
        self.assertGreaterEqual(len(labelled), 4)
        accepted, changed = labelled[0], labelled[1]
        accepted._tc.remove(accepted.paragraphs[0]._p)  # label deleted: the seller accepts the suggestion
        changed.paragraphs[1].text = 'Corrected by the seller'  # label left, text changed: the seller's own answer
        document.save(buffer := io.BytesIO())

        response = self.seller_upload(token, buffer.getvalue())  # "I confirm the answers ..." ticked
        self.assertEqual(response.status_code, 200, response.content)
        rows = response.json()['interview']['questions']
        confirmed = [q['answer'] for q in rows if q['confirmed']]
        self.assertEqual(len(confirmed), 2)
        self.assertIn('Corrected by the seller', confirmed)
        unconfirmed = [q for q in rows if q['answer'] and not q['confirmed'] and not q['notApplicable']]
        self.assertEqual(len(unconfirmed), len(labelled) - 2)  # left as they were: still to be checked

    def test_seller_word_import_rejects_other_files(self):
        token, _ = self.invite()
        self.seller.get(f'/api/seller/{token}')
        self.assertEqual(self.seller_upload(token, b'%PDF-1.4', name='answers.pdf').status_code, 400)
        self.assertEqual(self.seller_upload(token, b'not a word file').status_code, 400)

    def test_seller_needs_csrf(self):
        token, _ = self.invite()
        self.seller.get(f'/api/seller/{token}')
        response = self.seller.patch(f'/api/seller/{token}/answers', {'answers': []}, content_type='application/json')
        self.assertEqual(response.status_code, 403)

    # ---- the broker's editor stays open while the seller answers: a save from an older copy must not undo them ----

    def broker_rows(self):
        return [dict(q) for q in self.client.get(self.url).json()['deal']['interview']['questions']]

    def seller_answers(self, token, *rows):
        self.seller.get(f'/api/seller/{token}')  # sets the CSRF cookie, as the seller page does
        response = self.seller_send('patch', f'/api/seller/{token}/answers', {'answers': list(rows)})
        self.assertEqual(response.status_code, 200, response.content)

    def test_a_stale_broker_save_keeps_the_sellers_answers(self):
        token, _ = self.invite()
        loaded = self.broker_rows()  # the broker's editor copy, loaded before the seller answers
        target = next(q for q in loaded if q['kind'] == 'question')
        self.seller_answers(token, {'id': target['_id'], 'answer': 'Written by the seller', 'confirmed': True})

        stale = next(q for q in loaded if q['_id'] == target['_id'])
        stale['text'] = 'Reworded by the broker'  # the broker's autosave: the full list, one question reworded
        response = self.send('patch', f'{self.url}/interview', {'questions': loaded})
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body['keptAnswers'], [target['_id']])
        self.assertIn('seller', body['notice'])
        row = next(q for q in body['deal']['interview']['questions'] if q['_id'] == target['_id'])
        self.assertEqual((row['text'], row['answer'], row['answerState']),
                         ('Reworded by the broker', 'Written by the seller', 'confirmed'))

    def test_a_broker_save_changes_only_the_rows_it_edits(self):
        self.invite()
        loaded = self.broker_rows()
        self.assertTrue(all(isinstance(q['rowVersion'], int) for q in loaded))
        edited = next(q for q in loaded if q['kind'] == 'question')
        edited['answer'] = 'Answered by the broker on a call'
        response = self.send('patch', f'{self.url}/interview', {'questions': loaded})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertNotIn('keptAnswers', response.json())
        after = {q['_id']: q for q in response.json()['deal']['interview']['questions']}
        self.assertEqual(after[edited['_id']]['answer'], 'Answered by the broker on a call')
        self.assertEqual(after[edited['_id']]['rowVersion'], edited['rowVersion'] + 1)
        untouched = [q for q in loaded if q['_id'] != edited['_id']]
        self.assertEqual([after[q['_id']]['rowVersion'] for q in untouched], [q['rowVersion'] for q in untouched])

    def test_word_upload_fills_answers_only_and_version_restore_waits_until_the_seller_submits(self):
        self.invite()  # sent: the seller may be answering now; a restore would replace every answer at once
        upload = SimpleUploadedFile('answers.docx', b'not read')
        imported = self.client.post(f'{self.url}/interview/import', {'file': upload}, **self.csrf())
        self.assertEqual(imported.status_code, 400, imported.content)  # read as the seller's answers; not a workbook
        self.assertIn('Word', imported.json()['error'])
        restored = self.send('post', f'{self.url}/interview/versions/1/restore')
        self.assertEqual(restored.status_code, 409, restored.content)
        self.assertIn('seller', restored.json()['error'])


class EmailOutboxTest(ApiTestBase):
    def test_dedupe_and_no_blind_resend(self):
        from operations.email import queue_email
        from dealhack.tasks import run_job

        self.sign_in()
        deal_id = self.create_deal()['_id']
        from deals.models import Deal
        deal = Deal.objects.get(id=deal_id)
        kwargs = dict(kind='test', deal=deal, to=['x@y.test'], subject='Hi', template='interview_submitted',
                      context={'brand': 'WC'}, dedupe_key='same-key')
        first, created = queue_email(**kwargs)
        second, created_again = queue_email(**kwargs)
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first.id, second.id)
        self.assertEqual(len(mail.outbox), 1)
        # A message whose earlier attempt has an unknown outcome is not resent.
        EmailMessage.objects.filter(id=first.id).update(status='queued')
        job = Job.objects.get(kind='deliver_email')
        Job.objects.filter(id=job.id).update(status='queued')
        self.assertEqual(run_job.run(str(job.id)), 'failed')
        self.assertEqual(len(mail.outbox), 1)
