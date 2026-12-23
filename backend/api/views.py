"""JSON API for the React client. Session login with CSRF protection; every deal query is permission-scoped."""
import hashlib
import json
import re
import uuid
from decimal import Decimal, InvalidOperation
from functools import wraps
from pathlib import Path

from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.views.decorators.csrf import ensure_csrf_cookie

from accounts import mfa
from accounts.models import Organization
from dealhack.models import ListingReference
from deals.models import Deal, StoredFile
from deals.permissions import usable_brands, user_role, visible_deals
from interviews.services import generate_initial
from operations.models import AuditEvent

from .serializers import FIRST_CALL_PARTS, serialize_deal, serialize_file, serialize_user

MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # matches Nginx client_max_body_size
UPLOAD_EXTENSIONS = {
    '.pdf', '.doc', '.docx', '.xls', '.xlsx', '.csv', '.txt', '.png', '.jpg', '.jpeg',
    '.mp3', '.m4a', '.mp4', '.mov', '.wav', '.webm', '.pptx',
}
DOMAIN_RE = re.compile(r'^(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$')
UPLOAD_CATEGORIES = {'first_call', 'financial', 'supporting', 'image'}


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


# Database field -> label shown on the React form, so errors say which field to fix.
FIELD_LABELS = {
    'company_name': 'Company name', 'website': 'Website', 'owner_name': 'Seller / owner',
    'owner_email': 'Seller email', 'owner_phone': 'Seller phone', 'industry': 'Business type',
    'description': 'Business description', 'broker_notes': 'Additional information', 'asking_price': 'Asking price',
}


def describe_validation_error(exc):
    if not hasattr(exc, 'error_dict'):
        return ' '.join(exc.messages)
    parts = []
    for field, messages in exc.message_dict.items():
        label = FIELD_LABELS.get(field, field.replace('_', ' ').capitalize())
        text_ = ' '.join(messages)
        parts.append(text_ if field == '__all__' else f'{label}: {text_}')
    return ' '.join(parts)


