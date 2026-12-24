"""Fathom calls (D54): the broker's own connection (Preferences > Connections), the Meetings page and the webhook
Fathom calls when a new call is ready (deals.fathom)."""
import json
import re

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from deals import fathom
from deals.models import CallRecord, FathomConnection

from .serializers import iso
from .views import ApiError, api_view, get_deal, read_json


def connection_status(user):
    connection = FathomConnection.objects.filter(user=user).first()
    return {'connected': connection is not None, 'webhook': bool(connection and connection.webhook_id),
            'autoCreate': bool(connection and connection.auto_create),
            'lastSyncedAt': iso(connection.last_synced_at) if connection else None,
            'lastError': (connection.last_error or '') if connection else '',
            'teamDomains': list(connection.team_domains or []) if connection else [],
            'webhookAvailable': bool(fathom._webhook_url(FathomConnection(user=user)))}


@api_view('GET', 'PUT', 'PATCH', 'DELETE')
def fathom_connection(request):
    """The signed-in broker's own Fathom connection. The key is never sent back."""
    if request.method == 'PUT':
        data = read_json(request)
        try:
            fathom.connect(request.user, data.get('apiKey'), data.get('autoCreate'))
        except fathom.FathomError as exc:
            raise ApiError(str(exc), status=exc.status)
    elif request.method == 'PATCH':
        connection = FathomConnection.objects.filter(user=request.user).first()
        if connection is None:
            raise ApiError('Connect your Fathom account first', status=404)
        data, fields = read_json(request), []
        if 'autoCreate' in data:
            connection.auto_create = bool(data['autoCreate'])
            fields.append('auto_create')
        if 'teamDomains' in data:
            connection.team_domains = clean_domains(data['teamDomains'])
            fields.append('team_domains')
        if fields:
            connection.save(update_fields=fields + ['updated_at'])
    elif request.method == 'DELETE':
        fathom.disconnect(request.user)
    return JsonResponse({'fathom': connection_status(request.user)})


@api_view('POST')
def fathom_sync(request):
    """Import past calls: the broker's calls of the last 30 days."""
    connection = FathomConnection.objects.filter(user=request.user).first()
    if connection is None:
        raise ApiError('Connect your Fathom account first', status=404)
    try:
        imported = fathom.sync(connection, since=timezone.now() - fathom.FIRST_SYNC)
    except fathom.FathomError as exc:
        raise ApiError(str(exc), status=exc.status)
    return JsonResponse({'imported': imported, 'fathom': connection_status(request.user)})


DOMAIN = re.compile(r'^(?=.{3,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$')


def clean_domains(values):
    """The broker's team domains (D61): lower case, no duplicates, free-mail domains left out, at most TEAM_LIMIT."""
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        raise ApiError('teamDomains must be a list of email domains')
    domains = []
    for value in values:
        domain = value.strip().lower().lstrip('@')
        if not DOMAIN.match(domain):
            raise ApiError(f'"{value.strip()}" is not an email domain (for example websiteclosers.com)')
        if domain not in fathom.FREE_MAIL and domain not in domains:
            domains.append(domain)
    if len(domains) > fathom.TEAM_LIMIT:
        raise ApiError(f'Add at most {fathom.TEAM_LIMIT} team domains')
    return domains


def _booking_id(record):
    try:
        return str(record.booking.id)
    except ObjectDoesNotExist:
        return None


def serialize_call(record):
    deal = record.deal
    return {'_id': str(record.id), 'title': record.title, 'startedAt': iso(record.started_at),
            'endedAt': iso(record.ended_at), 'state': record.state, 'externals': fathom.externals(record),
            'sellerSide': fathom.sellers(record), 'summary': (record.summary or '')[:4000],
            'hasTranscript': bool(record.transcript), 'shareUrl': record.share_url or '',
            'deal': {'_id': str(deal.id), 'code': deal.code, 'company': deal.company_name} if deal else None,
            'bookingId': _booking_id(record),
            # Suggestions for "Create deal folder": the company from the attendee's work domain (or the title).
            'company': fathom._company(record), 'website': next(
                (fathom._domain(p['email']) for p in fathom.sellers(record) if fathom._domain(p['email'])), '')}


