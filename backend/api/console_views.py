"""Notifications, user settings, the admin console and the owner console (prototype G1.6.2, Phase 3 E-G).

Admin endpoints are for brand administrators and the owner; an administrator sees only the brands they administer.
Owner endpoints are for the owner only. Brokers get 403 on both.
"""
import re
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo, available_timezones

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncMonth
from django.http import JsonResponse
from django.utils import timezone

from accounts.models import Membership, Organization
from collateral import package
from collateral.calendar import primary_slot
from collateral.listings import DEFAULT_CHANNELS
from collateral.models import ListingVersion, ReviewItem
from deals.models import Deal
from deals.permissions import user_role, visible_deals
from deals.validity import validity
from operations import notifications
from operations.models import AiCall, AuditEvent, ChangeProposal, EmailMessage, Job, Notification, OwnerDecision

from .serializers import serialize_user
from .views import ApiError, api_view, read_json

NOTIFY_PREFS = {'email_app': 'Email and in-app', 'app': 'In-app only', 'none': 'None'}
EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
LEARNING_THRESHOLD = 2


# ---- notifications and settings ------------------------------------------------

def notifications_payload(user):
    qs = Notification.objects.filter(user=user)
    return {'items': [notifications.serialize(n) for n in qs.order_by('-created_at')[:50]],
            'unread': qs.filter(read_at__isnull=True).count()}


@api_view('GET')
def notifications_list(request):
    return JsonResponse(notifications_payload(request.user))


@api_view('POST')
def notifications_read(request):
    data = read_json(request)
    qs = Notification.objects.filter(user=request.user, read_at__isnull=True)
    if not data.get('all'):
        ids = data.get('ids')
        if not isinstance(ids, list) or not ids:
            raise ApiError('Choose notifications to mark as read, or all')
        qs = qs.filter(id__in=[str(i) for i in ids])
    qs.update(read_at=timezone.now())
    return JsonResponse(notifications_payload(request.user))


def settings_payload(user):
    return {'user': serialize_user(user), 'settings': {'fullName': user.full_name, 'timezone': user.timezone,
                                                       'notifyPref': user.notify_pref},
            'notifyOptions': [{'value': k, 'label': v} for k, v in NOTIFY_PREFS.items()],
            'timezones': sorted(available_timezones())}


@api_view('GET', 'PATCH')
def user_settings(request):
    user = request.user
    if request.method == 'PATCH':
        data = read_json(request)
        fields = []
        if 'fullName' in data:
            name = str(data['fullName'] or '').strip()
            if not name:
                raise ApiError('Name is required')
            user.full_name, fields = name[:150], fields + ['full_name']
        if 'timezone' in data:
            zone = str(data['timezone'] or '')
            try:
                ZoneInfo(zone)
            except Exception:
                raise ApiError('Unknown time zone')
            user.timezone, fields = zone, fields + ['timezone']
        if 'notifyPref' in data:
            if data['notifyPref'] not in NOTIFY_PREFS:
                raise ApiError('Notification preference must be one of: ' + ', '.join(NOTIFY_PREFS))
            user.notify_pref, fields = data['notifyPref'], fields + ['notify_pref']
        if fields:
            user.save(update_fields=fields)
    return JsonResponse(settings_payload(user))


# ---- access --------------------------------------------------------------------

def admin_orgs(request):
    """Brands the user may manage: all for the owner, administered brands for an admin; brokers get 403."""
    role = user_role(request.user)
    if role == 'owner':
        return Organization.objects.filter(is_active=True).order_by('name')
    if role == 'admin':
        return Organization.objects.filter(is_active=True, memberships__user=request.user, memberships__is_active=True,
                                           memberships__role=Membership.Role.ADMIN).distinct().order_by('name')
    raise ApiError('Administrators only', status=403)


def require_owner(request):
    if user_role(request.user) != 'owner':
        raise ApiError('Owner only', status=403)


def scoped_deals(request):
    orgs = admin_orgs(request)
    return visible_deals(request.user, Deal.objects.filter(organization__in=orgs)).select_related('organization', 'broker')


def get_org(request, org_id):
    org = admin_orgs(request).filter(id=org_id).first()
    if org is None:
        raise ApiError('Brand not found', status=404)
    return org


def deal_ref(deal):
    return {'_id': str(deal.id), 'code': deal.code, 'company': deal.company_name, 'codeName': deal.code_name or '',
            'brand': deal.organization.name, 'broker': deal.broker.full_name or deal.broker.email}


def log(request, action, org=None, object_type='console', object_id='', data=None):
    AuditEvent.objects.create(actor=request.user, organization=org, action=action, object_type=object_type,
                              object_id=str(object_id), data=data or {})


# ---- admin: queue and exceptions -------------------------------------------------

WATCH = ('finReview', 'cim', 'listing', 'schedule', 'package')


@api_view('GET')
def admin_queue(request):
    deals = list(scoped_deals(request).order_by('-updated_at')[:100])
    rows = []
    for deal in deals:
        states = validity(deal)
        flagged = [{'key': k, **states[k]} for k in WATCH if k in states and states[k]['state'] in ('stale', 'blocked')]
        rows.append({**deal_ref(deal), 'stage': deal.stage, 'flags': flagged,
                     'package': states.get('package', {}).get('state'), 'listing': states.get('listing', {}).get('state')})
    ids = [d.id for d in deals]
    jobs = Job.objects.filter(deal_id__in=ids, status__in=[Job.Status.FAILED, Job.Status.BLOCKED]).order_by('-updated_at')[:50]
    emails = EmailMessage.objects.filter(deal_id__in=ids, status=EmailMessage.Status.FAILED).order_by('-updated_at')[:50]
    return JsonResponse({
        'deals': rows,
        'exceptions': [r for r in rows if r['flags']],
        'jobs': [{'_id': str(j.id), 'kind': j.kind, 'status': j.status, 'error': j.error or '', 'attempts': j.attempts,
                  'dealId': str(j.deal_id), 'at': j.updated_at.isoformat()} for j in jobs],
        'failedEmails': [{'_id': str(e.id), 'subject': e.subject, 'error': e.error or '', 'dealId': str(e.deal_id),
                          'at': e.updated_at.isoformat()} for e in emails],
    })


# ---- admin: listings across deals ----------------------------------------------------

@api_view('GET')
def admin_listings(request):
    deals = {d.id: d for d in scoped_deals(request)}
    latest = {}
    for lv in (ListingVersion.objects.filter(deal_id__in=deals).select_related('info').order_by('deal_id', '-number')):
        latest.setdefault(lv.deal_id, lv)
    rows = []
    for deal_id, lv in latest.items():
        deal = deals[deal_id]
        info = getattr(lv, 'info', None)
        launch = deal.launches.order_by('-number').first()
        slot = primary_slot(launch)
        rows.append({**deal_ref(deal), 'version': lv.number, 'status': lv.status,
                     'tier': (info.tier_override or info.tier) if info else None,
                     'websiteTitle': info.website_title if info else '', 'websiteTitleLength': len(info.website_title) if info else 0,
                     'bbsTitle': info.bbs_title if info else '', 'marketplaceLength': len(lv.marketplace or ''),
                     'launch': launch.number if launch else None,
                     'slot': {'date': slot.slot_date.isoformat(), 'period': slot.period.upper(), 'status': slot.status} if slot else None,
                     'package': validity(deal)['package']['state']})
    rows.sort(key=lambda r: r['code'])
    return JsonResponse({'listings': rows})