def api_view(*methods, auth=True):
    """Method check, sign-in check and uniform {'error': ...} responses."""
    def decorate(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if request.method not in methods:
                return JsonResponse({'error': 'Method not allowed'}, status=405)
            if auth and not request.user.is_authenticated:
                return JsonResponse({'error': 'Please sign in'}, status=401)
            try:
                return view(request, *args, **kwargs)
            except ApiError as exc:
                return JsonResponse({'error': str(exc)}, status=exc.status)
            except ValidationError as exc:
                return JsonResponse({'error': describe_validation_error(exc)}, status=400)
        return wrapper
    return decorate


def read_json(request):
    try:
        data = json.loads(request.body or b'{}')
    except ValueError:
        raise ApiError('Request body is not valid JSON')
    if not isinstance(data, dict):
        raise ApiError('Request body must be a JSON object')
    return data


def text(data, key, required=False, label=None):
    value = data.get(key)
    value = '' if value is None else str(value).strip()
    if required and not value:
        raise ApiError(f'{label or key} is required')
    return value


def amount(value, label):
    if value in (None, ''):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise ApiError(f'{label} must be a number')
    if number <= 0:
        raise ApiError(f'{label} must be greater than zero')
    return number


def normalize_website(raw):
    """Accept 'ecommerce.com', 'www.ecommerce.com' or a full URL; store the bare domain (plus any path)."""
    value = (raw or '').strip()
    if not value:
        return ''
    from deals.website import without_tracking

    value = without_tracking(value)  # no scheme, 'www.', fragment or tracking parameters (D103)
    host = value.split('/', 1)[0].split('?', 1)[0].lower()
    if not DOMAIN_RE.match(host):
        raise ApiError('Website: enter a domain such as ecommerce.com')
    return host + value[len(host):]


# Per-category upload rules (prototype G1.6.2): size per file and number of live files per deal.
UPLOAD_LIMITS = {
    'first_call': (25, 10), 'financial': (25, 30), 'supporting': (25, 30), 'image': (10, 40),
}


def save_upload(deal, upload, category, user=None, seller=False):
    """Validate and store one uploaded file privately with its SHA-256; returns the StoredFile.

    Rejects empty files, files over the category's size limit, a category that is full, and a file whose
    content (SHA-256) is already on the deal. A picture (category 'image') is checked and saved again without its
    metadata (collateral.images.clean_picture); the same picture uploaded again returns the file already on the deal,
    marked `reused`, so it can be placed again."""
    from collateral.images import ImageError, clean_picture

    ext = Path(upload.name).suffix.lower()
    if ext not in UPLOAD_EXTENSIONS:
        raise ApiError(f'File type {ext or "(none)"} is not allowed')
    if not upload.size:
        raise ApiError(f'{Path(upload.name).name} is empty')
    max_mb, max_count = UPLOAD_LIMITS.get(category, (25, 30))
    if upload.size > min(max_mb * 1024 * 1024, MAX_UPLOAD_BYTES):
        raise ApiError(f'File is larger than {max_mb} MB')
    live = deal.files.filter(deleted_at__isnull=True)
    picture, mime_type, size = None, (upload.content_type or 'application/octet-stream')[:120], upload.size
    if category == 'image':
        try:
            picture, mime_type = clean_picture(b''.join(upload.chunks()), ext)
        except ImageError as exc:
            raise ApiError(str(exc))
        size = len(picture)
        same = live.filter(category=category, sha256=hashlib.sha256(picture).hexdigest()).first()
        if same:
            same.reused = True
            return same
    if live.filter(category=category, storage_key__isnull=False).count() >= max_count:
        raise ApiError(f'This deal already has {max_count} {category.replace("_", " ")} files. Remove one first.')
    storage_key = f'deals/{deal.id}/{uuid.uuid4().hex}{ext}'
    target = Path(settings.PRIVATE_MEDIA_ROOT) / storage_key
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    with open(target, 'wb') as out:
        for chunk in ([picture] if picture is not None else upload.chunks()):
            digest.update(chunk)
            out.write(chunk)
    duplicate = live.filter(sha256=digest.hexdigest()).first()
    if duplicate:
        target.unlink(missing_ok=True)
        raise ApiError(f'This file is already on the deal as "{duplicate.original_name}"', status=409)
    try:
        with transaction.atomic():
            stored = StoredFile.objects.create(
                deal=deal, category=category, original_name=Path(upload.name).name[:255], storage_key=storage_key,
                mime_type=mime_type, size_bytes=size,
                sha256=digest.hexdigest(), uploaded_by=user, uploaded_by_seller=seller,
            )
            AuditEvent.objects.create(
                actor=user, organization=deal.organization, deal=deal, action='file.uploaded', object_type='file',
                object_id=str(stored.id), data={'category': category, 'by_seller': seller},
            )
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return stored


SAFE_METHODS = ('GET', 'HEAD', 'OPTIONS')


def can_edit(user, deal):
    """The owner reviews deals read-only (prototype: 'Owner read-only review'); brokers and brand
    administrators who can see a deal can change it. An owner who is the deal's own broker can edit it."""
    return user_role(user) != 'owner' or deal.broker_id == user.id


def get_deal(request, deal_id):
    qs = Deal.objects.select_related('organization', 'broker')
    deal = visible_deals(request.user, qs).filter(id=deal_id).first()
    if deal is None:
        raise ApiError('Deal not found', status=404)
    if request.method not in SAFE_METHODS and not can_edit(request.user, deal):
        raise ApiError('The owner reviews deals read-only. Ask the broker or a brand administrator to make changes.',
                       status=403)
    return deal


def audit(request, action, deal, data=None):
    AuditEvent.objects.create(
        actor=request.user, organization=deal.organization, deal=deal, action=action,
        object_type='deal', object_id=str(deal.id), data=data or {},
    )


# ---- auth -------------------------------------------------------------------

@ensure_csrf_cookie
@api_view('GET', auth=False)
def me(request):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'Not signed in', 'user': None}, status=401)
    return JsonResponse({'user': serialize_user(request.user)})


