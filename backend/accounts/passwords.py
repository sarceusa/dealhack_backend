"""Password reset and set-password links (forgot password, and invitations from the admin console).

The link carries Django's one-time token (it stops working once the password changes, or after
PASSWORD_RESET_TIMEOUT). The email is sent directly rather than through the outbox, so the link is never stored:
the outbox row kept for the audit has the link removed."""
from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.html import strip_tags
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode

from operations.models import EmailMessage

from .models import User

SUBJECTS = {'reset': 'Reset your DealHack password', 'invite': 'You are invited to DealHack'}


def reset_link(user):
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    return f'{settings.FRONTEND_ORIGIN}/reset-password/{uid}/{default_token_generator.make_token(user)}'


def send_link(user, kind='reset', invited_by=None, brand=''):
    """Email a set-password link. Returns the EmailMessage audit row (status accepted or failed)."""
    context = {'name': user.full_name or user.email, 'link': reset_link(user), 'kind': kind,
               'invited_by': (invited_by.full_name or invited_by.email) if invited_by else '', 'brand': brand,
               'hours': settings.PASSWORD_RESET_TIMEOUT // 3600}
    html = render_to_string('emails/password_link.html', context)
    text = '\n'.join(line.strip() for line in strip_tags(html).splitlines() if line.strip())
    redacted = {**context, 'link': '[link removed after sending]'}
    record = EmailMessage(kind=f'password_{kind}', recipients=[user.email], subject=SUBJECTS[kind],
                          body_html=render_to_string('emails/password_link.html', redacted),
                          body_text='Set-password link sent (removed from the stored copy).',
                          dedupe_key=f'password:{kind}:{user.pk}:{timezone.now().timestamp()}'[:200], attempts=1)
    email = EmailMultiAlternatives(SUBJECTS[kind], text, settings.DEFAULT_FROM_EMAIL, [user.email])
    email.attach_alternative(html, 'text/html')
    try:
        email.send(fail_silently=False)
        record.status, record.accepted_at = EmailMessage.Status.ACCEPTED, timezone.now()
    except Exception as exc:
        record.status, record.error = EmailMessage.Status.FAILED, f'{type(exc).__name__}: {exc}'[:2000]
    record.save()
    return record


def user_from_token(uid, token):
    """The user for a valid (uid, token) pair, else None."""
    try:
        user = User.objects.get(pk=force_str(urlsafe_base64_decode(uid)), is_active=True)
    except (User.DoesNotExist, ValueError, TypeError, OverflowError):
        return None
    return user if default_token_generator.check_token(user, token) else None