# ---- admin: calendar, deliveries, users -------------------------------------------------

@api_view('GET')
def admin_calendar(request):
    orgs = list(admin_orgs(request))
    if not orgs:
        return JsonResponse({'brands': [], 'calendar': None})
    org = get_org(request, request.GET['brand']) if request.GET.get('brand') else orgs[0]
    try:
        cal = package.calendar_month(org, request.user, request.GET.get('month'))
    except package.PackageError as exc:
        raise ApiError(str(exc))
    return JsonResponse({'brands': [{'_id': str(o.id), 'name': o.name} for o in orgs], 'brandId': str(org.id), 'calendar': cal})


@api_view('GET')
def admin_emails(request):
    deals = scoped_deals(request)
    qs = EmailMessage.objects.filter(deal__in=deals)
    if user_role(request.user) == 'owner':
        qs = EmailMessage.objects.filter(Q(deal__in=deals) | Q(deal__isnull=True))
    status = request.GET.get('status')
    if status:
        qs = qs.filter(status=status)
    rows = qs.select_related('deal').order_by('-created_at')[:100]
    return JsonResponse({'emails': [{
        '_id': str(e.id), 'kind': e.kind, 'subject': e.subject, 'recipients': e.recipients, 'status': e.status,
        'attempts': e.attempts, 'error': e.error or '', 'deal': e.deal.code if e.deal_id else '',
        'dealId': str(e.deal_id) if e.deal_id else None, 'at': e.created_at.isoformat(),
        'deliveredAt': e.delivered_at.isoformat() if e.delivered_at else None} for e in rows],
        'statuses': list(EmailMessage.Status.values)})


@api_view('GET', 'POST')
def admin_users(request):
    orgs = admin_orgs(request)
    if request.method == 'POST':
        return invite_user(request)
    rows = defaultdict(lambda: {'brands': []})
    for m in Membership.objects.filter(organization__in=orgs).select_related('user', 'organization').order_by('user__email'):
        u = m.user
        row = rows[u.id]
        row.update({'_id': str(u.id), 'name': u.full_name or u.email, 'email': u.email, 'role': user_role(u),
                    'mfaEnabled': u.mfa_enabled, 'active': u.is_active, 'lastLogin': u.last_login.isoformat() if u.last_login else None})
        row['brands'].append({'_id': str(m.id), 'brand': m.organization.name, 'role': m.role, 'active': m.is_active})
    return JsonResponse({'users': list(rows.values())})


@api_view('PATCH')
def admin_membership(request, membership_id):
    """Change a person's role in one brand (broker <-> admin) or (de)activate the membership (D36).

    SOW 5B / PORT-02: the owner has system-wide configuration and manages administrators; brand admins manage the
    brokers of their brands (switch access off or on). Nobody changes their own membership, the owner's account is
    managed by the platform operator, and every brand keeps at least one active admin.
    """
    orgs = admin_orgs(request)
    m = Membership.objects.select_related('user', 'organization').filter(id=membership_id, organization__in=orgs).first()
    if m is None:
        raise ApiError('Membership not found', status=404)
    data = read_json(request)
    if data.get('brandId'):
        return _move_membership(request, m, data['brandId'])
    role = data.get('role', m.role)
    active = bool(data.get('active', m.is_active))
    if role not in INVITE_ROLES:
        raise ApiError('Role must be broker or admin')
    if user_role(request.user) != 'owner' and (m.role == Membership.Role.ADMIN or role != m.role):
        raise ApiError('Only the owner changes administrator access or roles', status=403)
    if m.user_id == request.user.id:
        raise ApiError('You cannot change your own access; ask another administrator or the owner', status=409)
    if user_role(m.user) == 'owner':
        raise ApiError("The owner's access is managed by the platform operator", status=409)
    losing_admin = m.role == Membership.Role.ADMIN and m.is_active and (role != Membership.Role.ADMIN or not active)
    if losing_admin and not Membership.objects.filter(organization=m.organization, role=Membership.Role.ADMIN,
                                                      is_active=True).exclude(id=m.id).exists():
        raise ApiError(f'{m.organization.name} must keep at least one active administrator', status=409)
    before = {'role': m.role, 'active': m.is_active}
    if before == {'role': role, 'active': active}:
        return JsonResponse({'notice': 'Nothing changed.'})
    m.role, m.is_active = role, active
    m.save(update_fields=['role', 'is_active', 'updated_at'])
    action = ('user.deactivated' if before['active'] and not active else 'user.reactivated' if active and not before['active']
              else 'user.role_changed')
    log(request, action, m.organization, 'user', m.user_id,
        {'email': m.user.email, 'before': before, 'after': {'role': role, 'active': active}})
    name = m.user.full_name or m.user.email
    notice = (f'{name} no longer has access to {m.organization.name}.' if not active
              else f'{name} is now {"an administrator" if role == "admin" else "a broker"} of {m.organization.name}.')
    return JsonResponse({'notice': notice})


def _target_brand(brand_id):
    org = Organization.objects.filter(id=brand_id).first() if _uuid(brand_id) else None
    if org is None:
        raise ApiError('Brand not found', status=404)
    if not org.is_active:
        raise ApiError(f'{org.name} is switched off; switch it on first', status=409)
    return org


def _uuid(value):
    import uuid

    try:
        uuid.UUID(str(value))
        return True
    except ValueError:
        return False


def _owner_changes_access(request, person):
    if user_role(request.user) != 'owner':
        raise ApiError("Only the owner changes a person's brands", status=403)
    if person.id == request.user.id:
        raise ApiError('You cannot change your own access; ask another administrator or the owner', status=409)
    if user_role(person) == 'owner':
        raise ApiError("The owner's access is managed by the platform operator", status=409)


def _move_membership(request, m, brand_id):
    """D70: the owner moves one brand access of a person to another brand. A broker who still brokers deals in the old
    brand is not moved (the deals stay with their brand): the owner adds the new brand instead."""
    from deals.models import Deal

    _owner_changes_access(request, m.user)
    org = _target_brand(brand_id)
    if org.id == m.organization_id:
        return JsonResponse({'notice': 'Nothing changed.'})
    name = m.user.full_name or m.user.email
    if Membership.objects.filter(user=m.user, organization=org).exists():
        raise ApiError(f'{name} already has access to {org.name}', status=409)
    deals = Deal.objects.filter(broker=m.user, organization=m.organization).count()
    if deals:
        raise ApiError(f'{name} brokers {deals} deal{"s" if deals != 1 else ""} in {m.organization.name}, which stay with '
                       f'that brand. Use Add brand access to give them {org.name} as well.', status=409)
    if m.role == Membership.Role.ADMIN and m.is_active and not Membership.objects.filter(
            organization=m.organization, role=Membership.Role.ADMIN, is_active=True).exclude(id=m.id).exists():
        raise ApiError(f'{m.organization.name} must keep at least one active administrator', status=409)
    before = m.organization
    m.organization = org
    m.save(update_fields=['organization', 'updated_at'])
    log(request, 'user.brand_changed', org, 'user', m.user_id,
        {'email': m.user.email, 'from': before.name, 'to': org.name, 'role': m.role})
    return JsonResponse({'notice': f'{name} moved from {before.name} to {org.name}.'})


