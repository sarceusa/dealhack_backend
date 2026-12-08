"""Step 4-6: listing drafts and approval, the admin package and launch slot, relaunches, 24-hour reminders."""
import hashlib
from datetime import date, timedelta

from django.db import transaction
from django.utils import timezone

from deals.storage import store_bytes
from deals.validity import tier_inputs_hash, validity
from interviews.invites import deal_url
from operations.email import queue_email

from . import admin_form, listing_rules
from . import relaunch as relaunch_rules
from .calendar import SlotTaken, brand_today, calendar_for, holidays
from .models import CimVersion, Launch, ListingInfo, ListingVersion, Slot

CHANNELS = ['Website', 'Facebook', 'Instagram', 'BizBuySell', 'Email blast']
DEFAULT_CHANNELS = ['Website', 'Facebook', 'Instagram', 'BizBuySell']
DOCX_MIME = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
TITLE_KEYS = ('websiteTitle', 'bbsTitle', 'bbsSubtitle')
REMINDER_AFTER = timedelta(hours=24)
MAX_EXTRA_BLASTS = 3


class ListingError(ValueError):
    def __init__(self, message, status=400, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


def approved_cim(deal):
    return deal.cim_versions.filter(status=CimVersion.Status.APPROVED).first()


def approved_listing(deal):
    return deal.listing_versions.filter(status=ListingVersion.Status.APPROVED).first()


def latest_launch(deal):
    return deal.launches.order_by('-number').first()


def payload(listing):
    """Listing version -> the client's shape (titles are kept inside overview['_titles'] until approval)."""
    overview = dict(listing.overview or {})
    titles = overview.pop('_titles', {})
    return {'marketplace': listing.marketplace, 'overview': {k: overview.get(k, '') for k in listing_rules.OVERVIEW_KEYS},
            **{k: titles.get(k, '') for k in TITLE_KEYS}}


def clean(data):
    if not isinstance(data, dict):
        raise ListingError('Expected a JSON object')
    overview = data.get('overview') or {}
    if not isinstance(overview, dict):
        raise ListingError('overview must be an object')
    values = {
        'marketplace': str(data.get('marketplace') or '').replace('\r\n', '\n').strip()[:20000],
        'overview': {k: str(overview.get(k) or '').strip()[:8000] for k in listing_rules.OVERVIEW_KEYS},
        **{k: ' '.join(str(data.get(k) or '').split())[:300] for k in TITLE_KEYS},
    }
    if not values['bbsTitle'] and values['websiteTitle']:
        values['bbsTitle'] = listing_rules.derive_bbs_title(values['websiteTitle'])
    return values


def previous_launch_values(deal):
    """For a relaunch: the listing content the previous launch went out with (None for a first launch)."""
    launch = latest_launch(deal)
    if launch is None or launch.number == 0:
        return None
    prior = deal.launches.filter(number__lt=launch.number, listing__isnull=False).order_by('-number').first()
    return payload(prior.listing) if prior else None


def full_check(deal, values):
    """Format, anonymity and title rules plus the relaunch re-wording and figure checks."""
    return listing_rules.check(deal, values) + listing_rules.relaunch_issues(
        values, previous_launch_values(deal), listing_rules.fact_figures(deal))


def relaunch_compare(deal, values):
    previous = previous_launch_values(deal)
    if previous is None:
        return None
    return {'launch': latest_launch(deal).number, **listing_rules.editorial_compare(previous, values, listing_rules.fact_figures(deal))}


def require_current_cim(deal):
    cim = approved_cim(deal)
    if cim is None:
        raise ListingError('Approve the CIM before preparing listing content', status=409)
    launch = latest_launch(deal)
    if relaunch_rules.affects_cim(launch) and cim.approved_at < launch.created_at:
        raise ListingError('This relaunch changed what the CIM describes: review and approve the CIM again first', status=409)
    state = validity(deal)['cim']
    if state['state'] != 'current':
        raise ListingError(f"The approved CIM is out of date. {state['reason']}", status=409)
    return cim


@transaction.atomic
def save_draft(deal, data, user):
    cim = require_current_cim(deal)
    values = clean(data)
    issues = full_check(deal, values)
    status = ListingVersion.Status.DRAFT if listing_rules.blocking(issues) else ListingVersion.Status.READY
    stored_overview = {**values['overview'], '_titles': {k: values[k] for k in TITLE_KEYS}}
    latest = deal.listing_versions.select_for_update().order_by('-number').first()
    if latest and latest.status in (ListingVersion.Status.DRAFT, ListingVersion.Status.READY):
        latest.cim, latest.marketplace, latest.overview, latest.status = cim, values['marketplace'], stored_overview, status
        latest.save()
        listing = latest
    else:
        listing = ListingVersion.objects.create(deal=deal, number=(latest.number + 1) if latest else 1, cim=cim,
                                                status=status, marketplace=values['marketplace'], overview=stored_overview)
    if deal.stage in ('intake', 'interview', 'cim'):
        deal.stage = 'listing'
        deal.save(update_fields=['stage', 'updated_at'])
    return listing, issues


def _store_form(deal, info, launch=None, slot=None, user=None):
    content = admin_form.build(deal, info, launch, slot, listing_rules.representation(deal))
    suffix = f'_launch{launch.number}' if launch else ''
    stored = store_bytes(deal, content, f'{deal.code}_Listing_Info_for_Admin{suffix}.docx', 'admin_form', DOCX_MIME, user)
    info.form_file = stored
    info.save(update_fields=['form_file', 'updated_at'])
    return stored


@transaction.atomic
def approve(deal, user):
    cim = require_current_cim(deal)
    listing = deal.listing_versions.select_for_update().order_by('-number').first()
    if listing is None or listing.status not in (ListingVersion.Status.DRAFT, ListingVersion.Status.READY):
        raise ListingError('Save a listing draft before approving', status=409)
    values = payload(listing)
    problems = listing_rules.blocking(full_check(deal, values))
    if problems:
        raise ListingError('Resolve before approval: ' + ' · '.join(problems), status=409, issues=problems)
    deal.listing_versions.filter(status=ListingVersion.Status.APPROVED).update(status=ListingVersion.Status.SUPERSEDED)
    listing.cim = cim
    listing.status = ListingVersion.Status.APPROVED
    listing.approved_by, listing.approved_at = user, timezone.now()
    listing.save()
    tier, reason = listing_rules.tier(deal)
    launch = latest_launch(deal)
    info = ListingInfo.objects.create(
        listing=listing, website_title=values['websiteTitle'], bbs_title=values['bbsTitle'],
        bbs_subtitle=values['bbsSubtitle'], tier=tier, tier_reason=reason,
        representation_line=listing_rules.representation(deal)['line'],
        channels=(launch.channels if launch and launch.channels else DEFAULT_CHANNELS))
    _store_form(deal, info, user=user)
    deal.stage = 'admin'
    deal.save(update_fields=['stage', 'updated_at'])
    return listing


# ---- launch ------------------------------------------------------------------------------------

def _parse_blast(data, organization):
    """(day, period) from {blastDate, blastPeriod}: a business day, not a brand holiday, not in the past (brand time)."""
    if not isinstance(data, dict):
        raise ListingError('Expected a JSON object')
    try:
        day = date.fromisoformat(str(data.get('blastDate') or ''))
    except ValueError:
        raise ListingError('Choose the email blast date')
    if day.weekday() >= 5:
        raise ListingError('Email blasts go out on business days; choose Monday to Friday')
    if day in holidays(organization):
        raise ListingError(f'{day:%a %b %d, %Y} is a {organization.name} holiday; choose another business day')
    if day < brand_today(organization):
        raise ListingError('The email blast date is in the past')
    period = str(data.get('blastPeriod') or 'AM').lower()
    if period not in ('am', 'pm'):
        raise ListingError('blastPeriod must be AM or PM')
    return day, period


def _parse_launch(data, organization):
    day, period = _parse_blast(data, organization)
    channels = data.get('channels', DEFAULT_CHANNELS)
    if not isinstance(channels, list) or any(c not in CHANNELS for c in channels):
        raise ListingError(f'channels must be chosen from: {", ".join(CHANNELS)}')
    renewal = str(data.get('renewalInstructions') or '').strip() or admin_form.DEFAULT_RENEWAL
    if renewal not in admin_form.RENEWAL_OPTIONS:
        raise ListingError('Choose the renewal instruction from the list: ' + ' / '.join(admin_form.RENEWAL_OPTIONS))
    return day, period, [c for c in CHANNELS if c in channels], renewal


def admin_recipients(organization):
    configured = (organization.email_recipients or {}).get('admin') or []
    return [configured] if isinstance(configured, str) else list(configured)


@transaction.atomic
def save_launch(deal, data, user):
    listing = approved_listing(deal)
    if listing is None:
        raise ListingError('Approve the listing content before scheduling the launch', status=409)
    day, period, channels, renewal = _parse_launch(data, deal.organization)
    state = validity(deal)['listing']
    if state['state'] == 'stale':
        raise ListingError(f"The approved listing content is out of date. {state['reason']}", status=409)
    launch = latest_launch(deal)
    if launch is None:
        launch = Launch.objects.create(deal=deal, number=0)
    elif launch.number > 0 and listing.approved_at < launch.created_at:
        raise ListingError('Approve the refreshed listing content for this relaunch first', status=409)
    if listing.info.tier != 'diamond':
        renewal = admin_form.DEFAULT_RENEWAL
    launch.listing, launch.cim = listing, listing.cim
    launch.channels, launch.renewal_instructions = channels, renewal
    launch.save()
    try:
        slot = calendar_for(deal.organization).reserve(deal.organization, launch, day, period)
    except SlotTaken as exc:
        suggestion = {'blastDate': exc.suggestion[0].isoformat(), 'blastPeriod': exc.suggestion[1].upper()} if exc.suggestion else None
        raise ListingError(str(exc), status=409, suggestion=suggestion)

    info = listing.info
    info.channels = channels
    info.save(update_fields=['channels', 'updated_at'])
    form, email, check = _prepare(deal, launch, slot, info, user, 'schedule')
    if deal.stage != 'launched':
        deal.stage = 'admin'
        deal.save(update_fields=['stage', 'updated_at'])
    return launch, slot, form, email, check


def _prepare(deal, launch, slot, info, user, trigger):
    """Build the Listing Info for Admin form, check the package, email the administrator when it is complete
    (deduplicated on the form content) and append the attempt to the launch's package history."""
    from .package import package_check

    form = _store_form(deal, info, launch, slot, user)
    form_lines = admin_form.lines(info, launch, slot, listing_rules.representation(deal))
    recipients = admin_recipients(deal.organization)
    check = package_check(deal)
    email = None
    if recipients and check['complete']:
        fingerprint = hashlib.sha256(repr(form_lines).encode()).hexdigest()[:12]
        email, _ = queue_email(
            kind='admin_listing', deal=deal, to=recipients, cc=[deal.broker.email],
            subject=f'Listing Info for Admin: {deal.code_name or deal.code}' + (' (Relaunch)' if launch.number else ''),
            template='admin_listing', dedupe_key=f'admin-listing:{launch.id}:{fingerprint}',
            context={'brand': deal.organization.name, 'lines': form_lines, 'deal_code': deal.code,
                     'link': deal_url(deal), 'relaunch': launch.number > 0})
    launch.packages = list(launch.packages or []) + [{
        'at': timezone.now().isoformat(), 'by': (user.full_name or user.email) if user else 'system', 'trigger': trigger,
        'hash': check['hash'], 'complete': check['complete'], 'missing': [m['message'] for m in check['missing']],
        'emailedTo': list(email.recipients) if email else [], 'formFileId': str(form.id)}]
    launch.save(update_fields=['packages', 'updated_at'])
    return form, email, check


@transaction.atomic
def prepare_package(deal, user):
    """Explicit "Prepare package": rebuild the admin form and send it again if complete, without changing the slot."""
    launch = latest_launch(deal)
    listing = approved_listing(deal)
    slot = _main_slot(launch)
    if launch is None or listing is None or slot is None:
        raise ListingError('Schedule the launch (approved listing and a reserved blast slot) before preparing the package', status=409)
    if launch.listing_id != listing.id:
        raise ListingError('The approved listing changed: save the launch schedule again first', status=409)
    return _prepare(deal, launch, slot, listing.info, user, 'manual')


def _main_slot(launch):
    from .calendar import primary_slot

    return primary_slot(launch)


@transaction.atomic
def add_blast(deal, data, user):
    """Reserve an additional email blast date for the current launch."""
    launch = latest_launch(deal)
    main = _main_slot(launch)
    if main is None:
        raise ListingError('Schedule the main email blast first', status=409)
    day, period = _parse_blast(data, deal.organization)
    if launch.slots.exclude(status=Slot.Status.RELEASED).filter(is_extra=True).count() >= MAX_EXTRA_BLASTS:
        raise ListingError(f'At most {MAX_EXTRA_BLASTS} extra blast dates per launch', status=409)
    try:
        return calendar_for(deal.organization).reserve_extra(deal.organization, launch, day, period)
    except SlotTaken as exc:
        suggestion = {'blastDate': exc.suggestion[0].isoformat(), 'blastPeriod': exc.suggestion[1].upper()} if exc.suggestion else None
        raise ListingError(str(exc), status=409, suggestion=suggestion)


def remove_blast(deal, slot_id):
    launch = latest_launch(deal)
    slot = launch.slots.filter(id=slot_id, is_extra=True).exclude(status=Slot.Status.RELEASED).first() if launch else None
    if slot is None:
        raise ListingError('Extra blast date not found (the main blast is changed in the schedule form)', status=404)
    slot.status = Slot.Status.RELEASED
    slot.save(update_fields=['status', 'updated_at'])
    return slot


# ---- listing versions ----------------------------------------------------------------------------

def version_rows(deal):
    return [{'number': v.number, 'status': v.status, 'createdAt': v.created_at.isoformat(),
             'approvedAt': v.approved_at.isoformat() if v.approved_at else None,
             'approvedBy': (v.approved_by.full_name or v.approved_by.email) if v.approved_by else None,
             'websiteTitle': payload(v)['websiteTitle'], 'characters': len(v.marketplace or '')}
            for v in deal.listing_versions.select_related('approved_by').order_by('-number')]


def version_detail(deal, number):
    listing = deal.listing_versions.filter(number=number).first()
    if listing is None:
        raise ListingError('Listing version not found', status=404)
    return {'number': listing.number, 'status': listing.status, **payload(listing),
            'approvedAt': listing.approved_at.isoformat() if listing.approved_at else None}


@transaction.atomic
def reopen(deal, user):
    """Start a new draft from the approved listing. The approved version stays current until the new one is approved."""
    require_current_cim(deal)
    latest = deal.listing_versions.select_for_update().order_by('-number').first()
    if latest is None or latest.status != ListingVersion.Status.APPROVED:
        raise ListingError('Only an approved listing can be reopened; the latest version is still a draft', status=409)
    values = payload(latest)
    issues = full_check(deal, values)
    return ListingVersion.objects.create(
        deal=deal, number=latest.number + 1, cim=approved_cim(deal), marketplace=latest.marketplace,
        overview=dict(latest.overview or {}),
        status=ListingVersion.Status.DRAFT if listing_rules.blocking(issues) else ListingVersion.Status.READY)


@transaction.atomic
def relaunch(deal, data, user):
    """Apply a validated relaunch plan (see collateral/relaunch.py) in one transaction."""
    if not isinstance(data, dict):
        raise ListingError('Expected a JSON object')
    previous = latest_launch(deal)
    if previous is None or not previous.slots.exclude(status=Slot.Status.RELEASED).exists():
        raise ListingError('Only a launched deal can be relaunched; schedule the first launch in step 5', status=409)
    result = relaunch_rules.plan(data)
    if not result['ok']:
        raise ListingError(' · '.join(result['errors']), errors=result['errors'])
    effects = result['effects']
    now = timezone.now().isoformat()
    launch = Launch.objects.create(
        deal=deal, number=previous.number + 1, has_material_changes=result['material'],
        change_notes=result['notes'] or None, cim=approved_cim(deal), channels=previous.channels,
        renewal_instructions=previous.renewal_instructions, areas=result['areas'], new_asking_price=result['price'],
        reopen=[{**item, 'status': 'open', 'openedAt': now, 'by': None, 'at': None} for item in effects['reopen']])
    if result['price'] is not None:
        deal.asking_price, deal.price_type = result['price'], 'fixed'
    if effects['revokeCim']:
        deal.cim_versions.filter(status=CimVersion.Status.APPROVED).update(status=CimVersion.Status.WITHDRAWN)
    if effects['financialReReview']:
        from deals import financials
        financials.reopen_for_review(deal, user)
    deal.stage = 'cim' if effects['revokeCim'] else 'listing'
    deal.save()
    return launch, result


def confirm_reopened(deal, area, user):
    """The broker confirms that answers reopened by the latest relaunch were updated."""
    launch = latest_launch(deal)
    items = list(launch.reopen or []) if launch else []
    item = next((i for i in items if i.get('area') == area), None)
    if item is None:
        raise ListingError('That area was not reopened by the latest relaunch', status=404)
    if item.get('status') == 'confirmed':
        raise ListingError('Already confirmed', status=409)
    item.update(status='confirmed', by=user.email, at=timezone.now().isoformat())
    launch.reopen = items
    launch.save(update_fields=['reopen', 'updated_at'])
    return launch


# ---- administrative tier override -----------------------------------------------------------------

@transaction.atomic
def override_tier(deal, data, user):
    """Admin sets the BBS tier by hand, with a reason and an uploaded document as evidence.

    The override is bound to the tier inputs (price type, asking price, verified SDE) it was made against;
    when they change, the validity model reports the schedule as stale until the tier is confirmed again.
    Sending {"tierOverride": null} clears it and restores the computed tier.
    """
    if not isinstance(data, dict):
        raise ListingError('Expected a JSON object')
    listing = approved_listing(deal)
    info = getattr(listing, 'info', None) if listing else None
    if info is None:
        raise ListingError('Approve the listing content before setting the tier', status=409)
    choice = data.get('tierOverride')
    if not choice:
        info.tier, info.tier_reason = listing_rules.tier(deal)
        info.tier_override = info.override_reason = info.override_evidence = None
        info.override_by = info.override_at = info.override_inputs_hash = None
        info.save()
        return info
    if choice not in (ListingInfo.Tier.SHOWCASE, ListingInfo.Tier.DIAMOND):
        raise ListingError('tierOverride must be showcase or diamond')
    reason = str(data.get('reason') or '').strip()
    if len(reason) < 10:
        raise ListingError('Explain why the tier is being overridden (at least 10 characters)')
    evidence_id = str(data.get('evidenceFileId') or '')
    evidence = next((f for f in deal.files.filter(deleted_at__isnull=True, storage_key__isnull=False)
                     if str(f.id) == evidence_id), None)
    if evidence is None:
        raise ListingError('Choose the uploaded document that supports the override')
    info.tier = choice
    info.tier_reason = f'Administrative override: {reason}'[:2000]
    info.tier_override, info.override_reason, info.override_evidence = choice, reason[:2000], evidence
    info.override_by, info.override_at, info.override_inputs_hash = user, timezone.now(), tier_inputs_hash(deal)
    info.save()
    return info


# ---- reminders ---------------------------------------------------------------------------------

def remind_stale(now=None):
    """Email the broker once per approved CIM and listing version while the listing is unapproved after 24 hours."""
    now = now or timezone.now()
    sent = 0
    stale = CimVersion.objects.filter(status=CimVersion.Status.APPROVED, approved_at__lte=now - REMINDER_AFTER).select_related(
        'deal__broker', 'deal__organization')
    for cim in stale:
        deal = cim.deal
        if deal.listing_versions.filter(status=ListingVersion.Status.APPROVED, approved_at__gte=cim.approved_at).exists():
            continue
        waiting = deal.listing_versions.order_by('-number').first()
        # One reminder per approved CIM and listing version: a new draft after a reminder earns one more.
        version = waiting.number if waiting else 0
        _, created = queue_email(
            kind='listing_reminder', deal=deal, to=[deal.broker.email],
            subject=f'Reminder: listing content for {deal.company_name} ({deal.code}) is waiting',
            template='listing_reminder', dedupe_key=f'listing-reminder:{cim.id}:v{version}',
            context={'brand': deal.organization.name, 'broker_name': deal.broker.full_name or deal.broker.email,
                     'company_name': deal.company_name, 'deal_code': deal.code, 'approved_at': cim.approved_at,
                     'link': f'{deal_url(deal).rsplit("?", 1)[0]}?step=4'})
        sent += created
    return sent
