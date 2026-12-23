"""Fathom calls into DealHack (D54). Each broker connects their own Fathom account with their own API key
(Preferences > Connections): a key sees only that broker's calls, so calls stay private to the broker.

- connect: the key is checked (GET /meetings), kept encrypted, and a webhook is created in the broker's Fathom account
  so each new call is sent to DealHack when its transcript and summary are ready (FATHOM_WEBHOOK_BASE_URL is this
  server's public address). Without a public address the scheduled sync still imports new calls.
- receive: the webhook delivery is accepted only with a valid signature from the last 5 minutes.
- sync: the scheduled run (every 10 minutes per broker) and "Import past calls" read recent calls through the API.
- ingest: one CallRecord per call. A call whose external attendee is the seller of one of the broker's deals (same
  email, or same company domain; free-mail domains never match) is filed to that deal as first-call material, which
  feeds the Seller Interview. Other calls wait on the Meetings page; with the broker's "create deal folders
  automatically" switch on, a new seller call becomes a new deal (business type "Other", for the broker to correct).
"""
import base64
import hashlib
import hmac
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from accounts.crypto import decrypt, encrypt

from .models import CallRecord, Deal, FathomConnection, StoredFile

API = 'https://api.fathom.ai/external/v1'
USER_AGENT = 'DealHack/1.0'
SYNC_EVERY = timedelta(minutes=10)
FIRST_SYNC = timedelta(days=30)  # "Import past calls"
MAX_PAGES = 10
SIGNATURE_WINDOW = 300  # seconds
TEAM_LIMIT = 20  # team domains per broker
# Personal and internet-provider mail: a shared domain says nothing about the company.
FREE_MAIL = {'gmail.com', 'googlemail.com', 'yahoo.com', 'ymail.com', 'rocketmail.com', 'yahoo.co.uk', 'hotmail.com',
             'hotmail.co.uk', 'outlook.com', 'live.com', 'msn.com', 'aol.com', 'icloud.com', 'me.com', 'mac.com',
             'proton.me', 'protonmail.com', 'pm.me', 'fastmail.com', 'gmx.com', 'gmx.net', 'mail.com', 'yandex.com',
             'zoho.com', 'comcast.net', 'att.net', 'verizon.net', 'sbcglobal.net', 'cox.net', 'charter.net',
             'bellsouth.net', 'earthlink.net', 'rr.com', 'optonline.net', 'frontier.com', 'btinternet.com',
             'shaw.ca', 'rogers.com', 'sympatico.ca', 'bigpond.com', 'optusnet.com.au', 'web.de', 'orange.fr'}
PREFIX = 'Fathom call: '


class FathomError(Exception):
    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


def _call(key, method, path, params=None, body=None):
    url = f"{getattr(settings, 'FATHOM_API_BASE', API)}{path}"
    if params:
        url += '?' + urllib.parse.urlencode(params, doseq=True)
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={
        'X-Api-Key': key, 'Accept': 'application/json', 'User-Agent': USER_AGENT,
        **({'Content-Type': 'application/json'} if data is not None else {})})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise FathomError('Fathom refused the API key. Copy it again from Fathom (Settings > API Access) and paste '
                              'it here.', status=400) from None
        if exc.code == 429:
            raise FathomError('Fathom is busy (too many requests). Try again in a minute.') from None
        raise FathomError(f'Fathom answered with an error ({exc.code}). Try again in a few minutes.') from None
    except (urllib.error.URLError, OSError):
        raise FathomError('Fathom did not answer. Try again in a few minutes.') from None
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        raise FathomError('Fathom sent an unexpected reply. Try again in a few minutes.') from None


def _webhook_url(connection):
    base = (getattr(settings, 'FATHOM_WEBHOOK_BASE_URL', '') or '').rstrip('/')
    return f'{base}/api/integrations/fathom/{connection.id}' if base.startswith('https://') else ''