@api_view('GET')
def meetings_list(request):
    """The signed-in broker's own calls; calls marked "Not a seller call" are left out."""
    records = CallRecord.objects.filter(user=request.user).exclude(state=CallRecord.State.DISMISSED) \
        .select_related('deal', 'booking').order_by('-started_at', '-created_at')[:200]
    from deals import bookings
    from deals.models import MeetingBooking

    booked = (MeetingBooking.objects.filter(user=request.user, status='scheduled').select_related('deal', 'call')
              .order_by('starts_at')[:300])
    return JsonResponse({'meetings': [serialize_call(r) for r in records], 'fathom': connection_status(request.user),
                         'bookings': [bookings.serialize(b) for b in booked],
                         'skippedCalls': fathom.skipped_calls(request.user)})


def own_call(user, record_id):
    record = CallRecord.objects.filter(id=record_id, user=user).select_related('deal').first()
    if record is None:
        raise ApiError('Call not found', status=404)
    return record


@api_view('POST')
def meeting_file(request, record_id):
    """Add the call to one of the broker's deals."""
    record = own_call(request.user, record_id)
    deal = get_deal(request, read_json(request).get('dealId'))
    if record.deal_id and record.deal_id != deal.id:
        fathom.unfile(record, actor=request.user)  # a move: the call's file leaves the old deal
    fathom.file_to(record, deal, actor=request.user)
    return JsonResponse({'meeting': serialize_call(record)})


@api_view('POST')
def meeting_unfile(request, record_id):
    """Remove from deal: the call waits on Meetings again."""
    record = own_call(request.user, record_id)
    fathom.unfile(record, actor=request.user)
    return JsonResponse({'meeting': serialize_call(record)})


@api_view('POST')
def meeting_dismiss(request, record_id):
    """Not a seller call: hidden from the Meetings page."""
    record = own_call(request.user, record_id)
    record.state = CallRecord.State.DISMISSED
    record.save(update_fields=['state', 'updated_at'])
    return JsonResponse({'ok': True})


@csrf_exempt
@api_view('POST', auth=False)
def fathom_webhook(request, connection_id):
    """Fathom's "new meeting content ready" delivery for one broker's connection; accepted only with a valid recent
    signature (deals.fathom.verify)."""
    connection = FathomConnection.objects.filter(id=connection_id).select_related('user').first()
    if connection is None:
        raise ApiError('Unknown connection', status=404)
    if not connection.user.is_active:  # a deactivated broker's calls are not imported (review I7)
        return JsonResponse({'ok': True})
    if not fathom.verify(connection, request.headers, request.body):
        raise ApiError('Invalid signature', status=401)
    try:
        meeting = json.loads(request.body or b'{}')
    except ValueError:
        raise ApiError('Request body is not valid JSON')
    if isinstance(meeting, dict):
        fathom.ingest(connection, meeting)
    return JsonResponse({'ok': True})


# Deal folders (Jason: "all the deals in folders so they can see their fathoms, seller interview, CIM and all content").
FOLDER_SECTIONS = [  # (key, label, StoredFile categories), in the order a deal produces them
    ('first_call', 'Calls & first-call files', ('first_call',)),
    ('interview', 'Seller interview', ('interview',)),
    ('financial', 'Financial statements', ('financial',)),
    ('supporting', 'Supporting documents', ('supporting',)),
    ('cim', 'CIM (PowerPoint and PDF)', ('cim_pptx', 'cim_pdf')),
    ('listing', 'Listing content and admin form', ('listing', 'admin_form')),
    ('qa', 'Buyer Q&A pack', ('qa_pack',)),
    ('image', 'Pictures', ('image',)),
    ('voice', 'Voice notes', ('voice_note',)),
]


