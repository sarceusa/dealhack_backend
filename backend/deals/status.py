"""The deal's one status, shown wherever a deal's status appears (the workspace header, My deals, Home and the
interview editor).

The names are the client's (workflow email): Interview Generated, Interview Edited, Interview Sent to Client, Client
Completing Interview, Interview Submitted, Financials Ready, CIM in Development, CIM Ready for Review; continued in the
same style after the CIM: CIM Approved, Listing Content Approved, Launched. The furthest state the deal has reached
wins. Off the path: Interview Not Sent (the invitation email failed), Re-send Required (the seller's address changed),
CIM Out of Date (the approved CIM's inputs changed) and, without a real email backend, Interview Saved to Outbox.

"Sent" is claimed only when the email provider accepted the invitation (its acceptance time), never when the broker
pressed send; "Client Completing Interview" starts when the client opens the link, never on the broker's preview.
"""

STATES = {
    'interview_missing': ('Interview Not Generated', 'muted'),
    'interview_generated': ('Interview Generated', 'muted'),
    'interview_edited': ('Interview Edited', 'muted'),
    'interview_outbox': ('Interview Saved to Outbox', 'amber'),
    'interview_not_sent': ('Interview Not Sent', 'error'),
    'resend_required': ('Re-send Required', 'error'),
    'interview_sent': ('Interview Sent to Client', 'amber'),
    'client_completing': ('Client Completing Interview', 'amber'),
    'interview_submitted': ('Interview Submitted', 'good'),
    'financials_ready': ('Financials Ready', 'good'),
    'cim_development': ('CIM in Development', 'amber'),
    'cim_ready': ('CIM Ready for Review', 'amber'),
    'cim_outdated': ('CIM Out of Date', 'error'),
    'cim_approved': ('CIM Approved', 'good'),
    'listing_approved': ('Listing Content Approved', 'good'),
    'launched': ('Launched', 'good'),
}
ACTIVE = ('queued', 'running')


def _status(key, detail='', at=None, tone=None):
    label, default = STATES[key]
    return {'key': key, 'label': label, 'tone': tone or default, 'detail': detail,
            'at': at.isoformat() if at else None}


def _cim_status(deal, states):
    """The CIM's part of the status, or None before the CIM is started."""
    from collateral.cim import render_state
    from collateral.editor import editor_state
    from collateral.writer import writer_state

    cim = deal.cim_versions.order_by('-number').first()
    writer = writer_state(deal)
    if writer['state'] in ACTIVE:
        return _status('cim_development', 'The AI writer is writing the pages')
    if cim is None:
        return None
    render, editor = render_state(cim), editor_state(deal)
    if cim.status in ('queued', 'generating') or render['status'] in ACTIVE or editor['state'] == 'waiting':
        return _status('cim_development', 'Rendering the slides')
    if cim.status == 'qa' or editor['state'] in ACTIVE:
        if render['status'] in ('blocked', 'failed'):
            return _status('cim_development', f"Production stopped: {render['error'] or render['status']}", tone='error')
        return _status('cim_development', 'The Principal Editor is reviewing the pages')
    if cim.status == 'approved':
        if states['cim']['state'] == 'current':
            return _status('cim_approved', at=cim.approved_at)
        return _status('cim_outdated', states['cim']['reason'])
    if cim.status == 'ready':
        return _status('cim_ready')
    return _status('cim_development', f"Production stopped: {render['error'] or cim.status}", tone='error')


def _interview_status(interview):
    from django.conf import settings

    from interviews.invites import invite_state
    from interviews.services import progress

    if interview is None:
        return _status('interview_missing')
    if interview.status == 'submitted':
        return _status('interview_submitted', at=interview.submitted_at)
    invite = invite_state(interview)
    state = invite['state']
    if state == 'resend_required':
        return _status('resend_required', invite['reason'])
    if state in ('opened', 'in_progress'):
        done, total = progress(interview)
        return _status('client_completing', f'{done} of {total} required answers confirmed', at=interview.invite_opened_at)
    if state == 'failed':
        return _status('interview_not_sent', invite['reason'])
    if state == 'accepted':
        if not settings.EMAIL_DELIVERS:
            return _status('interview_outbox', 'Development outbox — not emailed. Copy the seller link to test.')
        from operations.email import latest_email

        email = latest_email(interview.deal, 'interview_invite')
        return _status('interview_sent', at=email.accepted_at if email else None)
    if state == 'prepared':
        return _status('interview_edited', 'Sending to the client…')
    if interview.status == 'generated':
        return _status('interview_generated')
    return _status('interview_edited')


def deal_status(deal, states=None):
    """{key, label, tone, detail, at}: the furthest state the deal has reached (see the module docstring)."""
    from .financials import current_review
    from .validity import validity

    states = states or validity(deal)
    if deal.stage == 'launched':
        return _status('launched')
    listing = deal.listing_versions.filter(status='approved').order_by('-number').first()
    if listing is not None and states['listing']['state'] == 'current':
        return _status('listing_approved', at=listing.approved_at)
    cim = _cim_status(deal, states)
    if cim is not None:
        return cim
    interview = deal.interviews.order_by('-created_at').first()
    if interview is not None and interview.status == 'submitted' and states['finReview']['state'] == 'current':
        review = current_review(deal)
        return _status('financials_ready', at=review.approved_at if review else None)
    return _interview_status(interview)
