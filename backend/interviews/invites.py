"""Seller invitation links: random token in the URL, only its SHA-256 stored; a new link replaces the old one."""
import hashlib
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from operations.email import queue_email

from .models import Interview
from .services import bump, progress

INVITABLE = (Interview.Status.APPROVED, Interview.Status.SENT, Interview.Status.IN_PROGRESS)


class InviteError(Exception):
    def __init__(self, message, status=400, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def seller_url(token):
    return f'{settings.FRONTEND_ORIGIN}/seller/{token}'


def deal_url(deal):
    return f'{settings.FRONTEND_ORIGIN}/deals/{deal.id}?step=2'


@transaction.atomic
def send_invite(interview, user):
    """Create a fresh link, email it to the seller and mark the interview sent. Returns (token, email_message)."""
    deal = interview.deal
    if interview.status not in INVITABLE:
        raise InviteError('Approve the interview before sending it to the seller', status=409)
    if not deal.owner_email:
        raise InviteError('The deal has no seller email address')
    token = secrets.token_urlsafe(32)
    now = timezone.now()
    expires = now + timedelta(days=settings.SELLER_LINK_DAYS)
    interview.invite_token_hash = token_hash(token)
    interview.invite_email = deal.owner_email
    interview.invite_expires_at = expires
    interview.invite_revoked_at = None
    interview.invite_opened_at = None
    status = Interview.Status.SENT if interview.status == Interview.Status.APPROVED else interview.status
    bump(interview, status=status, sent_at=now)
    if deal.stage == 'intake':
        deal.stage = 'interview'
        deal.save(update_fields=['stage', 'updated_at'])
    message, _ = queue_email(
        kind='interview_invite', deal=deal, to=[deal.owner_email], cc=[user.email],
        subject=f'{deal.organization.name}: your Seller Interview for {deal.company_name}',
        template='interview_invite', dedupe_key=f'invite:{interview.id}:{interview.invite_token_hash[:16]}',
        context={'brand': deal.organization.name, 'seller_name': deal.owner_name, 'company_name': deal.company_name,
                 'broker_name': user.full_name or user.email, 'broker_email': user.email, 'link': seller_url(token),
                 'expires': expires.strftime('%B %d, %Y')},
    )
    return token, message


# Invitation states (prototype G1.6.2 INVITE_STATES), in the order the broker sees them.
INVITE_FLOW = [('draft', 'Draft'), ('prepared', 'Prepared'), ('accepted', 'Provider accepted'), ('delivered', 'Delivered'),
               ('opened', 'Opened'), ('in_progress', 'In progress'), ('submitted', 'Submitted')]
INVITE_LABELS = dict(INVITE_FLOW, failed='Failed — nothing was delivered', resend_required='Re-send required')


def invite_state(interview):
    """{state, label, reason, flow} for the seller invitation, from the interview and its latest invite email."""
    from operations.models import EmailMessage

    deal = interview.deal
    email = (EmailMessage.objects.filter(deal=deal, kind='interview_invite').order_by('-created_at').first()
             if interview.sent_at else None)
    reason = ''
    if interview.status == Interview.Status.SUBMITTED:
        state = 'submitted'
    elif interview.sent_at and interview.invite_email and             interview.invite_email.strip().lower() != (deal.owner_email or '').strip().lower():
        state, reason = 'resend_required', f'The seller email changed from {interview.invite_email} to {deal.owner_email}'
    elif not interview.sent_at:
        state = 'draft'
    elif email is not None and email.status == EmailMessage.Status.FAILED:
        state, reason = 'failed', email.error or 'The email provider rejected the message'
    elif interview.status == Interview.Status.IN_PROGRESS:
        state = 'in_progress'
    elif interview.invite_opened_at:
        state = 'opened'
    elif email is not None and email.status == EmailMessage.Status.DELIVERED:
        state = 'delivered'
    elif email is not None and email.status == EmailMessage.Status.ACCEPTED:
        state = 'accepted'
    else:
        state = 'prepared'
    return {'state': state, 'label': INVITE_LABELS[state], 'reason': reason,
            'flow': [{'state': k, 'label': v} for k, v in INVITE_FLOW],
            'sentAt': interview.sent_at.isoformat() if interview.sent_at else None}


def resolve(token):
    """Return the interview for a seller token or raise InviteError (404 unknown, 410 expired/revoked)."""
    if not token or len(token) > 100:
        raise InviteError('This interview link is not valid', status=404)
    interview = Interview.objects.select_related('deal', 'deal__organization', 'deal__broker').filter(
        invite_token_hash=token_hash(token)).first()
    if interview is None:
        raise InviteError('This interview link is not valid. Please use the latest link from your broker.', status=404)
    if interview.invite_revoked_at or (interview.invite_expires_at and interview.invite_expires_at < timezone.now()):
        raise InviteError('This interview link has expired. Please ask your broker for a new link.', status=410)
    return interview


@transaction.atomic
def submit(interview):
    from .services import outstanding

    complete, total = progress(interview)
    if complete < total:
        missing = outstanding(interview)
        raise InviteError(f'{len(missing)} required question(s) still need attention before you can finish.',
                          status=409, outstanding=missing)
    deal = interview.deal
    bump(interview, status=Interview.Status.SUBMITTED, submitted_at=timezone.now())
    broker = deal.broker
    queue_email(
        kind='interview_submitted', deal=deal, to=[broker.email],
        subject=f'Seller Interview completed: {deal.company_name} ({deal.code})',
        template='interview_submitted', dedupe_key=f'interview-submitted:{interview.id}',
        context={'brand': deal.organization.name, 'broker_name': broker.full_name or broker.email,
                 'company_name': deal.company_name, 'deal_code': deal.code, 'complete': complete, 'total': total,
                 'link': deal_url(deal)},
    )