@api_view('POST', auth=False)
def login_view(request):
    data = read_json(request)
    email, password = text(data, 'email', True, 'Email'), str(data.get('password') or '')
    user = authenticate(request, email=email, password=password)
    if user is None:
        raise ApiError('Incorrect email or password', status=401)
    if user.mfa_enabled:
        code = str(data.get('code') or '').strip()
        if not code:
            return JsonResponse({'error': 'Enter the 6-digit code from your authenticator app', 'mfaRequired': True}, status=401)
        if not mfa.verify(user, code):
            return JsonResponse({'error': 'That code is not valid. Try the newest code.', 'mfaRequired': True}, status=401)
    login(request, user)
    return JsonResponse({'user': serialize_user(user)})


@api_view('POST')
def mfa_setup(request):
    # While two-factor sign-in is on, a new key needs a current code: a stolen session cannot swap the second factor.
    if request.user.mfa_enabled and not mfa.verify(request.user, read_json(request).get('code')):
        raise ApiError('A valid current code is required to set up a new authenticator key')
    secret, url = mfa.start_setup(request.user)
    return JsonResponse({'secret': secret, 'otpauthUrl': url, 'qr': mfa.qr_data_uri(url)})


@api_view('POST')
def mfa_enable(request):
    if not mfa.enable(request.user, read_json(request).get('code')):
        raise ApiError("That code doesn't match this key. Scan the new QR code (delete any older DealHack entry in your app), make sure your device's time is set automatically, or start setup again.")
    AuditEvent.objects.create(actor=request.user, action='mfa.enabled', object_type='user', object_id=str(request.user.id))
    return JsonResponse({'user': serialize_user(request.user)})


@api_view('POST')
def mfa_disable(request):
    if not mfa.verify(request.user, read_json(request).get('code')):
        raise ApiError('A valid current code is required to turn off two-factor sign-in')
    mfa.disable(request.user)
    AuditEvent.objects.create(actor=request.user, action='mfa.disabled', object_type='user', object_id=str(request.user.id))
    return JsonResponse({'user': serialize_user(request.user)})


@api_view('POST', auth=False)
def logout_view(request):
    logout(request)
    return JsonResponse({'ok': True})




@api_view('POST', auth=False)
def password_forgot(request):
    """Always answers the same way, so it does not reveal which emails have accounts."""
    from accounts.models import User
    from accounts.passwords import send_link

    email = text(read_json(request), 'email', True, 'Email').lower()
    user = User.objects.filter(email__iexact=email, is_active=True).first()
    if user is not None:
        send_link(user, 'reset')
        AuditEvent.objects.create(actor=None, action='password.reset_requested', object_type='user', object_id=str(user.id))
    return JsonResponse({'ok': True, 'notice': 'If that email has an account, a reset link is on its way. It expires in 72 hours.'})


@api_view('GET', 'POST', auth=False)
def password_reset(request, uid, token):
    """GET checks the link; POST sets the new password (Django's password validators apply)."""
    from django.contrib.auth.password_validation import validate_password

    from accounts.passwords import user_from_token

    user = user_from_token(uid, token)
    if user is None:
        raise ApiError('This link is invalid or has expired. Ask for a new one.', status=410)
    if request.method == 'GET':
        return JsonResponse({'ok': True, 'email': user.email})
    password = str(read_json(request).get('password') or '')
    validate_password(password, user)
    user.set_password(password)
    user.save(update_fields=['password'])
    AuditEvent.objects.create(actor=user, action='password.reset', object_type='user', object_id=str(user.id))
    return JsonResponse({'ok': True, 'notice': 'Password saved. Sign in with your new password.'})