@api_view('POST')
def admin_user_memberships(request, user_id):
    """D70: the owner gives a person access to another brand (broker or admin)."""
    from accounts.models import User

    require_owner(request)
    person = User.objects.filter(id=user_id).first() if _uuid(user_id) else None
    if person is None:
        raise ApiError('Person not found', status=404)
    _owner_changes_access(request, person)
    data = read_json(request)
    role = data.get('role') or Membership.Role.BROKER
    if role not in INVITE_ROLES:
        raise ApiError('Role must be broker or admin')
    org = _target_brand(data.get('brandId'))
    name = person.full_name or person.email
    if Membership.objects.filter(user=person, organization=org).exists():
        raise ApiError(f'{name} already has access to {org.name}', status=409)
    m = Membership.objects.create(user=person, organization=org, role=role)
    log(request, 'user.brand_added', org, 'user', person.id, {'email': person.email, 'brand': org.name, 'role': role})
    return JsonResponse({'notice': f'{name} is now {"an administrator" if role == "admin" else "a broker"} of {org.name}.',
                         'membership': {'_id': str(m.id), 'brand': org.name, 'role': role, 'active': True}}, status=201)


# ---- admin: brands ------------------------------------------------------------------

def serialize_org(org):
    rules = org.listing_rules or {}
    pending = ChangeProposal.objects.filter(organization=org, status=ChangeProposal.Status.PROPOSED,
                                            payload__has_key='brandChanges').order_by('-created_at').first()
    return {'_id': str(org.id), 'name': org.name, 'slug': org.slug, 'active': org.is_active,
            'adminEmails': (org.email_recipients or {}).get('admin') or [],
            'ownerEmails': (org.email_recipients or {}).get('owner') or [],
            'representation': {k: normalize_representation(v) for k, v in (rules.get('representation') or {}).items()},
            'representationBrand': rules.get('representation_brand') or '',
            'domain': rules.get('domain') or '', 'opener': rules.get('opener') or '',
            'channels': rules.get('channels') or list(DEFAULT_CHANNELS),
            'marketing': rules.get('marketing') or {},
            'pendingChanges': {'_id': str(pending.id), 'changes': pending.payload['brandChanges'],
                               'createdAt': pending.created_at.isoformat()} if pending else None,
            'calendarSheetId': org.calendar_sheet_id or '', 'calendarTab': org.calendar_tab or '',
            'calendarRules': org.calendar_rules or {}, 'cimTheme': (org.writing_rules or {}).get('cimTheme') or {},
            'cimNotice': (org.writing_rules or {}).get('cimNotice') or '',
            'cimAbout': (org.writing_rules or {}).get('cimAbout') or '', 'hasLogo': bool(org.logo_key),
            'cimContact': (org.writing_rules or {}).get('cimContact') or {},
            **{key: (org.writing_rules or {}).get(key) or default for key, default in CIM_CHOICES.items()},
            'budgetRules': org.budget_rules or {}}


def clean_emails(value):
    if isinstance(value, str):
        value = [v for v in re.split(r'[,;\s]+', value) if v]
    if not isinstance(value, list):
        raise ApiError('Administrator emails must be a list')
    emails = [str(v).strip().lower() for v in value if str(v).strip()]
    bad = [e for e in emails if not EMAIL_RE.match(e)]
    if bad:
        raise ApiError('Not a valid email address: ' + ', '.join(bad))
    return list(dict.fromkeys(emails))


def clean_mapping(value, label):
    if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
        raise ApiError(f'{label} must map names to text')
    return {k.strip(): v.strip() for k, v in value.items() if k.strip() and v.strip()}


HEX_RE = re.compile(r'^#[0-9a-fA-F]{6}$')
DOMAIN_RE = re.compile(r'^(?!-)[a-z0-9-]+(\.[a-z0-9-]+)+$')
# Brand rules that change what listings and CIMs say: an administrator's edit waits for the owner's approval.
# Operational settings (admin emails, calendar) apply at once.
OWNER_APPROVED = ('representation', 'representationBrand', 'domain', 'opener', 'channels', 'cimTheme', 'cimNotice',
                  'cimAbout', 'marketing', 'cimContact', 'cimFooter', 'cimFont', 'cimCoverStyle', 'cimSourceNotes',
                  'cimConfidentiality')
# How a brand's CIM looks and what its pages say besides the two brand texts (D88), with what an unset one means.
CIM_CHOICES = {'cimFooter': '', 'cimFont': 'Calibri', 'cimCoverStyle': 'photo', 'cimSourceNotes': 'footer', 'cimConfidentiality': ''}
# The brand's own CIM pages (Important Notice, About Us): written by the brand, never by the AI.
BRAND_TEXT_KEYS, MAX_BRAND_TEXT = ('cimNotice', 'cimAbout'), 4000


def clean_marketing(value):
    """LST-09: the brand's marketing rules (collateral.listing_rules.brand_marketing), checked and tidied."""
    from collateral.listing_rules import SBA_CLAIMS

    if not isinstance(value, dict):
        raise ApiError('Marketing rules must be an object')
    sba = value.get('sbaClaims') or 'allowed'
    if sba not in SBA_CLAIMS:
        raise ApiError('SBA claims must be one of: ' + ', '.join(SBA_CLAIMS))
    banned = value.get('bannedPhrases') or []
    if not isinstance(banned, list) or len(banned) > 30 or any(not isinstance(p, str) or len(p.strip()) > 80 for p in banned):
        raise ApiError('Banned phrases: at most 30, each up to 80 characters')
    one_line = lambda key, limit: ' '.join(str(value.get(key) or '').split())[:limit]  # noqa: E731
    return {'sellerFinancingPhrase': one_line('sellerFinancingPhrase', 200), 'sbaClaims': sba,
            'bannedPhrases': list(dict.fromkeys(p.strip() for p in banned if p.strip())),
            'closingLine': one_line('closingLine', 300)}


def clean_brand_text(value, label):
    """Paragraphs kept, spaces inside each paragraph collapsed, at most MAX_BRAND_TEXT characters."""
    if not isinstance(value, str):
        raise ApiError(f'{label} must be text')
    paragraphs = [' '.join(p.split()) for p in re.split(r'\n\s*\n', value.replace('\r\n', '\n'))]
    text = '\n\n'.join(p for p in paragraphs if p)
    if len(text) > MAX_BRAND_TEXT:
        raise ApiError(f'{label} must be at most {MAX_BRAND_TEXT} characters')
    return text


def clean_cim_settings(data):
    """The brand's CIM contact, footer, font, cover style, source notes and extra confidentiality lines, checked: none may
    name another brokerage (collateral.branding leaves such text out of the deck as well)."""
    from collateral.branding import CONTACT_FIELDS, SOURCE_NOTES
    from collateral.pptx_builder import COVER_STYLES, FONTS

    changes = {}
    if 'cimContact' in data:
        contact = data['cimContact'] or {}
        if not isinstance(contact, dict) or any(not isinstance(v, str) for v in contact.values()):
            raise ApiError('The CIM contact must have a name, email and phone as text')
        contact = {k: ' '.join(contact.get(k, '').split())[:200] for k in CONTACT_FIELDS}
        if contact['email'] and not EMAIL_RE.match(contact['email'].lower()):
            raise ApiError('Not a valid email address: ' + contact['email'])
        changes['cimContact'] = {k: v for k, v in contact.items() if v}
    if 'cimFooter' in data:
        changes['cimFooter'] = ' '.join(str(data['cimFooter'] or '').split())[:60]
    for key, choices, label in (('cimFont', FONTS, 'CIM font'), ('cimCoverStyle', COVER_STYLES, 'CIM cover'),
                                ('cimSourceNotes', SOURCE_NOTES, 'Research sources')):
        if key in data:
            if data[key] not in choices:
                raise ApiError(f'{label} must be one of: ' + ', '.join(choices))
            changes[key] = data[key]
    if 'cimConfidentiality' in data:
        changes['cimConfidentiality'] = clean_brand_text(data['cimConfidentiality'] or '', 'The extra confidentiality lines')[:1000]
    return changes