def connect(user, key, auto_create=None):
    """Check the key, keep it encrypted and set up the webhook. Raises FathomError."""
    key = (key or '').strip()
    if not key:
        raise FathomError('Paste your Fathom API key.', status=400)
    _call(key, 'GET', '/meetings')
    connection = FathomConnection.objects.filter(user=user).first()
    if connection is not None:
        _remove_webhook(connection)
    else:
        connection = FathomConnection(user=user)
    connection.key_encrypted = encrypt(key)
    # A new key may be another Fathom account: its own window, place and team (review I8)
    connection.sync_state, connection.last_synced_at, connection.team_domains = {}, None, []
    if auto_create is not None:
        connection.auto_create = bool(auto_create)
    connection.webhook_id = connection.webhook_secret_encrypted = connection.last_error = None
    connection.save()
    url = _webhook_url(connection)
    if url:
        try:
            hook = _call(key, 'POST', '/webhooks', body={'destination_url': url, 'triggered_for': ['my_recordings'],
                                                         'include_transcript': True, 'include_summary': True})
            connection.webhook_id = str(hook.get('id') or '')[:100] or None
            connection.webhook_secret_encrypted = encrypt(hook['secret']) if hook.get('secret') else None
        except (FathomError, KeyError) as exc:
            connection.last_error = f'Automatic import was not set up ({exc}); new calls arrive every 10 minutes instead.'[:300]
        connection.save()
    return connection


def _remove_webhook(connection):
    key = decrypt(connection.key_encrypted)
    if connection.webhook_id and key:
        try:
            _call(key, 'DELETE', f'/webhooks/{connection.webhook_id}')
        except FathomError:
            pass  # the key may have been revoked in Fathom; the webhook then fails on its own


def disconnect(user):
    connection = FathomConnection.objects.filter(user=user).first()
    if connection is not None:
        _remove_webhook(connection)
        connection.delete()


def verify(connection, headers, body):
    """True when the delivery carries a valid signature from the last SIGNATURE_WINDOW seconds."""
    secret = decrypt(connection.webhook_secret_encrypted)
    message_id, stamp, signatures = (headers.get('webhook-id') or '', headers.get('webhook-timestamp') or '',
                                     headers.get('webhook-signature') or '')
    if not (secret and message_id and stamp.isdigit() and signatures):
        return False
    if abs(time.time() - int(stamp)) > SIGNATURE_WINDOW:
        return False
    try:
        key = base64.b64decode(secret.removeprefix('whsec_'))
    except ValueError:
        return False
    content = f'{message_id}.{stamp}.'.encode() + body
    expected = base64.b64encode(hmac.new(key, content, hashlib.sha256).digest()).decode()
    return any(hmac.compare_digest(expected, part.split(',', 1)[-1]) for part in signatures.split())


def _when(value):
    return parse_datetime(value) if isinstance(value, str) else None


def _transcript(meeting):
    lines = meeting.get('transcript') or []
    if isinstance(lines, str):
        return lines
    return '\n'.join(f"{(line.get('speaker') or {}).get('display_name') or 'Speaker'}: {line.get('text') or ''}".strip()
                     for line in lines if isinstance(line, dict))


def _summary(meeting):
    summary = meeting.get('default_summary') or {}
    return summary.get('markdown_formatted') if isinstance(summary, dict) else str(summary or '')


SUMMARY_LABELS = ('Meeting Purpose', 'Key Takeaways', 'Topics', 'Next Steps', 'Action Items', 'Purpose', 'Takeaways')
_LABEL_RE = re.compile(r'(?:^|(?<=\s))(?:#+\s*)?(?:' + '|'.join(re.escape(label) for label in SUMMARY_LABELS) +
                       r')\s*:?\s*(?=\[|-\s|\n|$)', re.M)
_LINK_RE = re.compile(r'\[([^\]]*)\]\((?:https?://)?[^)\s]*\)')


def clean_summary(text):
    """A Fathom summary (markdown with section labels, links to moments of the recording and escaped characters) as
    plain sentences, for a deal's description and the first-call material buyers' documents draw on."""
    text = str(text or '').replace('\r', '')
    text = _LABEL_RE.sub('\n', text)
    text = _LINK_RE.sub(lambda m: f'\n{m.group(1)}\n', text)
    text = re.sub(r'https?://\S*fathom\.video\S*', '', text)
    text = re.sub(r'\\([^\w\s])', r'\1', text)  # \#1, \~40%, \$5M
    text = re.sub(r'(?m)^\s*(?:[-*+•]|\d+\.)\s+', '', text)  # list markers
    text = re.sub(r'\s+-\s+(?=\n)', '\n', text)
    text = re.sub(r'(?m)^\s*#+\s*', '', text)  # heading marks; a # inside a sentence (#1) stays
    text = re.sub(r'(?m)\*{1,3}|_{2,}|`+|^\s*>\s*', '', text)
    sentences = []
    for line in text.split('\n'):
        line = ' '.join(line.split()).strip(' -–—')
        if not line or line.rstrip(':') in SUMMARY_LABELS:
            continue
        sentences.append(line if line[-1] in '.!?:;' else line + '.')
    return ' '.join(sentences)