# ---- deals ------------------------------------------------------------------

def deal_code(organization):
    """Brand initials plus a running number, e.g. WC-0001."""
    prefix = ''.join(ch for ch in organization.name if ch.isupper())[:4] or organization.slug[:2].upper()
    numbers = [int(m.group(1)) for c in Deal.objects.filter(code__startswith=f'{prefix}-').values_list('code', flat=True)
               if (m := re.fullmatch(rf'{re.escape(prefix)}-(\d+)', c))]
    return f'{prefix}-{max(numbers, default=0) + 1:04d}'


NO_BRAND_ACCESS = ("Your account isn't linked to an active brokerage brand, so you can't create deals. "
                   'Ask your administrator to restore access.')


def brand_for_new_deal(user, brand):
    """The brand (Organization) a new deal goes into, chosen among the brands this user may use. The error says
    why a brand is refused: unknown, switched off, or not one of the user's brands (listing the ones they have)."""
    allowed = usable_brands(user)
    organization = allowed.filter(name=brand).first()
    if organization is not None:
        return organization
    if not Organization.objects.filter(name=brand).exists():
        raise ApiError(f'Unknown brokerage brand: {brand}')
    if not Organization.objects.filter(name=brand, is_active=True).exists():
        raise ApiError(f'{brand} is switched off and takes no new deals.')
    names = list(allowed.values_list('name', flat=True))
    if not names:
        raise ApiError(NO_BRAND_ACCESS, status=403)
    raise ApiError(f"Your account can't create deals for {brand}. You can use: {', '.join(names)}.", status=403)


@api_view('GET', 'POST')
def deals(request):
    if request.method == 'GET':
        qs = visible_deals(request.user, Deal.objects.select_related('organization', 'broker')).order_by('-updated_at')
        return JsonResponse({'deals': [serialize_deal(d) for d in qs]})

    data = read_json(request)
    brand = text(data, 'brand', True, 'Brokerage brand')
    organization = brand_for_new_deal(request.user, brand)

    open_price = bool(data.get('openPrice'))
    asking_price = None if open_price else amount(data.get('askingPrice'), 'Asking price')
    earnings = amount(data.get('earnings'), 'Reported earnings')
    notes = text(data, 'initialNotes')

    deal = Deal(
        organization=organization, broker=request.user,
        company_name=text(data, 'companyName', True, 'Company name'),
        website=normalize_website(text(data, 'website')),
        owner_name=text(data, 'sellerName', True, 'Seller name'),
        owner_email=text(data, 'sellerEmail', True, 'Seller email'),
        owner_phone=text(data, 'sellerPhone') or None,
        industry=text(data, 'businessType', True, 'Business type'),
        description=text(data, 'description', True, 'Business description'),
        broker_notes=notes or None,
        price_type='open' if open_price else ('fixed' if asking_price else None),
        asking_price=asking_price,
        reported_earnings=earnings,
    )
    first_call = data.get('firstCall') if isinstance(data.get('firstCall'), dict) else {}

    for attempt in range(5):  # retry if another request took the same deal code
        try:
            with transaction.atomic():
                deal.code = deal_code(organization)
                deal.full_clean()
                deal.save()
                generate_initial(deal)
                for part, label in FIRST_CALL_PARTS.items():
                    value = text(first_call, part)
                    if not value:
                        continue
                    StoredFile.objects.create(
                        deal=deal, category='first_call', original_name=label, uploaded_by=request.user,
                        link_url=value[:1000] if part == 'link' else None,
                        text_content=None if part == 'link' else value,
                    )
                audit(request, 'deal.created', deal, {'code': deal.code})
            break
        except IntegrityError:
            deal.id = uuid.uuid4()
            if attempt == 4:
                raise ApiError('Could not create the deal, please try again', status=409)
    call_id = str(data.get('fathomCall') or '').strip()
    if call_id:  # "Create deal folder" on the Meetings page: the call becomes this deal's first-call material
        from deals import fathom
        from deals.models import CallRecord

        record = CallRecord.objects.filter(id=call_id if re.fullmatch(r'[0-9a-f-]{36}', call_id) else None,
                                           user=request.user).first()
        if record is not None:
            fathom.file_to(record, deal, actor=request.user)
    from interviews.prefill import schedule

    # After the deal and its first-call notes are committed: company-specific questions and suggested answers.
    schedule(deal.interviews.order_by('-created_at').first())
    deal.refresh_from_db()
    return JsonResponse({'deal': serialize_deal(deal, detail=True)}, status=201)