def normalize_representation(value):
    """Stored as {"noun": ..., "specialty": ...}; a plain string is the specialty line (older rows)."""
    if isinstance(value, str):
        return {'specialty': value}
    return {k: v for k, v in (value or {}).items() if k in ('noun', 'specialty') and v}


def clean_representation(value):
    if not isinstance(value, dict):
        raise ApiError('Representation must map business types to a noun and specialty')
    cleaned = {}
    for industry, entry in value.items():
        if isinstance(entry, str):
            entry = {'specialty': entry}
        if not isinstance(industry, str) or not isinstance(entry, dict) or \
                any(not isinstance(v, str) for v in entry.values()):
            raise ApiError('Representation must map business types to a noun and specialty')
        entry = {k: ' '.join(entry.get(k, '').split())[:120] for k in ('noun', 'specialty') if str(entry.get(k) or '').strip()}
        if industry.strip() and entry:
            cleaned[industry.strip()] = entry
    return cleaned


def clean_brand_changes(data):
    """Validate every brand setting sent; returns {api key: clean value}."""
    from collateral.listings import CHANNELS

    changes = {}
    for key in ('adminEmails', 'ownerEmails'):
        if key in data:
            changes[key] = clean_emails(data[key])
    if 'representation' in data:
        changes['representation'] = clean_representation(data['representation'])
    if 'representationBrand' in data:  # the brand line of the Listing Info form, e.g. "WebsiteClosers.com"
        changes['representationBrand'] = ' '.join(str(data['representationBrand'] or '').split())[:120]
    if 'cimTheme' in data:
        theme = data['cimTheme']
        if not isinstance(theme, dict) or any(not HEX_RE.match(str(v)) for v in theme.values()):
            raise ApiError('CIM theme colours must look like #1A2B3C')
        changes['cimTheme'] = theme
    for key, label in zip(BRAND_TEXT_KEYS, ('The Important Notice', 'About Us')):
        if key in data:
            changes[key] = clean_brand_text(data[key] if data[key] is not None else '', label)
    changes.update(clean_cim_settings(data))
    if 'domain' in data:
        domain = str(data['domain'] or '').strip().lower().removeprefix('https://').removeprefix('http://').strip('/')
        if domain and not DOMAIN_RE.match(domain):
            raise ApiError('Brand domain must look like example.com')
        changes['domain'] = domain
    if 'opener' in data:
        changes['opener'] = ' '.join(str(data['opener'] or '').split())[:200]
    if 'marketing' in data:
        changes['marketing'] = clean_marketing(data['marketing'])
    if 'channels' in data:
        channels = data['channels']
        if not isinstance(channels, list) or any(c not in CHANNELS for c in channels):
            raise ApiError('Channels must be chosen from: ' + ', '.join(CHANNELS))
        changes['channels'] = [c for c in CHANNELS if c in channels]
    if 'calendarSheetId' in data:
        sheet = str(data['calendarSheetId'] or '').strip()
        found = re.search(r'/spreadsheets/d/([A-Za-z0-9_-]+)', sheet)  # a pasted link keeps only the sheet's ID
        sheet = found.group(1) if found else sheet
        if sheet and not re.fullmatch(r'[A-Za-z0-9_-]{20,200}', sheet):
            raise ApiError("Calendar sheet ID: paste the Google Sheet's link or its ID (the part after /d/ in the link)")
        changes['calendarSheetId'] = sheet
    if 'calendarTab' in data:
        tab = ' '.join(str(data['calendarTab'] or '').split())
        if '://' in tab or len(tab) > 100:
            raise ApiError('Calendar tab: enter the name of the tab at the bottom of the sheet (for example "Email blasts"), '
                           'not a link; up to 100 characters')
        changes['calendarTab'] = tab
    if 'calendarRules' in data:
        changes['calendarRules'] = clean_calendar_rules(data['calendarRules'])
    return changes


def clean_calendar_rules(value):
    from datetime import date

    if not isinstance(value, dict):
        raise ApiError('Calendar rules must be an object')
    rules = dict(value)
    if 'timezone' in rules:
        zone = str(rules['timezone'] or '').strip()
        if zone and zone not in available_timezones():
            raise ApiError(f'Unknown time zone: {zone}')
        rules['timezone'] = zone
    if 'holidays' in rules:
        days = rules['holidays']
        if isinstance(days, str):
            days = [d for d in re.split(r'[,;\s]+', days) if d]
        try:
            rules['holidays'] = sorted({date.fromisoformat(str(d)).isoformat() for d in days or []})
        except (TypeError, ValueError):
            raise ApiError('Holidays must be dates like 2026-12-25')
    return rules


def apply_brand_changes(org, changes):
    fields = set()
    listing_rules = dict(org.listing_rules or {})
    for key, stored in (('representation', 'representation'), ('representationBrand', 'representation_brand'),
                        ('domain', 'domain'), ('opener', 'opener'), ('channels', 'channels'), ('marketing', 'marketing')):
        if key in changes:
            listing_rules[stored] = changes[key]
            fields.add('listing_rules')
    org.listing_rules = listing_rules
    for key, role in (('adminEmails', 'admin'), ('ownerEmails', 'owner')):
        if key in changes:
            org.email_recipients = {**(org.email_recipients or {}), role: changes[key]}
            fields.add('email_recipients')
    for key in ('cimTheme', 'cimContact', *CIM_CHOICES) + BRAND_TEXT_KEYS:
        if key in changes:
            org.writing_rules = {**(org.writing_rules or {}), key: changes[key]}
            fields.add('writing_rules')
    for key, field in (('calendarSheetId', 'calendar_sheet_id'), ('calendarTab', 'calendar_tab')):
        if key in changes:
            setattr(org, field, changes[key] or None)
            fields.add(field)
    if 'calendarRules' in changes:
        org.calendar_rules = changes['calendarRules']
        fields.add('calendar_rules')
    if fields:
        org.save(update_fields=sorted(fields) + ['updated_at'])
    return sorted(fields)


@api_view('GET', 'POST')
def admin_brands(request):
    """Brands the user manages. The owner also sees inactive brands and creates new ones (D37: owner-only)."""
    if request.method == 'POST':
        return create_brand(request)
    orgs = list(Organization.objects.order_by('-is_active', 'name')) if user_role(request.user) == 'owner' \
        else list(admin_orgs(request))
    ids = [o.id for o in orgs]
    members = defaultdict(lambda: {'admins': 0, 'brokers': 0})
    for org_id, role, n in (Membership.objects.filter(organization_id__in=ids, is_active=True, user__is_active=True)
                            .values_list('organization_id', 'role').annotate(n=Count('id'))):
        members[org_id]['admins' if role == 'admin' else 'brokers'] += n
    deals = dict(Deal.objects.filter(organization_id__in=ids).values_list('organization_id').annotate(n=Count('id')))
    return JsonResponse({'brands': [{**serialize_org(o), 'counts': {**members[o.id], 'deals': deals.get(o.id, 0)}}
                                    for o in orgs]})