# A folder made from a call takes only the summary's section about the business as its description (D98): the rest
# (why they met, figures, next steps) stays in the call's first-call material, which the interview suggestions read.
_HEADING_RE = re.compile(r'^\s*#{1,6}\s*(.+?)\s*#*\s*$', re.M)
_BUSINESS_RE = re.compile(r'\b(business|company|products?|services?|offerings?|operations|overview|background)\b', re.I)
_NOT_BUSINESS_RE = re.compile(r'financ|sale|next step|action|purpose|takeaway|valuation|terms|pric|deal|summary', re.I)
DESCRIPTION_LIMIT = 1500
CALL_PLACEHOLDER = 'Created from the Fathom call "{title}".'


def business_part(summary):
    """The summary's first section about the business itself, as plain sentences ('' when it has none), cut at a
    whole sentence within DESCRIPTION_LIMIT characters."""
    text = str(summary or '').replace('\r', '')
    headings = list(_HEADING_RE.finditer(text))
    for at, heading in enumerate(headings):
        title = heading.group(1).strip('*_ :')
        if _BUSINESS_RE.search(title) and not _NOT_BUSINESS_RE.search(title):
            body = text[heading.end():headings[at + 1].start() if at + 1 < len(headings) else len(text)]
            kept = ''
            for sentence in re.split(r'(?<=[.!?])\s+', clean_summary(body)):
                if len(kept) + len(sentence) + 1 > DESCRIPTION_LIMIT:
                    break
                kept = f'{kept} {sentence}'.strip()
            if kept:
                return kept
    return ''


def _invitees(meeting):
    return [{'name': (i.get('name') or '')[:200], 'email': (i.get('email') or '').lower()[:254],
             'external': bool(i.get('is_external'))}
            for i in meeting.get('calendar_invitees') or [] if isinstance(i, dict) and i.get('email')]


def externals(record):
    return [i for i in record.invitees if i.get('external')]


def _raw_domain(email):
    return email.rsplit('@', 1)[-1].lower() if '@' in email else ''


def team_domains(user, connection=None):
    """The broker's own email domains (D61): their saved team domains plus their own work domain. People there
    are colleagues, never the seller, even when Fathom marks them external (another brokerage domain)."""
    if connection is None:
        connection = FathomConnection.objects.filter(user=user).first()
    own = _domain(user.email or '')
    return {d for d in [*((connection.team_domains or []) if connection else []), own] if d}


def seller_side(people, team):
    """The outside attendees who are not on one of the broker's team domains."""
    return [p for p in people if p.get('external') and _raw_domain(p.get('email') or '') not in team]


def sellers(record):
    return seller_side(record.invitees, team_domains(record.user))


def one_company(people):
    """A clear seller call: the outside people come from exactly one company domain (free mail aside)."""
    return len({_domain(p['email']) for p in people if _domain(p['email'])}) == 1


def _learn_team(connection, meeting):
    """Keep the broker's own and the Fathom recorder's work domains as team domains."""
    recorder = meeting.get('recorded_by') if isinstance(meeting.get('recorded_by'), dict) else {}
    found = [_domain(connection.user.email or ''),
             _domain(f"x@{recorder.get('email_domain') or _raw_domain(recorder.get('email') or '')}")]
    domains = list(connection.team_domains or [])
    new = [d for d in dict.fromkeys(found) if d and d not in domains]
    if new and len(domains) + len(new) <= TEAM_LIMIT:
        connection.team_domains = domains + new
        connection.save(update_fields=['team_domains', 'updated_at'])


def _domain(email):
    domain = email.rsplit('@', 1)[-1].lower() if '@' in email else ''
    return '' if domain in FREE_MAIL else domain


def _site(deal):
    site = re.sub(r'^[a-z]+://', '', (deal.website or '').strip().lower()).split('/')[0]
    return site[4:] if site.startswith('www.') else site