@api_view('GET')
def folder_list(request):
    """All folders (D72): every deal the user can see, with its call and file counts and its last activity."""
    from django.db.models import Count, Max, Q

    from deals.models import Deal
    from deals.permissions import visible_deals

    qs = visible_deals(request.user, Deal.objects.select_related('broker', 'organization')).annotate(
        n_calls=Count('calls', distinct=True),
        n_files=Count('files', filter=Q(files__deleted_at__isnull=True), distinct=True),
        last_file=Max('files__created_at')).order_by('-updated_at')
    return JsonResponse({'folders': [{
        '_id': str(d.id), 'code': d.code, 'company': d.company_name, 'brand': d.organization.name,
        'broker': d.broker.full_name, 'calls': d.n_calls, 'files': d.n_files,
        'updatedAt': iso(max(x for x in (d.updated_at, d.last_file) if x))} for d in qs]})


@api_view('GET')
def deal_folder(request, deal_id):
    """Everything the deal has, in one place: its calls, first-call notes, the interview and the files by kind."""
    return JsonResponse({'folder': folder_payload(get_deal(request, deal_id))})


def folder_payload(deal):
    """The deal's folder: its calls, first-call notes, the interview and the files by kind (also the ZIP's source)."""
    from deals.models import StoredFile

    from .serializers import serialize_file

    files = list(StoredFile.objects.filter(deal=deal, deleted_at__isnull=True).select_related('uploaded_by')
                 .order_by('-created_at'))
    sections = [{'key': key, 'label': label, 'files': [serialize_file(f) for f in files
                                                         if f.category in categories and f.storage_key]}
                for key, label, categories in FOLDER_SECTIONS]
    notes = [{'_id': str(f.id), 'name': f.original_name or 'Note', 'link': f.link_url or '',
              'text': (f.text_content or '')[:600], 'createdAt': iso(f.created_at)}
             for f in files if f.category == 'first_call' and not f.storage_key]
    interview = deal.interviews.order_by('-created_at').first()
    calls = [serialize_call(r) for r in deal.calls.select_related('deal').order_by('-started_at', '-created_at')]
    return {
        'deal': {'_id': str(deal.id), 'code': deal.code, 'company': deal.company_name, 'broker': deal.broker.full_name,
                 'brand': deal.organization.name},
        'calls': calls, 'notes': notes, 'sections': sections,
        'interview': {'status': interview.status, 'version': interview.version,
                      'download': f'/deals/{deal.id}/interview.docx'} if interview else None}


@api_view('GET')
def deal_folder_zip(request, deal_id):
    """D75: the deal's folder as a ZIP, the same tree the browser writes into the user's DealHack folder."""
    from django.http import HttpResponse

    from deals.folder_export import folder_zip

    deal = get_deal(request, deal_id)
    data, name = folder_zip(deal, folder_payload(deal))
    response = HttpResponse(data, content_type='application/zip')
    response['Content-Disposition'] = f'attachment; filename="{name}"'
    return response


# ---- meeting reservations (D69) ------------------------------------------------------------------------

def _own_booking(user, booking_id):
    from deals.models import MeetingBooking

    booking = MeetingBooking.objects.filter(id=booking_id, user=user).select_related('deal', 'user').first()
    if booking is None:
        raise ApiError('Meeting not found', status=404)
    return booking


@api_view('POST')
def booking_create(request):
    """Book a call with a seller; a deal is optional (a prospect may have none yet)."""
    from deals import bookings

    data = read_json(request)
    deal = get_deal(request, data['dealId']) if data.get('dealId') else None
    try:
        booking = bookings.create(request.user, deal, data)
    except bookings.BookingError as exc:
        raise ApiError(str(exc))
    body = {'booking': bookings.serialize(booking)}
    if getattr(booking, 'calendar_error', ''):  # D108: the calendar refused; DealHack emailed the invitation instead
        body['notice'] = f'Meeting booked and the invitation emailed: your calendar refused the event ({booking.calendar_error.rstrip(".")}).'
    return JsonResponse(body, status=201)


