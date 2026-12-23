"""Step 5: the admin launch package (prototype G1.6.2 `artifactCheck`, `adminPackageCheck`, `launchStates`).

* artifact_check  - every deliverable exists and was produced from the current source version.
* package_check   - every field the administrator needs is present, current and within limits; the admin email is
                    only queued when the package is complete.
* events          - administrative acknowledgement and publication, each bound to the package hash it refers to,
                    so a package prepared again (new inputs) starts without them.
* launch_states   - the 8-row ladder; a prepared package is never reported as a delivered email or a live listing.
* calendar_month  - the brand's email-blast calendar; other brokers' deals show only as "Reserved".
"""
import hashlib
import re
from datetime import date, timedelta

from django.conf import settings
from django.utils import timezone
from django.core.exceptions import ObjectDoesNotExist

from deals.permissions import deal_role, visible_deals
from deals.validity import validity
from interviews.invites import OUTBOX_LABEL
from operations.email import GENERIC_ERROR, friendly_error

from . import admin_form, listing_rules
from .calendar import brand_timezone, brand_today, calendar_for, holidays, primary_slot
from .models import CimVersion, ListingVersion, Slot

RENEWAL_OPTIONS = admin_form.RENEWAL_OPTIONS
EVENT_KINDS = {'admin_ack': 'Administrative acknowledgement', 'published': 'Listing publication confirmed'}


class PackageError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _launch(deal):
    return deal.launches.order_by('-number').first()


def _slot(launch):
    return primary_slot(launch)


def _info(deal):
    listing = deal.listing_versions.filter(status=ListingVersion.Status.APPROVED).first()
    return listing, (getattr(listing, 'info', None) if listing else None)


# ---- artifact registry --------------------------------------------------------------------------

def artifact_check(deal):
    launch = _launch(deal)
    cim = deal.cim_versions.filter(status=CimVersion.Status.APPROVED).first()
    listing, info = _info(deal)
    interview = deal.interviews.order_by('-created_at').first()
    version = interview.versions.order_by('-number').first() if interview else None
    rows = []

    def add(kind, label, ok, problem='', file=None, source='', required=True):
        rows.append({'type': kind, 'label': label, 'ok': bool(ok), 'required': required, 'problem': '' if ok else problem,
                     'fileId': str(file.id) if file else None, 'fileName': file.original_name if file else '',
                     'source': source})

    submitted = interview is not None and interview.status == 'submitted'
    add('interview_docx', 'Seller Interview (Word)', submitted and version,
        'Upstream approval missing: the seller has not submitted the interview' if not submitted else 'Not generated',
        source=f'Interview v{version.number}, rendered on download' if version else '')
    if cim is None:
        for kind, label in (('cim_pptx', 'CIM (PowerPoint)'), ('cim_pdf', 'CIM (PDF)')):
            add(kind, label, False, 'Upstream approval missing: no approved CIM', required=kind == 'cim_pptx')
    else:
        add('cim_pptx', 'CIM (PowerPoint)', cim.pptx_file_id, 'Not generated', cim.pptx_file, f'CIM v{cim.number}')
        add('cim_pdf', 'CIM (PDF)', cim.pdf_file_id, 'Not generated (PDF conversion unavailable on this server)',
            cim.pdf_file, f'CIM v{cim.number}', required=False)
    if info is None:
        add('admin_form', 'Listing Info for Admin (Word)', False, 'Upstream approval missing: listing content not approved')
    else:
        form = info.form_file
        expected = f'_launch{launch.number}' if launch and launch.listing_id else None
        if form is None:
            add('admin_form', 'Listing Info for Admin (Word)', False, 'Not generated')
        elif expected and expected not in (form.original_name or ''):
            add('admin_form', 'Listing Info for Admin (Word)', False,
                f'Out of date: generated before launch #{launch.number} was scheduled; save the launch again', form)
        elif launch and launch.listing_id and launch.listing_id != listing.id:
            add('admin_form', 'Listing Info for Admin (Word)', False,
                f'Out of date: generated from listing v{launch.listing.number}; current is v{listing.number}', form)
        else:
            add('admin_form', 'Listing Info for Admin (Word)', True, file=form, source=f'Listing v{listing.number}')
    missing = [r for r in rows if r['required'] and not r['ok']]
    return {'rows': rows, 'missing': missing, 'complete': bool(rows) and not missing}


# ---- package check ------------------------------------------------------------------------------

def _segments(text):
    return [s.strip() for s in re.split(r'\s*\|\s*', text or '') if s.strip()]