def match(record):
    """The broker's deal this call is about: the seller's email first, then the company's domain. Colleagues on the
    broker's team domains are left out, so a brokerage domain never files a call."""
    people = sellers(record)
    if not people:
        return None
    deals = Deal.objects.filter(broker=record.user).order_by('-updated_at')
    emails = {p['email'] for p in people}
    for deal in deals:
        if (deal.owner_email or '').lower() in emails:
            return deal
    # The company's own domain is its website: an email domain alone could be an internet provider's.
    domains = {d for d in (_domain(p['email']) for p in people) if d}
    found = [deal for deal in deals if _site(deal) and _site(deal) in domains]
    return found[0] if len(found) == 1 else None  # two deals with one domain: the broker chooses on Meetings


def call_text(record):
    when = timezone.localtime(record.started_at).strftime('%d %b %Y %H:%M') if record.started_at else ''
    people = ', '.join(f"{p['name'] or p['email']} <{p['email']}>" for p in externals(record))
    parts = [f'{record.title} ({when})' if when else record.title, f'With: {people}' if people else '',
             f'Recording: {record.share_url}' if record.share_url else '',
             f'Summary:\n{clean_summary(record.summary)}' if record.summary else '', f'Transcript:\n{record.transcript}' if record.transcript else '']
    return '\n\n'.join(p for p in parts if p)


def _call_files(record, deal):
    """The call's live first-call file on the deal, found by its recording id (titles repeat)."""
    return StoredFile.objects.filter(deal=deal, category='first_call', source_platform='fathom', deleted_at__isnull=True,
                                     provenance__recording=record.recording_id)


def file_to(record, deal, actor=None):
    """File the call to the deal: kept as first-call material (it feeds the Seller Interview)."""
    from operations.models import AuditEvent

    with transaction.atomic():
        record.deal, record.state = deal, CallRecord.State.FILED
        record.save(update_fields=['deal', 'state', 'updated_at'])
        name = f'{PREFIX}{record.title}'[:255]
        if not _call_files(record, deal).exists():  # one file per recording, whatever its title (review I6)
            StoredFile.objects.create(deal=deal, category='first_call', original_name=name, text_content=call_text(record),
                                      uploaded_by=actor or record.user, source_platform='fathom',
                                      provenance={'provider': 'fathom', 'recording': record.recording_id,
                                                  'shareUrl': record.share_url or ''})
        AuditEvent.objects.create(actor=actor, organization=deal.organization, deal=deal, action='fathom.call_filed',
                                  object_type='call', object_id=str(record.id), data={'title': record.title[:200]})


def unfile(record, actor=None):
    """Take the call off its deal ("Remove from deal" or a move): it waits on Meetings again and its first-call file
    leaves that deal (kept, marked deleted)."""
    from operations.models import AuditEvent

    deal = record.deal
    if deal is None:
        return
    with transaction.atomic():
        _call_files(record, deal).update(deleted_at=timezone.now(), updated_at=timezone.now())
        record.deal, record.state = None, CallRecord.State.NEW
        record.save(update_fields=['deal', 'state', 'updated_at'])
        AuditEvent.objects.create(actor=actor, organization=deal.organization, deal=deal, action='fathom.call_unfiled',
                                  object_type='call', object_id=str(record.id), data={'title': record.title[:200]})


def _company(record):
    for person in sellers(record):
        domain = _domain(person['email'])
        if domain:
            return domain.split('.')[0].replace('-', ' ').title()
    return re.sub(r'^(intro(duction)?|call|meeting)\s*[-:–]\s*', '', record.title, flags=re.I).strip()[:200] or record.title


CALL_WORDS = re.compile(r'\b(?:(?:first|intro(?:duction)?|discovery|initial|seller|owner|follow[- ]?up|valuation|'
                        r'kick[- ]?off)\s+)*(?:call|meeting|chat)\d*\b', re.I)


def company_from_title(title):
    """The company a meeting title names (D95): "Oats Overnight First Call" -> "Oats Overnight". Words that only say
    it is a call are left out; the broker corrects the rest on the deal."""
    text = re.sub(r'^\s*(?:call|meeting|chat)\s+with\s+', '', title or '', flags=re.I)
    text = ' '.join(CALL_WORDS.sub(' ', text).split()).strip(' -:–|,')
    return text or (title or '').strip()


