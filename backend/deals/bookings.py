"""Meeting reservations (D69): the broker books a call with a seller from the Meetings page.

The seller is emailed an invitation with an iCalendar file (RFC 5545, METHOD:REQUEST) that calendar apps add as an
event; changing the time sends the same event again with a higher SEQUENCE, and cancelling sends METHOD:CANCEL.

Every booking is a Fathom meeting (D71, D76): it needs the broker's Fathom connection and the Zoom, Google Meet or
Teams link the broker pasted (Fathom cannot make a call room: it records calls on those services). The broker is sent a
copy of the invitation (the calendar Fathom watches), and when Fathom's recording arrives it is joined to the booking
(same broker, started from 30 minutes before the start to the end, and the seller among the attendees or the call held
on the booking's meeting link, D95) and filed to the booking's deal."""
import re
import uuid
from urllib.parse import unquote, urlsplit
from datetime import timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import MeetingBooking

MIN_MINUTES, MAX_MINUTES = 5, 480
# Meeting services Fathom records (the host, or a host ending in ".<domain>").
FATHOM_HOSTS = ('zoom.us', 'meet.google.com', 'teams.microsoft.com', 'teams.live.com')
EARLY = timedelta(minutes=30)   # a recording may start this long before the booked time
MISSED_AFTER = timedelta(hours=2)  # no recording this long after the end: "not recorded"


class BookingError(ValueError):
    pass


def _escape(text):
    return (str(text or '').replace('\\', '\\\\').replace(';', '\\;').replace(',', '\\,')
            .replace('\r\n', '\n').replace('\n', '\\n'))


def _fold(line):
    """Lines of at most 75 octets; continuation lines start with a space (RFC 5545 3.1)."""
    out, current = [], ''
    for ch in line:
        if len((current + ch).encode()) > (75 if not out else 74):
            out.append(current)
            current = ch
        else:
            current += ch
    out.append(current)
    return '\r\n '.join(out)


def _stamp(value):
    return value.astimezone(ZoneInfo('UTC')).strftime('%Y%m%dT%H%M%SZ')


def ics(booking, organizer, method='REQUEST'):
    name, email = organizer
    description = booking.notes + (f'\n\nJoin: {booking.link}' if booking.link else '')
    lines = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//DealHack//Meetings//EN', 'CALSCALE:GREGORIAN', f'METHOD:{method}',
             'BEGIN:VEVENT', f'UID:{booking.uid}', f'SEQUENCE:{booking.sequence}', f'DTSTAMP:{_stamp(timezone.now())}',
             f'DTSTART:{_stamp(booking.starts_at)}', f'DTEND:{_stamp(booking.ends_at)}', f'SUMMARY:{_escape(booking.title)}',
             f'DESCRIPTION:{_escape(description.strip())}']
    if booking.link:
        lines.append(f'LOCATION:{_escape(booking.link)}')
    lines += [f'ORGANIZER;CN={_escape(name)}:mailto:{email}',
              f'ATTENDEE;CN={_escape(booking.attendee_name or booking.attendee_email)};ROLE=REQ-PARTICIPANT;RSVP=TRUE:mailto:{booking.attendee_email}',
              f'ATTENDEE;CN={_escape(name)};ROLE=CHAIR;PARTSTAT=ACCEPTED:mailto:{email}',
              f"STATUS:{'CANCELLED' if method == 'CANCEL' else 'CONFIRMED'}", 'END:VEVENT', 'END:VCALENDAR']
    return '\r\n'.join(_fold(line) for line in lines) + '\r\n'


