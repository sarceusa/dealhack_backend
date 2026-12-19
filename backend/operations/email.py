"""Durable email outbox. The intent is saved first (deduplicated); a job hands it to the configured provider.

Per docs/PROVENANCE_AND_QA.md: provider acceptance is recorded separately from opening/completion, and a
send whose outcome is unknown is NOT automatically resent.
"""
import base64

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.core.mail.message import make_msgid
from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.html import strip_tags

from dealhack.services.jobs import create_job
from dealhack.tasks import JobFailed, enqueue, handler

from .models import EmailMessage


def queue_email(*, kind, deal, to, subject, template, context, dedupe_key, cc=None, attachments=None, inline=None):
    """Create the outbox row and its delivery job once per dedupe_key. Returns (message, created).
    attachments: StoredFile rows sent with the message (read from private storage at delivery).
    inline: small generated files kept in the message itself, [(name, mime, bytes)] (a calendar invitation)."""
    html = render_to_string(f'emails/{template}.html', context)
    text = '\n'.join(line.strip() for line in strip_tags(html).splitlines() if line.strip())
    files = [{'fileId': str(f.id), 'name': f.original_name, 'mime': f.mime_type} for f in attachments or []]
    files += [{'name': name, 'mime': mime, 'content': base64.b64encode(data).decode()} for name, mime, data in inline or []]
    with transaction.atomic():
        message, created = EmailMessage.objects.get_or_create(
            dedupe_key=dedupe_key[:200],
            defaults={'deal': deal, 'kind': kind, 'recipients': list(to), 'cc': list(cc or []),
                      'subject': subject[:255], 'body_html': html, 'body_text': text, 'attachments': files},
        )
        if not created:
            return message, False
        job, _ = create_job(kind='deliver_email', idempotency_key=f'email:{message.id}', deal=deal)
        job.checkpoint = {'email_id': str(message.id)}
        job.save(update_fields=['checkpoint', 'updated_at'])
    enqueue(job)
    message.refresh_from_db()
    return message, True


@handler('deliver_email')
def deliver_email(job):
    with transaction.atomic():
        message = EmailMessage.objects.select_for_update().get(id=job.checkpoint['email_id'])
        if message.status in (EmailMessage.Status.ACCEPTED, EmailMessage.Status.DELIVERED):
            return job.checkpoint  # already handed to the provider: never send twice
        if message.attempts > 0:
            raise JobFailed('A previous send attempt has an unknown outcome; reconcile with the provider before resending.')
        message.attempts += 1
        message.save(update_fields=['attempts', 'updated_at'])
    email = EmailMultiAlternatives(message.subject, message.body_text, settings.DEFAULT_FROM_EMAIL,
                                   message.recipients, cc=message.cc or None)
    email.extra_headers['Message-ID'] = make_msgid(domain='dealhack.local')
    email.attach_alternative(message.body_html, 'text/html')
    for item in message.attachments or []:
        email.attach(item['name'], base64.b64decode(item['content']) if 'content' in item else _file_bytes(item['fileId']),
                     item['mime'])
    try:
        email.send(fail_silently=False)
    except Exception as exc:
        message.status = EmailMessage.Status.FAILED
        message.error = f'{type(exc).__name__}: {exc}'[:2000]
        message.save(update_fields=['status', 'error', 'updated_at'])
        raise JobFailed(message.error)
    message.status = EmailMessage.Status.ACCEPTED
    message.accepted_at = timezone.now()
    provider_id = getattr(email, 'provider_message_id', None) or email.extra_headers.get('Message-ID') or ''
    message.provider_message_id = provider_id[:200] or None
    message.save(update_fields=['status', 'accepted_at', 'provider_message_id', 'updated_at'])
    return {**job.checkpoint, 'accepted_at': message.accepted_at.isoformat()}


def _file_bytes(file_id):
    from deals.models import StoredFile
    from deals.storage import file_path

    return file_path(StoredFile.objects.get(id=file_id)).read_bytes()


def resend(message):
    """A new outbox row (same content, recipients and deal) for a failed message, delivered by its own job."""
    root = message.dedupe_key.split(':retry:')[0]
    count = EmailMessage.objects.filter(dedupe_key__startswith=f'{root}:retry:').count() + 1
    with transaction.atomic():
        new = EmailMessage.objects.create(
            deal=message.deal, kind=message.kind, recipients=message.recipients, cc=message.cc, subject=message.subject,
            body_html=message.body_html, body_text=message.body_text, attachments=message.attachments,
            dedupe_key=f'{root[:180]}:retry:{count}')
        job, _ = create_job(kind='deliver_email', idempotency_key=f'email:{new.id}', deal=message.deal)
        job.checkpoint = {'email_id': str(new.id)}
        job.save(update_fields=['checkpoint', 'updated_at'])
    enqueue(job)
    new.refresh_from_db()
    return new


# What a broker reads for a provider error; the raw "ExceptionName: detail" stays in EmailMessage.error for
# administrators. First match wins: (words that must all appear, lower case) -> plain sentence.
FRIENDLY_ERRORS = [
    (('resend', 'api key'), 'The email server rejected the login. An administrator needs to check the email settings.'),
    (('daily_quota_exceeded',), 'The daily email allowance is used up. Retry after midnight UTC, or an administrator '
                                'can upgrade the email plan.'),
    (('monthly_quota_exceeded',), 'The monthly email allowance is used up. An administrator needs to upgrade the email '
                                  'plan.'),
    (('resend', 'not verified'), 'The email server refused the sender address. An administrator needs to verify the '
                                 'sending domain in the email settings.'),
    (('resend', 'invalid `from`'), 'The email server refused the sender address. An administrator needs to write it as '
                                   '"Name <address@domain>" in the email settings.'),
    (('resend', 'testing emails'), 'The email server refused the sender address. An administrator needs to verify the '
                                   'sending domain in the email settings.'),
    (('authentication',), 'The email server rejected the login. An administrator needs to check the email settings.'),
    (('recipientsrefused',), 'The email server refused the recipient address. Check the address, then retry.'),
    (('senderrefused',), 'The email server refused the sender address. An administrator needs to check the email settings.'),
    (('refused',), 'The email server refused the connection. Retry in a few minutes; if it keeps failing, an '
                   'administrator needs to check the email settings.'),
    (('timeout',), 'The email server did not answer in time. Retry in a few minutes.'),
    (('timed out',), 'The email server did not answer in time. Retry in a few minutes.'),
    (('getaddrinfo',), 'The email server could not be found. An administrator needs to check the email settings.'),
    (('gaierror',), 'The email server could not be found. An administrator needs to check the email settings.'),
]
GENERIC_ERROR = 'The email provider reported an error. Retry, or ask an administrator to check the email settings.'


def friendly_error(error):
    """A provider error in plain words for brokers ('' when there is none)."""
    text = str(error or '').strip().lower()
    if not text:
        return ''
    return next((plain for words, plain in FRIENDLY_ERRORS if all(w in text for w in words)), GENERIC_ERROR)


def latest_email(deal, kind):
    return deal.emails.filter(kind=kind).order_by('-created_at').first()