def create_deal_from(record, seller=None, company=None):
    """A new deal folder from a seller call (the broker's automatic-folder switch). None when it cannot be made.
    `seller` and `company` come from a booking (D95): the broker named the seller, so no outside attendee is needed."""
    from api.views import deal_code
    from deals.permissions import usable_brands
    from interviews.prefill import schedule
    from interviews.services import generate_initial
    from operations.models import AuditEvent

    brand = usable_brands(record.user).first()
    if seller is None:
        people = sellers(record)
        if not people or not one_company(people):
            return None  # several outside companies (buyers, lenders, partners): the broker chooses on Meetings
        seller = next((p for p in people if _domain(p['email'])), people[0])  # the attendee with a work address
    if brand is None:
        return None
    deal = Deal(organization=brand, broker=record.user, company_name=(company or _company(record))[:200],
                owner_name=(seller['name'] or seller['email'].split('@')[0])[:200], owner_email=seller['email'],
                industry='Other', description=(business_part(record.summary) or CALL_PLACEHOLDER.format(title=record.title)),
                website=_domain(seller['email']))
    for attempt in range(5):
        try:
            with transaction.atomic():
                deal.code = deal_code(brand)
                deal.full_clean()
                deal.save()
                generate_initial(deal)
                AuditEvent.objects.create(actor=None, organization=brand, deal=deal, action='deal.created_from_call',
                                          object_type='deal', object_id=str(deal.id), data={'code': deal.code})
            break
        except IntegrityError:
            import uuid

            deal.id = uuid.uuid4()
            if attempt == 4:
                return None
    file_to(record, deal)
    schedule(deal.interviews.order_by('-created_at').first())
    return deal


def ingest(connection, meeting):
    """The call as a CallRecord, filed to its deal when it matches one. Returns (record, created)."""
    from . import bookings

    try:
        recording = int(meeting.get('recording_id'))
    except (TypeError, ValueError):
        return None, False
    _learn_team(connection, meeting)
    started = _when(meeting.get('recording_start_time') or meeting.get('scheduled_start_time'))
    key = bookings.meeting_key(meeting.get('meeting_url') or '')  # the Zoom/Meet/Teams link ('url' is Fathom's page)
    if (not seller_side(_invitees(meeting), team_domains(connection.user, connection))
            and bookings.booked_by_link(connection.user_id, started, key) is None):
        _note_skipped(connection, meeting, recording, started)
        return None, False  # a team meeting (colleagues only): no seller in it, and not a booked call
    record, created = CallRecord.objects.get_or_create(user=connection.user, recording_id=recording, defaults={
        'title': (meeting.get('title') or meeting.get('meeting_title') or 'Fathom call')[:300],
        'started_at': started,
        'ended_at': _when(meeting.get('recording_end_time') or meeting.get('scheduled_end_time')),
        'invitees': _invitees(meeting), 'summary': _summary(meeting) or None, 'transcript': _transcript(meeting) or None,
        'share_url': (meeting.get('share_url') or meeting.get('url') or '')[:1000] or None})
    if not created:
        changed = []
        for field, value in (('summary', _summary(meeting)), ('transcript', _transcript(meeting))):
            if value and not getattr(record, field):
                setattr(record, field, value)
                changed.append(field)
        if changed:
            record.save(update_fields=changed + ['updated_at'])
            if record.deal_id:  # the copy filed on the deal gets the late summary or transcript too
                _call_files(record, record.deal_id).update(text_content=call_text(record), updated_at=timezone.now())
        return record, False
    booked = bookings.match_call(record, key)  # a call booked on the Meetings page: joined to it, filed to its deal (D71)
    if record.deal_id:
        return record, True
    deal = match(record)
    if deal is None and booked is not None:
        # A booked prospect call (D95): the booked seller's deal, else a new folder when automatic folders are on.
        deal = Deal.objects.filter(broker=record.user, owner_email__iexact=booked.attendee_email) \
            .order_by('-updated_at').first()
        if deal is None and connection.auto_create:
            deal = create_deal_from(record, seller={'name': booked.attendee_name, 'email': booked.attendee_email},
                                    company=company_from_title(booked.title))
        if deal is None:
            return record, True  # it stays on the Meetings page with its booking
    if deal is not None:
        if not record.deal_id:
            file_to(record, deal)
        if booked is not None and booked.deal_id is None:
            booked.deal = deal
            booked.save(update_fields=['deal', 'updated_at'])
    elif connection.auto_create and one_company(sellers(record)):
        create_deal_from(record)
    return record, True


SKIPPED = 'fathom.call_skipped'