INTAKE_FIELDS = {  # React key -> (model field, label, required)
    'companyName': ('company_name', 'Company name', True), 'sellerName': ('owner_name', 'Seller name', True),
    'sellerEmail': ('owner_email', 'Seller email', True), 'sellerPhone': ('owner_phone', 'Seller phone', False),
    'businessType': ('industry', 'Business type', True), 'description': ('description', 'Business description', True),
    'initialNotes': ('broker_notes', 'Additional information', False),
    'descriptor': ('descriptor', 'Anonymous descriptor', False),
}
MAX_ANONYMITY_TERMS = 30


@api_view('GET', 'PATCH')
def deal_detail(request, deal_id):
    deal = get_deal(request, deal_id)
    if request.method == 'GET':
        return JsonResponse({'deal': serialize_deal(deal, detail=True)})
    # Edit the intake after creation. Only the keys sent change; the brand and deal code never change here.
    data, changed = read_json(request), []
    for key, (field, label, required) in INTAKE_FIELDS.items():
        if key in data:
            value = text(data, key, required, label) or (None if deal._meta.get_field(field).null else '')
            if (getattr(deal, field) or None) != (value or None):
                setattr(deal, field, value)
                changed.append(key)
    if 'website' in data:
        website = normalize_website(text(data, 'website'))
        if website != (deal.website or ''):
            deal.website, changed = website, changed + ['website']
    if 'openPrice' in data or 'askingPrice' in data:
        open_price = bool(data.get('openPrice', deal.price_type == 'open'))
        asking = None if open_price else amount(data.get('askingPrice', deal.asking_price), 'Asking price')
        price_type = 'open' if open_price else ('fixed' if asking else None)
        if (price_type, asking) != (deal.price_type, deal.asking_price):
            deal.price_type, deal.asking_price, changed = price_type, asking, changed + ['askingPrice']
    if 'isSynthetic' in data:  # a demonstration deal: labelled on every CIM page, never launched
        if deal.is_synthetic != (data['isSynthetic'] is True):
            deal.is_synthetic, changed = data['isSynthetic'] is True, changed + ['isSynthetic']
    if 'anonymityTerms' in data:
        terms = data.get('anonymityTerms')
        if isinstance(terms, str):
            terms = terms.replace('\n', ',').split(',')
        if not isinstance(terms, list):
            raise ApiError('anonymityTerms must be a list of words or phrases')
        cleaned = []
        for term in terms:
            term = ' '.join(str(term).split())[:80]
            if len(term) >= 2 and term.lower() not in {t.lower() for t in cleaned}:
                cleaned.append(term)
        if len(cleaned) > MAX_ANONYMITY_TERMS:
            raise ApiError(f'At most {MAX_ANONYMITY_TERMS} distinctive terms')
        if cleaned != (deal.anonymity_terms or []):
            deal.anonymity_terms, changed = cleaned, changed + ['anonymityTerms']
    if 'earnings' in data:
        earnings = amount(data.get('earnings'), 'Reported earnings')
        if earnings != deal.reported_earnings:
            deal.reported_earnings, changed = earnings, changed + ['earnings']
    if changed:
        deal.full_clean()
        deal.save()
        audit(request, 'deal.intake_edited', deal, {'fields': changed})
    deal.refresh_from_db()
    notice = ('Saved. Regenerate the interview if the business type or description changed.' if changed
              else 'Nothing changed.')
    return JsonResponse({'deal': serialize_deal(deal, detail=True), 'changed': changed, 'notice': notice})