def create_brand(request):
    from django.utils.text import slugify

    if user_role(request.user) != 'owner':
        raise ApiError('Only the owner creates brands', status=403)
    name = ' '.join(str(read_json(request).get('name') or '').split())
    if not 2 <= len(name) <= 100:
        raise ApiError('Brand name must be 2 to 100 characters')
    if Organization.objects.filter(name__iexact=name).exists():
        raise ApiError(f'A brand called "{name}" already exists', status=409)
    base = slugify(name)[:50] or 'brand'
    slug, n = base, 2
    while Organization.objects.filter(slug=slug).exists():
        slug, n = f'{base}-{n}', n + 1
    org = Organization.objects.create(name=name, slug=slug)
    log(request, 'brand.created', org, 'organization', org.id, {'name': name, 'slug': slug})
    return JsonResponse({'brand': serialize_org(org),
                         'notice': f'{name} created. Invite its first administrator in Brokers & access, then '
                                   'complete its Brand settings.'}, status=201)


@api_view('PATCH')
@transaction.atomic
def admin_brand(request, org_id):
    data = read_json(request)
    if 'active' in data:
        if user_role(request.user) != 'owner':
            raise ApiError('Only the owner switches a brand on or off', status=403)
        org = Organization.objects.filter(id=org_id).first()
        if org is None:
            raise ApiError('Brand not found', status=404)
        org.is_active = bool(data['active'])
        org.save(update_fields=['is_active', 'updated_at'])
        log(request, 'brand.activated' if org.is_active else 'brand.deactivated', org, 'organization', org.id)
        return JsonResponse({'brand': serialize_org(org),
                             'notice': f'{org.name} is {"active" if org.is_active else "switched off: it is hidden from new deals and admin scopes"}.'})
    org = get_org(request, org_id)
    changes = clean_brand_changes(data)
    if not changes:
        raise ApiError('Nothing to save')
    owner = user_role(request.user) == 'owner'
    # The settings form sends every field: a brand rule sent unchanged is neither applied nor held for the owner.
    current = serialize_org(org)
    held = {k: v for k, v in changes.items() if k in OWNER_APPROVED and not owner and v != current.get(k)}
    now = {k: v for k, v in changes.items() if k not in OWNER_APPROVED or owner}
    fields = apply_brand_changes(org, now)
    if fields:
        log(request, 'brand.updated', org, 'organization', org.id, {'fields': fields})
    notice = 'Brand settings saved.'
    if held:
        # One pending proposal per brand: later edits (including autosave) merge into it until the owner decides.
        proposal = ChangeProposal.objects.select_for_update().filter(
            organization=org, status=ChangeProposal.Status.PROPOSED, payload__has_key='brandChanges').first()
        if proposal:
            held = {**proposal.payload['brandChanges'], **held}
        labels = ', '.join(held)
        title = f'{org.name} brand settings: {labels}'[:200]
        description = (f'{request.user.full_name or request.user.email} asked to change {labels}. '
                       'The change applies when the owner approves it.')
        if proposal:
            proposal.title, proposal.description, proposal.payload = title, description, {**proposal.payload, 'brandChanges': held}
            proposal.save(update_fields=['title', 'description', 'payload', 'updated_at'])
        else:
            proposal = ChangeProposal.objects.create(title=title, scope=ChangeProposal.Scope.BRAND, organization=org,
                                                     description=description, payload={'brandChanges': held})
        log(request, 'brand.change_proposed', org, 'change_proposal', proposal.id, {'fields': list(held)})
        notice = (('Saved operational settings. ' if now else '') +
                  f'Changes to {labels} wait for the owner\'s approval (Owner → Approvals).')
    return JsonResponse({'brand': serialize_org(org), 'notice': notice})


LOGO_TYPES = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg'}
MAX_LOGO_BYTES = 5 * 1024 * 1024


@api_view('GET', 'POST', 'DELETE')
def admin_brand_logo(request, org_id):
    """The brand's logo on every CIM (cover and footer). Viewing is for the brand's administrators; uploading or
    removing it is the owner's (it changes what every CIM of the brand shows). The file is checked and saved again
    without its metadata, under a key that names its content (brands/<org>/logo-<sha>), so a new logo makes the
    next CIM a new version."""
    import hashlib

    from django.conf import settings
    from django.http import FileResponse

    from collateral.images import ImageError, clean_picture

    org = get_org(request, org_id)
    root = Path(settings.PRIVATE_MEDIA_ROOT)
    if request.method == 'GET':
        path = root / org.logo_key if org.logo_key else None
        if path is None or not path.is_file():
            raise ApiError('This brand has no logo', status=404)
        response = FileResponse(open(path, 'rb'), content_type=LOGO_TYPES.get(path.suffix.lower(), 'image/png'))
        response['Content-Disposition'] = 'inline'
        response['X-Content-Type-Options'] = 'nosniff'
        response['Cache-Control'] = 'private, max-age=300'
        return response
    if user_role(request.user) != 'owner':
        raise ApiError('Only the owner changes a brand\'s logo', status=403)
    previous = org.logo_key
    if request.method == 'DELETE':
        org.logo_key = None
        action, notice = 'brand.logo_removed', f'{org.name} logo removed. New CIMs show no logo.'
    else:
        upload = request.FILES.get('file')
        if upload is None:
            raise ApiError('No file was sent')
        ext = Path(upload.name).suffix.lower()
        if ext not in LOGO_TYPES or upload.size > MAX_LOGO_BYTES:
            raise ApiError('The logo must be a .png or .jpg file of at most 5 MB')
        try:
            data, _ = clean_picture(upload.read(), ext)
        except ImageError as exc:
            raise ApiError(str(exc))
        key = f'brands/{org.id}/logo-{hashlib.sha256(data).hexdigest()[:16]}{".png" if ext == ".png" else ".jpg"}'
        (root / key).parent.mkdir(parents=True, exist_ok=True)
        (root / key).write_bytes(data)
        org.logo_key = key
        action, notice = 'brand.logo_set', f'{org.name} logo saved. It shows on the cover and footer of new CIMs.'
    org.save(update_fields=['logo_key', 'updated_at'])
    if previous and previous != org.logo_key and previous.startswith(f'brands/{org.id}/'):
        try:
            (root / previous).unlink(missing_ok=True)
        except OSError:  # still open elsewhere (Windows); an unused old logo file is harmless
            pass
    log(request, action, org, 'organization', org.id, {'logo': org.logo_key or ''})
    return JsonResponse({'brand': serialize_org(org), 'notice': notice})


# ---- admin: corrections (ChangeProposal) ----------------------------------------------------

def serialize_proposal(p):
    return {'_id': str(p.id), 'title': p.title, 'description': p.description, 'scope': p.scope, 'status': p.status,
            'occurrences': p.occurrences, 'brand': p.organization.name if p.organization_id else '',
            'decidedBy': (p.decided_by.full_name or p.decided_by.email) if p.decided_by_id else '',
            'decidedAt': p.decided_at.isoformat() if p.decided_at else None, 'commitSha': p.commit_sha or '',
            'createdAt': p.created_at.isoformat(), 'brandChanges': (p.payload or {}).get('brandChanges'),
            'appliedAt': (p.payload or {}).get('appliedAt'), 'rejectionNote': (p.payload or {}).get('rejectionNote', '')}


def proposals_for(request):
    orgs = admin_orgs(request)
    qs = ChangeProposal.objects.select_related('organization', 'decided_by')
    if user_role(request.user) != 'owner':
        # The developer agent's diagnoses quote raw errors from every brand: the owner's only (review C1).
        qs = qs.filter(Q(organization__in=orgs) | Q(organization__isnull=True)).exclude(payload__contains={'agent': 'developer'})
    return qs.order_by('-created_at')