def package_check(deal):
    launch = _launch(deal)
    slot = _slot(launch)
    listing, info = _info(deal)
    state = validity(deal)
    fields = []

    def req(name, ok, message):
        fields.append({'name': name, 'ok': bool(ok), 'message': '' if ok else message})

    req('Financial review current', state['finReview']['state'] == 'current',
        'Financial review is not approved for the current financial version')
    req('CIM approval current', state['cim']['state'] == 'current', 'CIM approval is missing or stale: make the CIM again (REGENERATE CIM) and approve it')
    req('Listing approval current', state['listing']['state'] == 'current', 'Listing content approval is missing or stale')
    channels = (launch.channels if launch and launch.channels else (info.channels if info else []))
    req('Approved channels', channels, 'Publication channels missing')
    req('BBS listing tier', info and info.tier != 'needs_confirmation', 'Tier requires administrative confirmation')
    req('Renewal instruction', launch and launch.renewal_instructions in RENEWAL_OPTIONS, 'Renewal instruction missing')
    req('Email blast date', slot is not None and state['schedule']['state'] == 'current',
        'Launch date not reserved on the calendar' if slot is None else state['schedule']['reason'])
    website, bbs, subtitle = (info.website_title, info.bbs_title, info.bbs_subtitle) if info else ('', '', '')
    for label, value, limit in (('Website title', website, 140), ('BBS title', bbs, 70), ('BBS subtitle', subtitle, 70)):
        req(label, value.strip() and len(value) <= limit,
            f'{label} missing' if not value.strip() else f'{label} {len(value)}/{limit} characters')
    overlap = [s for s in _segments(bbs) if any(s.lower() == x.lower() for x in _segments(subtitle))]
    req('No title/subtitle repetition', not overlap, 'Subtitle repeats: ' + ', '.join(overlap))
    req('Description instructions', info is not None, 'Description placement instructions missing')
    representation = listing_rules.representation(deal)
    req('Representation language', representation.get('brand') and representation.get('specialty'),
        'Brand representation wording is not configured for this business type')
    marketplace = listing.marketplace if listing else ''
    req('Approved Marketplace Content', listing and marketplace.strip() and len(marketplace) <= listing_rules.MARKETPLACE_MAX,
        'Listing content not approved' if not listing else f'Marketplace {len(marketplace):,}/{listing_rules.MARKETPLACE_MAX:,} characters')
    overview = (listing.overview or {}) if listing else {}
    req('Approved Company Overview', listing and all(str(overview.get(k) or '').strip()
                                                    for k, _, required in listing_rules.overview_sections(deal) if required),
        'Approved Company Overview missing')
    artifacts = artifact_check(deal)
    req('Required deliverables (artifact registry)', artifacts['complete'],
        'Deliverables missing or out of date: ' + '; '.join(f"{r['label']} ({r['problem']})" for r in artifacts['missing']))
    missing = [f for f in fields if not f['ok']]
    return {'fields': fields, 'missing': missing, 'complete': not missing, 'artifacts': artifacts,
            'hash': package_hash(deal) if not missing else None}


def package_hash(deal):
    """Fingerprint of what the administrator receives: the form lines, the listing and the reserved slot. Not the stored
    form file: it is rebuilt on every prepare, and an unchanged package keeps its acknowledgement (whether the form is
    up to date is checked by the artifact registry)."""
    launch = _launch(deal)
    slot = _slot(launch)
    listing, info = _info(deal)
    if info is None or launch is None:
        return None
    lines = admin_form.lines(info, launch, slot, listing_rules.representation(deal))
    raw = repr((lines, str(listing.id), str(slot.id) if slot else ''))
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


# ---- administrative events ----------------------------------------------------------------------

def current_events(launch, current_hash):
    return [e for e in (launch.events or []) if current_hash and e.get('packageHash') == current_hash] if launch else []


def record_event(deal, kind, note, user):
    if deal_role(user, deal) not in ('admin', 'owner'):
        raise PackageError('Only an administrator of this brand records package acknowledgement or publication', status=403)
    if kind not in EVENT_KINDS:
        raise PackageError(f'kind must be one of: {", ".join(EVENT_KINDS)}')
    check = package_check(deal)
    launch = _launch(deal)
    if not check['complete'] or state_of_package(deal) != 'current':
        raise PackageError('There is no current, complete admin package to record against', status=409)
    note = str(note or '').strip()
    if kind == 'published' and len(note) < 3:
        raise PackageError('Describe what was confirmed (for example the listing reference and where it was seen)')
    if kind == 'published' and not any(e['kind'] == 'admin_ack' for e in current_events(launch, check['hash'])):
        raise PackageError('Acknowledge the package before recording publication', status=409)
    launch.events = list(launch.events or []) + [{
        'kind': kind, 'note': note[:1000], 'by': user.full_name or user.email, 'at': timezone.now().isoformat(),
        'packageHash': check['hash'], 'launch': launch.number}]
    launch.save(update_fields=['events', 'updated_at'])
    if kind == 'published' and deal.stage != 'launched':
        deal.stage = 'launched'
        deal.save(update_fields=['stage', 'updated_at'])
    return launch


def state_of_package(deal):
    return validity(deal)['package']['state']


# ---- launch states ------------------------------------------------------------------------------

def _accepted_text(email):
    """Provider acceptance as the broker sees it (Step 2's rule: the development outbox never claims an email)."""
    if not settings.EMAIL_DELIVERS:
        return OUTBOX_LABEL
    return f'Accepted by the email provider {timezone.localtime(email.accepted_at):%b %d, %Y %I:%M %p}'