def _note_skipped(connection, meeting, recording, started):
    """A recording with nobody but the broker on its calendar invitation (D95): not imported, since it names no
    seller, but kept as a note for the Meetings page, which says why. Team meetings with colleagues are not noted."""
    from operations.models import AuditEvent

    recorder = meeting.get('recorded_by') if isinstance(meeting.get('recorded_by'), dict) else {}
    own = {(connection.user.email or '').lower(), (recorder.get('email') or '').lower()} - {''}
    if any(i['email'] not in own for i in _invitees(meeting)):
        return
    user = str(connection.user_id)
    if AuditEvent.objects.filter(action=SKIPPED, object_id=str(recording), data__user=user).exists():
        return
    AuditEvent.objects.create(actor=None, action=SKIPPED, object_type='call', object_id=str(recording), data={
        'user': user, 'title': (meeting.get('title') or meeting.get('meeting_title') or 'Fathom call')[:200],
        'startedAt': started.isoformat() if started else None})


def skipped_calls(user, days=14):
    """The broker's recent recordings that were not imported (newest first), unless imported since."""
    from operations.models import AuditEvent

    events = AuditEvent.objects.filter(action=SKIPPED, data__user=str(user.id),
                                       created_at__gte=timezone.now() - timedelta(days=days)).order_by('-created_at')[:20]
    imported = {str(r) for r in CallRecord.objects.filter(user=user, recording_id__in=[
        int(e.object_id) for e in events if e.object_id.isdigit()]).values_list('recording_id', flat=True)}
    return [{'recordingId': e.object_id, 'title': e.data.get('title') or 'Fathom call', 'startedAt': e.data.get('startedAt')}
            for e in events if e.object_id not in imported][:10]


def sync(connection, since=None):
    """Import the broker's calls created since `since` (default: the last sync, else FIRST_SYNC). Returns the number
    of new calls. Raises FathomError."""
    key = decrypt(connection.key_encrypted)
    if not key:
        raise FathomError('The Fathom key can no longer be read. Paste it again in Preferences > Connections.', status=400)
    state = {} if since else dict(connection.sync_state or {})
    if state:  # the last run stopped at MAX_PAGES: go on from its cursor, in the same time window
        since, started, cursor = parse_datetime(state['since']), parse_datetime(state['started']), state['cursor']
    else:
        since = since or connection.last_synced_at or (timezone.now() - FIRST_SYNC)
        started, cursor = timezone.now(), None
    imported = 0
    for _ in range(MAX_PAGES):
        params = {'created_after': since.isoformat().replace('+00:00', 'Z'), 'include_transcript': 'true',
                  'include_summary': 'true', 'calendar_invitees_domains_type': 'one_or_more_external'}
        if cursor:
            params['cursor'] = cursor
        try:
            page = _call(key, 'GET', '/meetings', params=params)
        except FathomError:
            if state:  # a saved place that no longer works: start this window again next time (review I8)
                connection.sync_state = {}
                connection.save(update_fields=['sync_state', 'updated_at'])
            raise
        for meeting in page.get('items') or []:
            if isinstance(meeting, dict) and ingest(connection, meeting)[1]:
                imported += 1
        cursor = page.get('next_cursor')
        if not cursor:
            break
    if cursor:  # more calls than MAX_PAGES: keep the place; the window closes only once everything was read
        connection.sync_state = {'since': since.isoformat(), 'started': started.isoformat(), 'cursor': cursor}
        connection.last_error = None
        connection.save(update_fields=['sync_state', 'last_error', 'updated_at'])
        return imported
    connection.last_synced_at, connection.sync_state, connection.last_error = started, {}, None
    connection.save(update_fields=['last_synced_at', 'sync_state', 'last_error', 'updated_at'])
    return imported


def sync_due(now=None):
    """The scheduled sync (dealhack.tasks.run_due): every connection not synced for SYNC_EVERY. Returns
    (imported, errors)."""
    now = now or timezone.now()
    imported, errors = 0, []
    for connection in FathomConnection.objects.select_related('user').filter(user__is_active=True):
        if connection.last_synced_at and connection.last_synced_at > now - SYNC_EVERY:
            continue
        try:
            imported += sync(connection)
        except Exception as exc:  # noqa: BLE001 - one broker's problem never stops the others' sync
            message = str(exc) if isinstance(exc, FathomError) else f'A call could not be imported ({type(exc).__name__}).'
            connection.last_error = message[:300]
            connection.save(update_fields=['last_error', 'updated_at'])
            errors.append(f'fathom {connection.user_id}: {type(exc).__name__}: {exc}')
    return imported, errors