@api_view('GET')
def deal_duplicates(request):
    """Deals the user can see with the same company name or website (warning before creating a deal)."""
    name = (request.GET.get('name') or '').strip()
    try:
        website = normalize_website(request.GET.get('website') or '')
    except ApiError:
        website = ''
    if not name and not website:
        return JsonResponse({'duplicates': []})
    from django.db.models import Q

    query = Q()
    if name:
        query |= Q(company_name__iexact=name)
    if website:
        query |= Q(website__iexact=website)
    qs = visible_deals(request.user, Deal.objects.select_related('organization', 'broker')).filter(query)
    return JsonResponse({'duplicates': [{'_id': str(d.id), 'code': d.code, 'companyName': d.company_name,
                                         'website': d.website, 'brand': d.organization.name,
                                         'brokerName': d.broker.full_name or d.broker.email} for d in qs[:10]]})


@api_view('POST')
def interview_regenerate(request, deal_id):
    from interviews.prefill import BUSY, busy, schedule
    from interviews.services import regenerate

    deal = get_deal(request, deal_id)
    interview = deal.interviews.order_by('-created_at').first()
    if interview is None:
        raise ApiError('This deal has no interview yet', status=404)
    if busy(interview):
        raise ApiError(BUSY, status=409)
    try:
        kept, total = regenerate(interview)
    except ValueError as exc:
        raise ApiError(str(exc), status=409)
    audit(request, 'interview.regenerated', deal, {'kept': kept, 'total': total})
    job = schedule(interview)
    deal.refresh_from_db()
    notice = f'Interview regenerated: {total} questions, {kept} earlier answers kept.'
    if job is not None:
        notice += ' AI suggestions are drafted again from the intake and first-call notes.'
    return JsonResponse({'deal': serialize_deal(deal, detail=True), 'notice': notice})


@api_view('GET')
def deal_stats(request):
    qs = visible_deals(request.user, Deal.objects.all())
    return JsonResponse({
        'total': qs.count(),
        'submitted': qs.filter(interviews__status='submitted').distinct().count(),
        'listingApproved': qs.filter(listing_versions__status='approved').distinct().count(),
        'awaiting': qs.filter(interviews__status__in=['sent', 'in_progress']).distinct().count(),
    })


@api_view('POST')
def deal_files(request, deal_id):
    deal = get_deal(request, deal_id)
    upload = request.FILES.get('file')
    if upload is None:
        raise ApiError('No file was sent')
    category = request.POST.get('category') or 'supporting'
    if category not in UPLOAD_CATEGORIES:
        raise ApiError(f'Unsupported file category: {category}')
    stored = save_upload(deal, upload, category, user=request.user)
    notice = None
    if getattr(stored, 'reused', False):
        notice = f'This picture is already on the deal as "{stored.original_name}"; that copy is used.'
    elif category == 'financial' and Path(upload.name).suffix.lower() in ('.xlsx', '.csv', '.pdf'):
        from deals.financials import import_statement

        notice = import_statement(deal, stored, request.user)
    deal.refresh_from_db()
    payload = {'file': serialize_file(stored), 'deal': serialize_deal(deal, detail=True)}
    if category == 'image':
        # The interview editor lays out a picture block from its upright size before the block is saved.
        from collateral.images import picture_size

        size = picture_size(stored)
        if size:
            payload['picture'] = {'_id': str(stored.id), 'width': size[0], 'height': size[1]}
    if notice:
        payload['notice'] = notice
    return JsonResponse(payload, status=200 if getattr(stored, 'reused', False) else 201)


# ---- listing references -----------------------------------------------------

def require_reference_access(user):
    if not (user.is_staff or user_role(user) in ('admin', 'owner')):
        raise ApiError('Listing examples are available to administrators and owners', status=403)