def launch_states(deal, check=None):
    launch = _launch(deal)
    if launch is None:
        return []
    slot = _slot(launch)
    state = validity(deal)
    check = check or package_check(deal)
    current = state['package']['state'] == 'current' and check['complete']
    events = current_events(launch, check['hash'])
    last = {k: next((e for e in reversed(events) if e['kind'] == k), None) for k in EVENT_KINDS}
    email = None
    if current:
        email = deal.emails.filter(kind='admin_listing', dedupe_key__startswith=f'admin-listing:{launch.id}:').order_by('-created_at').first()
    when = f'{slot.period.upper()} on {slot.slot_date:%a %b %d, %Y}' if slot else ''
    rows = [
        ('Calendar proposal', 'done' if slot else 'pending', f'Free slot found: {when}' if slot else 'No slot chosen yet'),
        ('Calendar reservation', 'done' if slot else 'pending', f'Reserved for {when}' if slot else 'Not reserved'),
        # The brand's calendar (Google Sheet) is not written yet: the slot is only in DealHack's own calendar.
        ('Calendar write confirmation', 'stale' if state['schedule']['state'] == 'stale' else 'pending',
         "Saved in DealHack's calendar — the brand's Google Sheet is not connected yet"
         if slot and state['schedule']['state'] == 'current' else (state['schedule']['reason'] or 'Not confirmed')),
        ('Package prepared', 'done' if current else ('stale' if state['package']['state'] == 'stale' else 'pending'),
         'Listing Info for Admin prepared and complete' if current else
         (state['package']['reason'] if state['package']['state'] != 'current' else
          f"Incomplete: {len(check['missing'])} item(s) missing")),
        ('Email prepared', 'done' if email else 'pending',
         f"Queued to {', '.join(email.recipients)}" if email else 'Not prepared'),
        ('Provider acceptance', 'done' if email and email.accepted_at else ('failed' if email and email.status == 'failed' else 'pending'),
         _accepted_text(email) if email and email.accepted_at else
         f'Not sent. {friendly_error(email.error) or GENERIC_ERROR}' if email and email.status == 'failed'
         else 'Not accepted yet'),
        ('Administrative acknowledgement', 'done' if last['admin_ack'] else 'pending',
         f"Recorded by {last['admin_ack']['by']}" + (f": {last['admin_ack']['note']}" if last['admin_ack']['note'] else '')
         if last['admin_ack'] else 'Not acknowledged by an administrator'),
        ('Listing publication confirmed', 'done' if last['published'] else 'pending',
         f"Recorded by {last['published']['by']}: {last['published']['note']}" if last['published'] else 'Not confirmed'),
    ]
    return [{'label': label, 'state': s, 'detail': detail} for label, s, detail in rows]


# ---- calendar and reservation history -----------------------------------------------------------

def calendar_month(organization, user, month):
    """Slots of one brand for 'YYYY-MM'. Deals the user cannot see appear only as 'Reserved'."""
    try:
        first = date.fromisoformat(f'{month}-01') if month else brand_today(organization).replace(day=1)
    except ValueError:
        raise PackageError('month must look like YYYY-MM')
    after = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    from deals.models import Deal

    slots = list(Slot.objects.filter(organization=organization, slot_date__gte=first, slot_date__lt=after)
                 .exclude(status=Slot.Status.RELEASED).select_related('launch__deal'))
    deal_ids = {s.launch.deal_id for s in slots if s.launch_id}
    visible = set(visible_deals(user, Deal.objects.filter(id__in=deal_ids)).values_list('id', flat=True))
    items = []
    for s in slots:
        try:
            deal = s.launch.deal if s.launch_id else None
        except ObjectDoesNotExist:
            deal = None
        shown = deal is not None and deal.id in visible
        items.append({'date': s.slot_date.isoformat(), 'period': s.period.upper(), 'status': s.status,
                      'dealId': str(deal.id) if shown else None,
                      'label': f'{deal.code} {deal.code_name or ""}'.strip() if shown else 'Reserved',
                      'launch': s.launch.number if shown else None, 'extra': s.is_extra})
    free = calendar_for(organization).next_free(organization)
    return {'month': first.strftime('%Y-%m'), 'brand': organization.name, 'slots': items,
            'timezone': str(brand_timezone(organization)), 'today': brand_today(organization).isoformat(),
            'holidays': sorted(d.isoformat() for d in holidays(organization) if first <= d < after),
            'nextFree': {'date': free[0].isoformat(), 'period': free[1].upper()} if free else None}


def reservation_history(deal):
    rows = Slot.objects.filter(launch__deal=deal).select_related('launch').order_by('created_at')
    return [{'_id': str(s.id), 'launch': s.launch.number, 'date': s.slot_date.isoformat(), 'period': s.period.upper(),
             'status': s.status, 'extra': s.is_extra, 'reservedAt': s.created_at.isoformat(), 'changedAt': s.updated_at.isoformat()} for s in rows]