# allowed transitions: status -> {next: owner only?}
TRANSITIONS = {'proposed': {'approved': True, 'rejected': True}, 'approved': {'deployed': True, 'rejected': True},
               'deployed': {'rolled_back': True}}


@api_view('GET', 'POST')
def admin_corrections(request):
    if request.method == 'POST':
        data = read_json(request)
        title, description = str(data.get('title') or '').strip(), str(data.get('description') or '').strip()
        scope = data.get('scope') or ChangeProposal.Scope.PLATFORM
        if not title or not description:
            raise ApiError('Title and description are required')
        if scope not in ChangeProposal.Scope.values:
            raise ApiError('Scope must be one of: ' + ', '.join(ChangeProposal.Scope.values))
        org = get_org(request, data['brandId']) if data.get('brandId') else None
        if scope == ChangeProposal.Scope.BRAND and org is None:
            raise ApiError('Choose the brand for a brand correction')
        if org is None:
            admin_orgs(request)  # role check
        p = ChangeProposal.objects.create(title=title[:200], description=description, scope=scope, organization=org)
        log(request, 'correction.proposed', org, 'change_proposal', p.id, {'title': p.title})
    return JsonResponse({'proposals': [serialize_proposal(p) for p in proposals_for(request)],
                         'scopes': list(ChangeProposal.Scope.values)})


@api_view('PATCH')
def admin_correction(request, proposal_id):
    p = proposals_for(request).filter(id=proposal_id).first()
    if p is None:
        raise ApiError('Correction not found', status=404)
    data = read_json(request)
    target = data.get('status')
    allowed = TRANSITIONS.get(p.status, {})
    if target not in allowed:
        raise ApiError(f'A {p.status.replace("_", " ")} correction cannot become {target}', status=409)
    if allowed[target] and user_role(request.user) != 'owner':
        raise ApiError('Only the owner can approve, reject or roll back a correction', status=403)
    if target == 'deployed':
        sha = str(data.get('commitSha') or '').strip()
        if not re.fullmatch(r'[0-9a-fA-F]{7,64}', sha):
            raise ApiError('Give the commit SHA that deployed the change')
        p.commit_sha = sha
    if target == 'rejected':
        note = str(data.get('note') or '').strip()
        if len(note) < 5:
            raise ApiError('Say why the change is rejected (at least 5 characters)')
        p.payload = {**(p.payload or {}), 'rejectionNote': note[:1000]}
    if target in ('approved', 'rejected'):
        p.decided_by, p.decided_at = request.user, timezone.now()
    if target == 'approved' and (p.payload or {}).get('brandChanges') and p.organization_id:
        with transaction.atomic():
            fields = apply_brand_changes(p.organization, p.payload['brandChanges'])
            p.payload = {**p.payload, 'appliedAt': timezone.now().isoformat()}
        log(request, 'brand.updated', p.organization, 'organization', p.organization_id, {'fields': fields, 'proposal': str(p.id)})
    p.status = target
    p.save()
    log(request, f'correction.{target}', p.organization, 'change_proposal', p.id, {'title': p.title})
    return JsonResponse({'proposals': [serialize_proposal(x) for x in proposals_for(request)],
                         'scopes': list(ChangeProposal.Scope.values)})


# ---- owner: decisions --------------------------------------------------------------------

def serialize_decision(d):
    return {'_id': str(d.id), 'code': d.code, 'question': d.question, 'impact': d.impact, 'decision': d.decision,
            'decided': bool(d.decided_at), 'decidedAt': d.decided_at.isoformat() if d.decided_at else None,
            'decidedBy': (d.decided_by.full_name or d.decided_by.email) if d.decided_by_id else ''}


@api_view('GET')
def owner_decisions(request):
    require_owner(request)
    pending = ChangeProposal.objects.filter(status=ChangeProposal.Status.PROPOSED).select_related('organization', 'decided_by')
    return JsonResponse({'decisions': [serialize_decision(d) for d in OwnerDecision.objects.select_related('decided_by')],
                         'proposals': [serialize_proposal(p) for p in pending.order_by('-created_at')]})


@api_view('PATCH')
def owner_decision(request, decision_id):
    require_owner(request)
    d = OwnerDecision.objects.filter(id=decision_id).first()
    if d is None:
        raise ApiError('Decision not found', status=404)
    text = str(read_json(request).get('decision') or '').strip()
    if text:
        d.decision, d.decided_by, d.decided_at = text, request.user, timezone.now()
    else:
        d.decision, d.decided_by, d.decided_at = '', None, None
    d.save()
    log(request, 'owner.decision', None, 'owner_decision', d.id, {'code': d.code, 'decision': d.decision})
    return JsonResponse({'decision': serialize_decision(d)})


# ---- owner: audit --------------------------------------------------------------------------

@api_view('GET')
def owner_audit(request):
    require_owner(request)
    qs = AuditEvent.objects.select_related('actor', 'deal').order_by('-created_at')
    if request.GET.get('deal'):
        qs = qs.filter(deal_id=request.GET['deal'])
    if request.GET.get('action'):
        qs = qs.filter(action__startswith=request.GET['action'])
    deals = Deal.objects.order_by('code').values('id', 'code', 'company_name')
    return JsonResponse({'events': [{
        '_id': str(e.id), 'action': e.action, 'at': e.created_at.isoformat(),
        'actor': ((getattr(e.actor, 'full_name', '') or getattr(e.actor, 'email', '') or 'Unavailable user') if e.actor_id else 'Seller / system'),
        'deal': getattr(e.deal, 'code', '') if e.deal_id else '', 'dealId': str(e.deal_id) if e.deal_id else None,
        'object': f'{e.object_type} {e.object_id}'.strip(), 'data': e.data} for e in qs[:200]],
        'deals': [{'_id': str(d['id']), 'label': f"{d['code']} {d['company_name']}"} for d in deals]})


# ---- owner: learning ------------------------------------------------------------------------

SCOPE_ORDER = {'platform': 0, 'brand': 1, 'industry': 2}


def learning_title(scope, category, label):
    return f'Learning: {category}' if scope == 'platform' else f'Learning: {category} ({label})'


def learning_candidates():
    """Repeated CIM revision requests grouped by scope (OWN-03). Company-scope corrections never become candidates;
    industry ones count deals of the same industry, brand ones deals of the same brand, platform ones any deals.
    Requests made before scopes existed count as platform, as they did before."""
    rows = (ReviewItem.objects.filter(kind=ReviewItem.Kind.REVISION).exclude(category__isnull=True).exclude(category='')
            .exclude(scope='company')
            .values('category', 'scope', 'deal_id', 'deal__industry', 'deal__organization_id', 'deal__organization__name'))
    groups = {}
    for r in rows:
        scope = r['scope'] or 'platform'
        if scope == 'industry':
            key = r['deal__industry'] or 'Other'
            label = f'{key} industry'
        elif scope == 'brand':
            key, label = str(r['deal__organization_id']), r['deal__organization__name']
        else:
            key, label = '', 'Every CIM'
        group = groups.setdefault((scope, r['category'], key), {'deals': set(), 'requests': 0, 'label': label})
        group['deals'].add(r['deal_id'])
        group['requests'] += 1
    proposed = set(ChangeProposal.objects.filter(title__startswith='Learning: ').values_list('title', flat=True))
    out = []
    for (scope, category, key), group in groups.items():
        title = learning_title(scope, category, group['label'])
        deals = len(group['deals'])
        out.append({'category': category, 'scope': scope, 'key': key, 'label': group['label'], 'title': title,
                    'deals': deals, 'requests': group['requests'], 'candidate': deals >= LEARNING_THRESHOLD,
                    'proposed': title in proposed})
    out.sort(key=lambda c: (-c['deals'], SCOPE_ORDER[c['scope']], c['category'], c['label']))
    return out