def clean(data, booking=None, user=None):
    """The validated fields from the request (a partial update keeps what is not sent). `provider` (D81): a call
    service that creates the meeting (zoom, google, microsoft) needs no link; a pasted link (link) does."""
    from . import callservices

    fields = {}
    provider = booking.provider if booking is not None else (str(data.get('provider') or '').strip() or 'link')
    if booking is not None and 'provider' in data and (str(data.get('provider') or '') or 'link') != booking.provider:
        raise BookingError('The call service of a booked meeting cannot change: cancel it and book again with the other '
                           'service')
    if booking is None:
        if provider not in (*callservices.PROVIDERS, 'link'):
            raise BookingError('Choose the call service: Zoom, Google Meet or Microsoft Teams')
        if provider == 'link' and not callservices.paste_allowed():
            raise BookingError('DealHack makes the meeting itself: choose Zoom, Google Meet or Teams. If none is offered, '
                               'the owner sets one up in Owner > Call services.')
        if provider != 'link' and provider not in callservices.choices(user):
            if provider == 'zoom':
                raise BookingError('Zoom is not set up on this server yet: an administrator adds the company Zoom app. '
                                   'Choose another call service or paste a link.')
            raise BookingError(f'Connect {"Google" if provider == "google" else "Microsoft"} in Preferences to book on '
                               f'{callservices.NAMES[provider]}, or choose another call service.')
        fields['provider'] = provider
    if booking is None or 'title' in data:
        title = ' '.join(str(data.get('title') or '').split())[:200]
        if not title:
            raise BookingError('Give the meeting a title')
        fields['title'] = title
    if booking is None or 'attendeeEmail' in data:
        email = str(data.get('attendeeEmail') or '').strip().lower()
        try:
            validate_email(email)
        except ValidationError:
            raise BookingError("Enter the seller's email address")
        fields['attendee_email'] = email
    if provider == 'link' and (booking is None or 'link' in data):
        link = str(data.get('link') or '').strip()
        if not fathom_link(link):
            raise BookingError('Paste the Zoom, Google Meet or Teams link of the call: Fathom records only those')
        fields['link'] = link[:1000]
    if 'attendeeName' in data:
        fields['attendee_name'] = ' '.join(str(data.get('attendeeName') or '').split())[:200]
    if 'notes' in data:
        fields['notes'] = str(data.get('notes') or '').strip()[:4000]
    if booking is None or 'startsAt' in data or 'minutes' in data:
        start = parse_datetime(str(data.get('startsAt') or '')) if 'startsAt' in data or booking is None else booking.starts_at
        if start is None or timezone.is_naive(start):
            raise BookingError('Choose the date and time')
        try:
            minutes = int(data['minutes']) if 'minutes' in data else int((booking.ends_at - booking.starts_at).total_seconds() // 60)
        except (TypeError, ValueError):
            raise BookingError('The length must be a number of minutes')
        if not MIN_MINUTES <= minutes <= MAX_MINUTES:
            raise BookingError(f'The length must be {MIN_MINUTES} to {MAX_MINUTES} minutes')
        fields['starts_at'], fields['ends_at'] = start, start + timedelta(minutes=minutes)
    return fields


def fathom_link(link):
    """True for an https link on a meeting service Fathom records."""
    if not re.match(r'^https://\S+$', link or ''):
        return False
    host = (urlsplit(link).hostname or '').lower()
    return any(host == h or host.endswith('.' + h) for h in FATHOM_HOSTS)


def meeting_key(link):
    """The meeting a call link opens (D95): the Zoom meeting number, the Google Meet code or the Teams meeting path;
    '' when the link names none. Fathom gives the link a call was held on, so a booked call is known by it even when
    the seller is missing from the calendar event Fathom recorded from."""
    try:
        parts = urlsplit(str(link or '').strip())
    except ValueError:
        return ''
    host, path = (parts.hostname or '').lower(), unquote(parts.path or '')
    if host == 'zoom.us' or host.endswith('.zoom.us'):
        found = re.search(r'/(?:j|w|s|wc/join|wc)/(\d{9,12})(?:/|$)', path)
        return f'zoom:{found[1]}' if found else ''
    if host == 'meet.google.com':
        found = re.match(r'^/([a-z]{3}-[a-z]{4}-[a-z]{3})(?:/|$)', path.lower())
        return f'meet:{found[1]}' if found else ''
    if host in ('teams.microsoft.com', 'teams.live.com'):
        path = path.rstrip('/')
        return f'teams:{path.lower()}' if path.count('/') >= 2 else ''
    return ''


def _brand(booking):
    if booking.deal_id:
        return booking.deal.organization.name
    membership = booking.user.memberships.filter(is_active=True).select_related('organization').first()
    return membership.organization.name if membership else 'DealHack'


def _when(booking):
    try:
        zone = ZoneInfo(booking.user.timezone or 'UTC')
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo('UTC')
    start, end = booking.starts_at.astimezone(zone), booking.ends_at.astimezone(zone)
    return f"{start:%A, %d %B %Y, %H:%M}–{end:%H:%M} ({zone.key})"


def organizer(booking):
    return (booking.user.full_name or booking.user.email, booking.user.email)


def send(booking, method='REQUEST'):
    """Email the seller the invitation (REQUEST: new or changed) or the cancellation (CANCEL), and the broker the same
    calendar file, so the call is on (or leaves) the calendar Fathom records from."""
    from operations.email import queue_email

    who = organizer(booking)
    kind = 'meeting_cancel' if method == 'CANCEL' else 'meeting_invite'
    what = 'Cancelled' if method == 'CANCEL' else ('Updated' if booking.sequence else 'Invitation')
    context = {'brand': _brand(booking), 'name': booking.attendee_name, 'title': booking.title, 'when': _when(booking),
               'link': booking.link, 'notes': booking.notes, 'broker': who[0], 'broker_email': who[1],
               'updated': bool(booking.sequence), 'seller': booking.attendee_name or booking.attendee_email}
    inline = [('invite.ics', f'text/calendar; method={method}; charset=utf-8', ics(booking, who, method).encode())]
    queue_email(kind=kind, deal=booking.deal, to=[booking.attendee_email], subject=f'{what}: {booking.title}',
                template=kind, dedupe_key=f'booking:{booking.uid}:{booking.sequence}:{method}', context=context,
                inline=inline)
    queue_email(kind='meeting_copy', deal=booking.deal, to=[who[1]], subject=f'{what} (your copy): {booking.title}',
                template=kind, dedupe_key=f'booking:{booking.uid}:{booking.sequence}:{method}:copy',
                context={**context, 'copy': True, 'name': who[0]}, inline=inline)
    booking.invited_at = timezone.now()
    booking.save(update_fields=['invited_at', 'updated_at'])


def create(user, deal, data):
    """Book the meeting. With a call service the meeting is made there first (its join link goes in the booking);
    when that fails nothing is saved. Google Calendar and Outlook invite the seller themselves, also for a Zoom meeting
    when the broker's Google or Outlook calendar is connected (D108); otherwise DealHack emails the invitation."""
    from . import callservices
    from .models import FathomConnection

    if not FathomConnection.objects.filter(user=user).exists():
        raise BookingError('Connect Fathom in Preferences before booking a meeting: Fathom records every booked call')
    fields = clean(data, user=user)
    booking = MeetingBooking(user=user, deal=deal, uid=f'{uuid.uuid4()}@dealhack', **fields)
    if booking.provider != 'link':
        try:
            booking.link, booking.external_id = callservices.create_meeting(user, booking.provider, booking)
        except callservices.ServiceError as exc:
            raise BookingError(str(exc))
        if not booking.link:
            raise BookingError(f'{callservices.NAMES[booking.provider]} made the meeting but gave no join link. Try again.')
    booking.calendar_error = ''
    calendar = callservices.calendar_for(user) if booking.provider == 'zoom' else ''
    if calendar:  # D108: the Zoom meeting goes on the broker's own calendar, which invites the seller
        try:
            booking.calendar_event_id = callservices.create_event(booking, calendar)
        except callservices.ServiceError as exc:  # the Zoom meeting is kept; DealHack emails the invitation instead
            booking.calendar, booking.calendar_event_id = '', ''
            booking.calendar_error = str(exc)
    booking.save()
    if booking.provider in callservices.INVITERS or booking.calendar:
        booking.invited_at = timezone.now()
        booking.save(update_fields=['invited_at', 'updated_at'])
    elif data.get('sendInvite', True):
        send(booking)
    match_booking(booking)
    return booking


def update(booking, data):
    from . import callservices

    fields = clean(data, booking)
    timing = any(k in fields for k in ('starts_at', 'ends_at', 'link', 'title'))
    for key, value in fields.items():
        setattr(booking, key, value)
    if timing:
        booking.sequence += 1
    if booking.provider != 'link' and (timing or 'notes' in fields or 'attendee_name' in fields):
        try:
            callservices.update_meeting(booking)
            callservices.update_event(booking)
        except callservices.ServiceError as exc:
            raise BookingError(str(exc))
    booking.save()
    if booking.provider in callservices.INVITERS or booking.calendar:
        pass  # Google Calendar or Outlook sent the change to the seller
    elif booking.invited_at and (timing or data.get('sendInvite')):
        send(booking)
    if timing:
        match_booking(booking)
    return booking


def cancel(booking):
    from . import callservices

    if booking.provider != 'link':
        try:
            callservices.cancel_meeting(booking)
            callservices.cancel_event(booking)
        except callservices.ServiceError as exc:
            raise BookingError(str(exc))
    booking.status = 'cancelled'
    booking.sequence += 1
    booking.save(update_fields=['status', 'sequence', 'updated_at'])
    if booking.invited_at and booking.provider not in callservices.INVITERS and not booking.calendar:
        send(booking, 'CANCEL')
    return booking


# ---- the booking and Fathom's recording of it (D71) ---------------------------------------------------------

def _emails(record):
    return {str(i.get('email') or '').lower() for i in record.invitees or []}


def _fits(booking, record, key=''):
    """The recording started in the booking's time (from EARLY before its start to its end) and either has the
    booked seller among its attendees or was held on the booking's meeting link (D95)."""
    return (record.started_at is not None and booking.starts_at - EARLY <= record.started_at <= booking.ends_at
            and (booking.attendee_email.lower() in _emails(record) or bool(key and meeting_key(booking.link) == key)))


def _file(booking, record):
    booking.call = record
    booking.save(update_fields=['call', 'updated_at'])
    if booking.deal_id and not record.deal_id:
        from . import fathom

        fathom.file_to(record, booking.deal)


def _open(user_id, started_at):
    return MeetingBooking.objects.filter(user_id=user_id, status='scheduled', call__isnull=True,
                                         starts_at__lte=started_at + EARLY, ends_at__gte=started_at)


def booked_by_link(user_id, started_at, key):
    """An open booking of the broker held on this meeting link at this time, or None (no booking is joined)."""
    if not key or started_at is None:
        return None
    return next((b for b in _open(user_id, started_at) if meeting_key(b.link) == key), None)


def match_call(record, key=''):
    """A new recording: the broker's scheduled booking it belongs to (the closest start), joined to it. None if none.
    `key` is the meeting_key of the link Fathom says the call was held on."""
    if record.started_at is None:
        return None
    candidates = [b for b in _open(record.user_id, record.started_at).select_related('deal') if _fits(b, record, key)]
    if not candidates:
        return None
    booking = min(candidates, key=lambda b: abs((b.starts_at - record.started_at).total_seconds()))
    _file(booking, record)
    return booking


def match_booking(booking):
    """A booking saved after its call was imported: join the closest recording not joined to another booking."""
    from .models import CallRecord

    if booking.call_id or booking.status != 'scheduled':
        return None
    records = [r for r in CallRecord.objects.filter(
        user_id=booking.user_id, booking__isnull=True, started_at__gte=booking.starts_at - EARLY,
        started_at__lte=booking.ends_at).exclude(state=CallRecord.State.DISMISSED) if _fits(booking, r)]
    if not records:
        return None
    record = min(records, key=lambda r: abs((r.started_at - booking.starts_at).total_seconds()))
    _file(booking, record)
    return record


def recording_state(booking, now=None):
    """recorded (Fathom's recording joined), missed (ended over two hours ago, no recording) or waiting."""
    if booking.call_id:
        return 'recorded'
    return 'missed' if (now or timezone.now()) > booking.ends_at + MISSED_AFTER else 'waiting'


def _latest(booking, kind):
    """The newest outbox row of the booking's current invitation (or cancellation) of this kind, retries included."""
    from operations.models import EmailMessage

    method = 'CANCEL' if booking.status == 'cancelled' else 'REQUEST'
    key = f'booking:{booking.uid}:{booking.sequence}:{method}'
    rows = EmailMessage.objects.filter(kind=kind, dedupe_key__startswith=key).order_by('-created_at')
    return next((m for m in rows if m.dedupe_key == key or m.dedupe_key.startswith(key + ':retry:')
                 or (kind == 'meeting_copy' and m.dedupe_key.startswith(key + ':copy'))), None)


def invite_state(booking):
    """Whether the seller's invitation went out: {'status': queued | accepted | delivered | failed, 'error': plain words};
    for a meeting Google Calendar or Outlook made, {'status': 'sent', 'by': that service} (it invites the seller)."""
    from operations.email import friendly_error

    from .callservices import INVITERS

    if booking.provider in INVITERS or booking.calendar in INVITERS:
        return {'status': 'sent', 'error': '', 'by': INVITERS[booking.calendar or booking.provider]}
    kind = 'meeting_cancel' if booking.status == 'cancelled' else 'meeting_invite'
    message = _latest(booking, kind)
    if message is None:
        return None
    return {'status': message.status, 'error': friendly_error(message.error) if message.status == 'failed' else ''}


def resend_failed(booking):
    """Send the failed invitation (and the broker's failed copy) again; the number of emails sent again."""
    from operations.email import resend

    kind = 'meeting_cancel' if booking.status == 'cancelled' else 'meeting_invite'
    failed = [m for m in (_latest(booking, kind), _latest(booking, 'meeting_copy')) if m and m.status == 'failed']
    for message in failed:
        resend(message)
    return len(failed)


def serialize(booking):
    from .callservices import NAMES

    deal = booking.deal
    call = booking.call if booking.call_id else None
    return {'recording': recording_state(booking), 'invite': invite_state(booking),
            'call': {'_id': str(call.id), 'title': call.title, 'shareUrl': call.share_url or '', 'summary': (call.summary or '')[:4000],
                     'startedAt': call.started_at.isoformat() if call.started_at else None} if call else None,
            '_id': str(booking.id), 'title': booking.title, 'attendeeName': booking.attendee_name,
            'attendeeEmail': booking.attendee_email, 'startsAt': booking.starts_at.isoformat(), 'endsAt': booking.ends_at.isoformat(),
            'link': booking.link, 'notes': booking.notes, 'status': booking.status, 'invited': bool(booking.invited_at),
            'provider': booking.provider, 'providerName': NAMES.get(booking.provider, ''), 'calendar': booking.calendar,
            'deal': {'_id': str(deal.id), 'code': deal.code, 'company': deal.company_name} if deal else None}
