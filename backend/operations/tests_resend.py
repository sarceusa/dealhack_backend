"""Resend email backend: sends through Resend's HTTPS API (Railway Hobby blocks SMTP). No real network calls."""
import base64
import io
import json
import urllib.error
from unittest import mock

from django.core.mail import EmailMultiAlternatives, get_connection
from django.test import SimpleTestCase, TestCase, override_settings

from operations.email import friendly_error

BACKEND = 'operations.email_backends.ResendEmailBackend'
SETTINGS = {'EMAIL_BACKEND': BACKEND, 'RESEND_API_KEY': 're_test', 'RESEND_API_BASE': 'https://api.resend.test'}


class FakeResend:
    """Records each request; replies with an id, or raises the queued HTTP error."""

    def __init__(self, error=None):
        self.requests, self.error = [], error

    def __call__(self, request, timeout=None):
        self.requests.append({'url': request.full_url, 'method': request.get_method(),
                              'headers': {k.lower(): v for k, v in request.header_items()},
                              'body': json.loads(request.data.decode()), 'timeout': timeout})
        if self.error:
            status, payload = self.error
            raise urllib.error.HTTPError(request.full_url, status, 'error', {}, io.BytesIO(json.dumps(payload).encode()))
        return io.BytesIO(json.dumps({'id': '49a3999c-0ce1-4ea6-ab68-afcd6dc2e794'}).encode())


def message(**kwargs):
    email = EmailMultiAlternatives(kwargs.get('subject', 'Your interview link'), kwargs.get('text', 'Hello\nLine two'),
                                   kwargs.get('from_email', 'DealHack <no-reply@example-broker.test>'),
                                   kwargs.get('to', ['seller@example-co.test']), cc=kwargs.get('cc'),
                                   bcc=kwargs.get('bcc'), reply_to=kwargs.get('reply_to'))
    if kwargs.get('html', True):
        email.attach_alternative('<p>Hello</p>', 'text/html')
    return email


@override_settings(**SETTINGS)
class ResendBackendTest(SimpleTestCase):
    def send(self, email, fake=None, fail_silently=False):
        fake = fake or FakeResend()
        with mock.patch('operations.email_backends.urllib.request.urlopen', fake):
            sent = get_connection(fail_silently=fail_silently).send_messages([email])
        return sent, fake

    def test_posts_the_message_to_the_resend_api_with_a_bearer_key(self):
        sent, fake = self.send(message(cc=['partner@example-co.test'], reply_to=['broker@example-broker.test']))
        self.assertEqual(sent, 1)
        request = fake.requests[0]
        self.assertEqual((request['method'], request['url']), ('POST', 'https://api.resend.test/emails'))
        self.assertEqual(request['headers']['authorization'], 'Bearer re_test')
        self.assertEqual(request['headers']['content-type'], 'application/json')
        self.assertTrue(request['headers']['user-agent'])  # Resend answers 403 without one
        self.assertEqual(request['body'], {
            'from': 'DealHack <no-reply@example-broker.test>',
            'to': ['seller@example-co.test'],
            'cc': ['partner@example-co.test'],
            'reply_to': ['broker@example-broker.test'],
            'subject': 'Your interview link',
            'text': 'Hello\nLine two',
            'html': '<p>Hello</p>',
        })
        self.assertTrue(request['timeout'])

    def test_keeps_the_provider_message_id_on_the_message(self):
        email = message()
        self.send(email)
        self.assertEqual(email.provider_message_id, '49a3999c-0ce1-4ea6-ab68-afcd6dc2e794')

    def test_text_only_message_sends_text_without_html(self):
        _, fake = self.send(message(html=False, text='Price < $5M'))
        body = fake.requests[0]['body']
        self.assertEqual(body['text'], 'Price < $5M')
        self.assertNotIn('html', body)

    def test_attachments_are_sent_as_base64(self):
        email = message(bcc=['audit@example-broker.test'])
        email.attach('CIM.pdf', b'%PDF-1.7 bytes', 'application/pdf')
        _, fake = self.send(email)
        body = fake.requests[0]['body']
        self.assertEqual(body['bcc'], ['audit@example-broker.test'])
        self.assertEqual(body['attachments'], [{'filename': 'CIM.pdf', 'content': base64.b64encode(b'%PDF-1.7 bytes').decode()}])

    def test_an_api_error_raises_with_the_resend_reason(self):
        fake = FakeResend(error=(401, {'statusCode': 401, 'name': 'validation_error', 'message': 'API key is invalid'}))
        with self.assertRaisesMessage(Exception, 'Resend HTTP 401 validation_error: API key is invalid'):
            self.send(message(), fake)

    def test_fail_silently_returns_zero_instead_of_raising(self):
        sent, _ = self.send(message(), FakeResend(error=(429, {'name': 'rate_limit_exceeded', 'message': 'Too many'})),
                            fail_silently=True)
        self.assertEqual(sent, 0)

    @override_settings(RESEND_API_KEY='')
    def test_a_missing_key_fails_before_any_request(self):
        fake = FakeResend()
        with self.assertRaisesMessage(Exception, 'RESEND_API_KEY is not set'):
            self.send(message(), fake)
        self.assertEqual(fake.requests, [])

    def test_resend_errors_read_as_plain_sentences_for_brokers(self):
        self.assertIn('rejected the login', friendly_error('ResendError: Resend HTTP 401 validation_error: API key is invalid'))
        self.assertIn('rejected the login', friendly_error('ResendError: Resend HTTP 401 missing_api_key: Missing API Key'))
        self.assertIn('daily email allowance', friendly_error(
            'ResendError: Resend HTTP 429 daily_quota_exceeded: You have exceeded your daily email sending quota.'))
        self.assertIn('monthly email allowance', friendly_error(
            'ResendError: Resend HTTP 429 monthly_quota_exceeded: You have exceeded your monthly email sending quota.'))
        self.assertIn('sender address', friendly_error(
            'ResendError: Resend HTTP 403 validation_error: The `broker.com` domain is not verified.'))
        self.assertIn('sender address', friendly_error(
            'ResendError: Resend HTTP 403 validation_error: You can only send testing emails to your own email address'))
        self.assertIn('sender address', friendly_error(
            'ResendError: Resend HTTP 422 validation_error: Invalid `from` field. The email address needs to follow the '
            '`email@example.com` or `Name <email@example.com>` format.'))


@override_settings(**SETTINGS)
class ResendDeliveryTest(TestCase):
    def test_the_outbox_records_resends_message_id(self):
        from dealhack.services.jobs import create_job
        from operations.email import deliver_email
        from operations.models import EmailMessage

        row = EmailMessage.objects.create(kind='test', recipients=['seller@example-co.test'], subject='Hi',
                                          body_html='<p>Hi</p>', body_text='Hi', dedupe_key='resend-test')
        job, _ = create_job(kind='deliver_email', idempotency_key=f'email:{row.id}')
        job.checkpoint = {'email_id': str(row.id)}
        with mock.patch('operations.email_backends.urllib.request.urlopen', FakeResend()):
            deliver_email(job)
        row.refresh_from_db()
        self.assertEqual((row.status, row.provider_message_id),
                         (EmailMessage.Status.ACCEPTED, '49a3999c-0ce1-4ea6-ab68-afcd6dc2e794'))