@api_view('GET')
def booking_ics(request, booking_id):
    """The booking's calendar file, for the broker to add to the calendar Fathom records from."""
    from django.http import HttpResponse

    from deals import bookings

    booking = _own_booking(request.user, booking_id)
    response = HttpResponse(bookings.ics(booking, bookings.organizer(booking)), content_type='text/calendar; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="meeting.ics"'
    return response


@api_view('POST')
def booking_resend(request, booking_id):
    """Send a booked meeting's failed invitation again (after the email settings were fixed)."""
    from deals import bookings

    booking = _own_booking(request.user, booking_id)
    if not bookings.resend_failed(booking):
        raise ApiError('The invitation did not fail, so there is nothing to send again', status=409)
    return JsonResponse({'booking': bookings.serialize(booking)})


@api_view('PATCH')
def booking_update(request, booking_id):
    from deals import bookings

    booking = _own_booking(request.user, booking_id)
    if booking.status != 'scheduled':
        raise ApiError('This meeting was cancelled', status=409)
    try:
        bookings.update(booking, read_json(request))
    except bookings.BookingError as exc:
        raise ApiError(str(exc))
    return JsonResponse({'booking': bookings.serialize(booking)})


@api_view('POST')
def booking_cancel(request, booking_id):
    from deals import bookings

    booking = _own_booking(request.user, booking_id)
    if booking.status == 'scheduled':
        try:
            bookings.cancel(booking)
        except bookings.BookingError as exc:
            raise ApiError(str(exc))
    return JsonResponse({'booking': bookings.serialize(booking)})


# ---- call services a booking creates its meeting with (D81) ------------------------------------------------------

@api_view('GET')
def call_services(request):
    """Which call services the signed-in broker can book with, and their own Google or Microsoft account (no tokens)."""
    from deals import callservices

    return JsonResponse(callservices.status(request.user))


@api_view('GET', 'DELETE')
def call_connection(request, provider):
    """GET: the consent page to connect the broker's own Google or Microsoft account. DELETE: disconnect it."""
    from deals import callservices

    if provider not in callservices.CONNECTED:
        raise ApiError('Unknown call service', status=404)
    if request.method == 'DELETE':
        callservices.disconnect(request.user, provider)
        return JsonResponse(callservices.status(request.user))
    try:
        return JsonResponse({'url': callservices.start_url(request.user, provider, request.GET.get('popup') == '1')})
    except callservices.ServiceError as exc:
        raise ApiError(str(exc), status=409)


def call_connection_callback(request, provider):
    """Where Google or Microsoft send the broker back after consent. The signed, short-lived `state` names the broker
    (the browser may come back without the app's session); when a session is there it must be the same broker."""
    from django.contrib.auth import get_user_model
    from django.http import HttpResponseRedirect
    from urllib.parse import urlencode

    from deals import callservices

    back = f'{settings.FRONTEND_ORIGIN}/settings?'
    if provider not in callservices.CONNECTED or request.method != 'GET':
        return HttpResponseRedirect(back + urlencode({'connectError': 'Unknown call service'}))
    try:
        user_id, popup = callservices.read_state(request.GET.get('state'), provider)
    except callservices.ServiceError as exc:
        return HttpResponseRedirect(back + urlencode({'connectError': str(exc)}))
    if popup:  # opened from the booking form: a small page reports back to it and closes (public/connected.html)
        back = f'{settings.FRONTEND_ORIGIN}/connected.html?'
    try:
        if request.GET.get('error'):
            raise callservices.ServiceError(f'{callservices.NAMES[provider]} was not connected ({request.GET["error"]}).')
        if request.user.is_authenticated and str(request.user.id) != user_id:
            raise callservices.ServiceError('The connection was started by another user. Start again in Preferences.')
        user = get_user_model().objects.filter(id=user_id, is_active=True).first()
        if user is None:
            raise callservices.ServiceError('The connection request was not valid. Start again in Preferences.')
        callservices.finish(user, provider, request.GET.get('code') or '')
    except callservices.ServiceError as exc:
        return HttpResponseRedirect(back + urlencode({'error' if popup else 'connectError': str(exc), 'provider': provider}))
    return HttpResponseRedirect(back + urlencode({'provider': provider} if popup else {'connected': provider}))


# ---- the owner's set-up of the company's call services (D83) ---------------------------------------------------

def _call_settings_view():
    from deals import callservices
    from operations.models import CallServiceSettings

    row = CallServiceSettings.objects.first()
    account, zoom_id, zoom_secret = callservices.zoom_credentials()
    google_id, google_secret, _ = callservices.app_credentials('google')
    ms_id, ms_secret, ms_tenant = callservices.app_credentials('microsoft')
    tests = (row.tests if row else None) or {}
    return {
        'zoom': {'accountId': account, 'clientId': zoom_id, 'clientSecretSet': bool(zoom_secret),
                 'ready': callservices.zoom_ready(), 'test': tests.get('zoom')},
        'google': {'clientId': google_id, 'clientSecretSet': bool(google_secret), 'ready': callservices.app_ready('google'),
                   'redirectUrl': callservices.redirect_uri('google'), 'test': tests.get('google')},
        'microsoft': {'clientId': ms_id, 'clientSecretSet': bool(ms_secret), 'tenant': ms_tenant,
                      'ready': callservices.app_ready('microsoft'), 'redirectUrl': callservices.redirect_uri('microsoft'),
                      'test': tests.get('microsoft')},
        'updatedAt': row.updated_at.isoformat() if row else None,
    }


@api_view('GET', 'PUT')
def owner_call_services(request):
    """The company's call services, set up once by the owner: Zoom's Server-to-Server app and the Google and
    Microsoft OAuth apps. Secrets are stored encrypted and never sent back; an empty secret keeps the stored one."""
    from accounts.crypto import encrypt
    from operations.models import CallServiceSettings

    from .console_views import log, require_owner

    require_owner(request)
    if request.method == 'PUT':
        data = read_json(request)
        row = CallServiceSettings.objects.first() or CallServiceSettings()
        fields = {'zoom': (('accountId', 'zoom_account_id'), ('clientId', 'zoom_client_id')),
                  'google': (('clientId', 'google_client_id'),),
                  'microsoft': (('clientId', 'ms_client_id'), ('tenant', 'ms_tenant'))}
        secrets = {'zoom': 'zoom_client_secret_encrypted', 'google': 'google_client_secret_encrypted',
                   'microsoft': 'ms_client_secret_encrypted'}
        changed = []
        for service, pairs in fields.items():
            part = data.get(service)
            if not isinstance(part, dict):
                continue
            for key, field in pairs:
                if key in part:
                    setattr(row, field, str(part.get(key) or '').strip()[:300])
            secret = str(part.get('clientSecret') or '').strip()
            if secret:
                setattr(row, secrets[service], encrypt(secret))
            changed.append(service)
        row.tests = {k: v for k, v in (row.tests or {}).items() if k not in changed}  # new values: test them again
        row.updated_by = request.user
        row.save()
        log(request, 'call_services.changed', data={'services': changed})
    return JsonResponse(_call_settings_view())


@api_view('POST')
def owner_call_services_test(request, provider):
    """Try a service's set-up: Zoom gets a token from the company app; Google and Microsoft are checked for their
    values (their OAuth apps are proven when a broker connects)."""
    from deals import callservices

    from .console_views import require_owner

    require_owner(request)
    if provider not in ('zoom', *callservices.CONNECTED):
        raise ApiError('Unknown call service', status=404)
    if provider == 'zoom':
        if not callservices.zoom_ready():
            result = {'ok': False, 'message': 'Enter the Zoom account ID, client ID and client secret first.'}
        else:
            callservices._zoom_token.update(value='', until=0)
            try:
                callservices._zoom_access()
                result = {'ok': True, 'message': 'Working: Zoom accepted the company app.'}
            except callservices.ServiceError as exc:
                result = {'ok': False, 'message': str(exc)}
    elif not callservices.app_ready(provider):
        result = {'ok': False, 'message': 'Enter the client ID and client secret first.'}
    else:
        result = {'ok': True, 'message': f'Saved. It is proven when a broker connects their {callservices.NAMES[provider]} '
                                         f'account; register {callservices.redirect_uri(provider)} as the redirect URL.'}
    from operations.models import CallServiceSettings

    row = CallServiceSettings.objects.first()
    if row is not None:  # the result stays on the card until the values change
        row.tests = {**(row.tests or {}), provider: {**result, 'at': timezone.now().isoformat()}}
        row.save(update_fields=['tests', 'updated_at'])
    return JsonResponse(result)