@api_view('GET', 'POST')
def owner_learning(request):
    require_owner(request)
    if request.method == 'POST':
        data = read_json(request)
        category = str(data.get('category') or '').strip()
        scope, key = str(data.get('scope') or 'platform'), str(data.get('key') or '')
        match = next((c for c in learning_candidates()
                      if (c['category'], c['scope'], c['key']) == (category, scope, key)), None)
        if match is None or not match['candidate']:
            raise ApiError(f'A correction needs revision requests in at least {LEARNING_THRESHOLD} deals to be proposed '
                           '(of the same industry or brand for those scopes; corrections for one company are never '
                           'proposed)', status=409)
        if match['proposed']:
            raise ApiError('This improvement has already been proposed', status=409)
        where = {'industry': f' of the {key} industry', 'brand': f' of {match["label"]}'}.get(scope, '')
        p = ChangeProposal.objects.create(
            title=match['title'], scope=scope, occurrences=match['deals'],
            organization=Organization.objects.get(id=key) if scope == 'brand' else None,
            payload={'industry': key} if scope == 'industry' else {},
            description=f'Brokers asked for "{category}" CIM revisions in {match["deals"]} deals{where} '
                        f'({match["requests"]} requests). Candidate permanent improvement to the CIM rules or prompts'
                        f'{" for " + match["label"] if scope != "platform" else ""}.')
        log(request, 'learning.proposed', None, 'change_proposal', p.id, {'category': category, 'scope': scope, 'key': key})
    return JsonResponse({'threshold': LEARNING_THRESHOLD, 'categories': learning_candidates()})


# ---- owner: costs ----------------------------------------------------------------------------

def money(value):
    return float(value or 0)


def _grouped(calls, field, label):
    """[{name: label, cost, calls, tokens}] for calls grouped by `field`, the labels merged, highest cost first."""
    merged = {}
    for r in calls.values(field).annotate(cost=Sum('cost_usd'), n=Count('id'), tin=Sum('input_tokens'), tout=Sum('output_tokens')):
        row = merged.setdefault(label(r[field]), {'cost': Decimal('0'), 'calls': 0, 'tokens': 0})
        row['cost'] += r['cost'] or 0
        row['calls'] += r['n']
        row['tokens'] += (r['tin'] or 0) + (r['tout'] or 0)
    return sorted(({'name': k, 'cost': money(v['cost']), 'calls': v['calls'], 'tokens': v['tokens']} for k, v in merged.items()),
                  key=lambda r: (-r['cost'], r['name']))


def costs_payload():
    """Charged spend (development calls excluded, as in a deal's spend against its budget), by deal, task, agent,
    workflow and month; development calls on their own line."""
    from operations.ai import agent_label, workflow_for

    calls = AiCall.objects.filter(is_development=False)
    development = AiCall.objects.filter(is_development=True).aggregate(cost=Sum('cost_usd'), calls=Count('id'))
    totals = calls.aggregate(cost=Sum('cost_usd'), calls=Count('id'), tokens_in=Sum('input_tokens'), tokens_out=Sum('output_tokens'))
    by_deal = (calls.exclude(deal__isnull=True).values('deal_id', 'deal__code', 'deal__company_name', 'deal__ai_soft_limit_usd',
                                                      'deal__ai_hard_limit_usd')
               .annotate(cost=Sum('cost_usd'), calls=Count('id')).order_by('-cost'))
    by_task = calls.values('task_type').annotate(cost=Sum('cost_usd'), calls=Count('id')).order_by('-cost')
    by_month = calls.annotate(month=TruncMonth('created_at')).values('month').annotate(cost=Sum('cost_usd'), calls=Count('id')).order_by('-month')
    return {
        'totals': {'cost': money(totals['cost']), 'calls': totals['calls'], 'inputTokens': totals['tokens_in'] or 0,
                   'outputTokens': totals['tokens_out'] or 0},
        'development': {'cost': money(development['cost']), 'calls': development['calls']},
        'byDeal': [{'dealId': str(r['deal_id']), 'deal': f"{r['deal__code']} {r['deal__company_name']}", 'cost': money(r['cost']),
                    'calls': r['calls'], 'soft': money(r['deal__ai_soft_limit_usd']) if r['deal__ai_soft_limit_usd'] is not None else None,
                    'hard': money(r['deal__ai_hard_limit_usd']) if r['deal__ai_hard_limit_usd'] is not None else None} for r in by_deal],
        'byTask': [{'task': r['task_type'], 'cost': money(r['cost']), 'calls': r['calls']} for r in by_task],
        'byAgent': [{'agent': r.pop('name'), **r} for r in _grouped(calls, 'agent', agent_label)],
        'byWorkflow': [{'workflow': r.pop('name'), **r} for r in _grouped(calls, 'task_type', workflow_for)],
        'byMonth': [{'month': r['month'].strftime('%Y-%m'), 'cost': money(r['cost']), 'calls': r['calls']} for r in by_month],
        'brands': [{'_id': str(o.id), 'name': o.name, 'budgetRules': o.budget_rules or {}}
                   for o in Organization.objects.filter(is_active=True).order_by('name')],
    }


def limit(value, label):
    if value in (None, ''):
        return None
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise ApiError(f'{label} must be a number')
    if amount < 0:
        raise ApiError(f'{label} cannot be negative')
    return amount.quantize(Decimal('0.01'))


@api_view('GET')
def owner_costs(request):
    require_owner(request)
    return JsonResponse(costs_payload())


@api_view('PATCH')
def owner_budget(request, org_id):
    require_owner(request)
    org = Organization.objects.filter(id=org_id).first()
    if org is None:
        raise ApiError('Brand not found', status=404)
    data = read_json(request)
    soft, hard = limit(data.get('dealSoftUsd'), 'Soft limit'), limit(data.get('dealHardUsd'), 'Hard limit')
    if soft is not None and hard is not None and hard < soft:
        raise ApiError('The hard limit must be at least the soft limit')
    rules = {**(org.budget_rules or {}), 'dealSoftUsd': float(soft) if soft is not None else None,
             'dealHardUsd': float(hard) if hard is not None else None,
             'alertEmails': clean_emails(data.get('alertEmails') or [])}
    org.budget_rules = rules
    org.save(update_fields=['budget_rules', 'updated_at'])
    log(request, 'budget.updated', org, 'organization', org.id, rules)
    return JsonResponse({**costs_payload(), 'notice': f'Budget rules saved for {org.name}.'})


@api_view('PATCH')
def owner_deal_budget(request, deal_id):
    require_owner(request)
    deal = Deal.objects.filter(id=deal_id).first()
    if deal is None:
        raise ApiError('Deal not found', status=404)
    data = read_json(request)
    soft, hard = limit(data.get('soft'), 'Soft limit'), limit(data.get('hard'), 'Hard limit')
    if soft is not None and hard is not None and hard < soft:
        raise ApiError('The hard limit must be at least the soft limit')
    with transaction.atomic():
        deal.ai_soft_limit_usd, deal.ai_hard_limit_usd = soft, hard
        deal.save(update_fields=['ai_soft_limit_usd', 'ai_hard_limit_usd', 'updated_at'])
        AuditEvent.objects.create(actor=request.user, organization=deal.organization, deal=deal, action='budget.deal_updated',
                                  object_type='deal', object_id=str(deal.id),
                                  data={'soft': str(soft) if soft is not None else None, 'hard': str(hard) if hard is not None else None})
    return JsonResponse({**costs_payload(), 'notice': f'Budget saved for {deal.code}.'})