def positive_int(raw, default, upper):
    return max(1, min(upper, int(raw))) if str(raw).isdigit() else default


@api_view('GET')
def listing_references(request):
    require_reference_access(request.user)
    page = positive_int(request.GET.get('page', '1'), 1, 100)
    limit = positive_int(request.GET.get('limit', '12'), 12, 50)
    q = request.GET.get('q', '').strip()[:80]
    tier = request.GET.get('tier', '')
    rows = ListingReference.objects.all()
    if q:
        rows = rows.filter(email_subject__icontains=q)
    if tier in ('Diamond', 'Showcase'):
        rows = rows.filter(data__bbs__tierFromSource=tier)
    total = rows.count()
    examples = []
    for row in rows[(page - 1) * limit:page * limit]:
        record = dict(row.data)
        record.pop('sourceText', None)
        record.pop('sourceParagraphs', None)
        examples.append(record)
    return JsonResponse({'total': total, 'page': page, 'limit': limit, 'examples': examples})


@api_view('GET')
def listing_reference(request, reference_id):
    require_reference_access(request.user)
    row = ListingReference.objects.filter(reference_id=reference_id).first()
    if row is None:
        raise ApiError('Listing example not found', status=404)
    return JsonResponse({'example': row.data})


def not_connected(request, path=''):
    return JsonResponse({'error': 'This feature is not connected to the Django backend yet.'}, status=501)


REMOVABLE_CATEGORIES = UPLOAD_CATEGORIES


def file_in_use(stored):
    """Why a file cannot be removed, or None: it backs a financial figure or add-back, a research finding or a
    tier override, so removing it would leave an approval without its evidence."""
    from collateral.models import ListingInfo
    from deals.models import FinancialLine, ResearchItem

    if FinancialLine.objects.filter(source_file=stored).exists():
        return 'It is the source or add-back evidence for a financial figure. Replace it in the financial review first.'
    if ResearchItem.objects.filter(source_file=stored).exists():
        return 'It is the source of a research finding. Remove or change that finding first.'
    if ListingInfo.objects.filter(override_evidence=stored).exists():
        return 'It is the evidence for a listing tier override.'
    from interviews.models import Question

    if Question.objects.filter(attachment=stored).exists():
        return 'It is a picture in the Seller Interview. Remove the picture from the interview first.'
    return None


@api_view('GET', 'DELETE')
def deal_file(request, deal_id, file_id):
    """GET downloads the file; DELETE removes an uploaded file from the deal (soft delete, kept for the audit)."""
    from django.utils import timezone

    from .interview_views import stored_file_response

    deal = get_deal(request, deal_id)
    stored = StoredFile.objects.filter(id=file_id, deal=deal, deleted_at__isnull=True).first()
    if stored is None:
        raise ApiError('File not found', status=404)
    if request.method == 'GET':
        return stored_file_response(stored)
    if stored.category not in REMOVABLE_CATEGORIES or not stored.storage_key:
        raise ApiError('Generated files cannot be removed here', status=409)
    reason = file_in_use(stored)
    if reason:
        raise ApiError(f'{stored.original_name} cannot be removed. {reason}', status=409)
    stored.deleted_at = timezone.now()
    stored.save(update_fields=['deleted_at', 'updated_at'])
    if stored.category == StoredFile.Category.IMAGE and stored.cim_use:
        from collateral.images import mark_emptied

        mark_emptied(deal, stored.cim_use, True)  # the broker deleted a placed picture: the CIM leaves its place empty (D93)
    AuditEvent.objects.create(actor=request.user, organization=deal.organization, deal=deal, action='file.removed',
                              object_type='file', object_id=str(stored.id),
                              data={'name': stored.original_name, 'category': stored.category})
    deal.refresh_from_db()
    return JsonResponse({'deal': serialize_deal(deal, detail=True), 'notice': f'{stored.original_name} removed.'})