# ---- admin: invitations ---------------------------------------------------------------------

INVITE_ROLES = (Membership.Role.BROKER, Membership.Role.ADMIN)


def invite_user(request):
    """Add a broker or administrator to a brand and email them a set-password link (never stored)."""
    from accounts.models import User
    from accounts.passwords import send_link

    data = read_json(request)
    email = str(data.get('email') or '').strip().lower()
    name = ' '.join(str(data.get('fullName') or '').split())[:150]
    role = data.get('role') or Membership.Role.BROKER
    if not EMAIL_RE.match(email):
        raise ApiError('Enter a valid email address')
    if role not in INVITE_ROLES:
        raise ApiError('Role must be broker or admin')
    org = get_org(request, data.get('brandId') or '')
    if role == Membership.Role.ADMIN and user_role(request.user) != 'owner':
        raise ApiError('Only the owner can create administrators', status=403)
    with transaction.atomic():
        user = User.objects.filter(email__iexact=email).first()
        created = user is None
        if created:
            if not name:
                raise ApiError('Full name is required for a new user')
            user = User.objects.create_user(email, password=None, full_name=name)
        elif Membership.objects.filter(user=user, organization=org).exists():
            raise ApiError(f'{email} already belongs to {org.name}', status=409)
        Membership.objects.create(user=user, organization=org, role=role)
    sent = send_link(user, 'invite', request.user, org.name) if created or not user.has_usable_password() else None
    log(request, 'user.invited', org, 'user', user.id, {'email': email, 'role': role, 'new': created,
                                                      'emailStatus': sent.status if sent else 'not needed'})
    if sent is None:
        notice = f'{email} added to {org.name} as {role}. They already have a password, so no link was sent.'
    elif sent.status == 'failed':
        notice = f'{email} added to {org.name}, but the invitation email failed: {sent.error}. Retry from Emails.'
    else:
        notice = f'Invitation sent to {email} ({role}, {org.name}). The link expires; they can ask for a new one.'
    return JsonResponse({'notice': notice, 'userId': str(user.id)}, status=201)


# ---- admin: email detail and manual retry ----------------------------------------------------

def scoped_emails(request):
    deals = scoped_deals(request)
    if user_role(request.user) == 'owner':
        return EmailMessage.objects.filter(Q(deal__in=deals) | Q(deal__isnull=True))
    return EmailMessage.objects.filter(deal__in=deals)


def retry_root(key):
    return key.split(':retry:')[0]


@api_view('GET')
def admin_email(request, email_id):
    e = scoped_emails(request).select_related('deal').filter(id=email_id).first()
    if e is None:
        raise ApiError('Email not found', status=404)
    root = retry_root(e.dedupe_key)
    attempts = EmailMessage.objects.filter(Q(dedupe_key=root) | Q(dedupe_key__startswith=f'{root}:retry:')).order_by('created_at')
    return JsonResponse({'email': {
        '_id': str(e.id), 'kind': e.kind, 'subject': e.subject, 'recipients': e.recipients, 'cc': e.cc or [],
        'status': e.status, 'attempts': e.attempts, 'error': e.error or '', 'bodyHtml': e.body_html, 'bodyText': e.body_text,
        'deal': e.deal.code if e.deal_id else '', 'dealId': str(e.deal_id) if e.deal_id else None,
        'at': e.created_at.isoformat(), 'acceptedAt': e.accepted_at.isoformat() if e.accepted_at else None,
        'retryable': e.status == EmailMessage.Status.FAILED and not e.kind.startswith('password_'),
        'history': [{'_id': str(a.id), 'status': a.status, 'at': a.created_at.isoformat(), 'error': a.error or ''}
                    for a in attempts]}})


@api_view('POST')
def admin_email_retry(request, email_id):
    """Send a failed email again as a new attempt row; the failed row stays as the record of the failure."""
    from operations.email import resend

    e = scoped_emails(request).filter(id=email_id).first()
    if e is None:
        raise ApiError('Email not found', status=404)
    if e.status != EmailMessage.Status.FAILED:
        raise ApiError('Only a failed email can be retried', status=409)
    if e.kind.startswith('password_'):
        raise ApiError('Set-password links are not stored; send a new invitation or reset link instead', status=409)
    if EmailMessage.objects.filter(dedupe_key__startswith=f'{retry_root(e.dedupe_key)}:retry:', created_at__gt=e.created_at).exists():
        raise ApiError('This email was already retried; open the newest attempt', status=409)
    new = resend(e)
    log(request, 'email.retried', e.deal.organization if e.deal_id else None, 'email', new.id, {'retryOf': str(e.id)})
    return JsonResponse({'notice': f'Sent again: {new.status}.' + (f' {new.error}' if new.error else ''), 'emailId': str(new.id)})


# ---- admin: deal registry and production overview ----------------------------------------------

@api_view('GET')
def admin_deals(request):
    qs = scoped_deals(request)
    q = (request.GET.get('q') or '').strip()
    if q:
        qs = qs.filter(Q(code__icontains=q) | Q(company_name__icontains=q) | Q(code_name__icontains=q)
                       | Q(broker__full_name__icontains=q) | Q(broker__email__icontains=q))
    if request.GET.get('brand'):
        qs = qs.filter(organization_id=get_org(request, request.GET['brand']).id)
    if request.GET.get('stage'):
        qs = qs.filter(stage=request.GET['stage'])
    rows = [{**deal_ref(d), 'stage': d.stage, 'industry': d.industry,
             'askingPrice': float(d.asking_price) if d.asking_price else None, 'openPrice': d.price_type == 'open',
             'createdAt': d.created_at.isoformat(), 'updatedAt': d.updated_at.isoformat()}
            for d in qs.order_by('-updated_at')[:500]]
    return JsonResponse({'deals': rows, 'stages': list(Deal.Stage.values),
                         'brands': [{'_id': str(o.id), 'name': o.name} for o in admin_orgs(request)]})


@api_view('GET')
def admin_overview(request):
    deals = scoped_deals(request)
    ids = list(deals.values_list('id', flat=True))
    by_stage = dict(deals.values_list('stage').annotate(n=Count('id')))
    by_brand = list(deals.values('organization__name').annotate(n=Count('id')).order_by('organization__name'))
    since = timezone.now() - timedelta(days=30)
    return JsonResponse({
        'total': len(ids),
        'stages': [{'stage': s, 'count': by_stage.get(s, 0)} for s in Deal.Stage.values],
        'brands': [{'brand': r['organization__name'], 'count': r['n']} for r in by_brand],
        'openFindings': ReviewItem.objects.filter(deal_id__in=ids, status='open').count(),
        'failedJobs': Job.objects.filter(deal_id__in=ids, status__in=[Job.Status.FAILED, Job.Status.BLOCKED]).count(),
        'failedEmails': EmailMessage.objects.filter(deal_id__in=ids, status=EmailMessage.Status.FAILED).count(),
        'createdLast30': deals.filter(created_at__gte=since).count(),
        'launchedLast30': deals.filter(stage='launched', updated_at__gte=since).count(),
    })
