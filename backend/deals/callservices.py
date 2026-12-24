"""Calls a booking creates itself (D81): the broker chooses Zoom, Google Meet or Microsoft Teams, or pastes a link.

* Zoom: the company's Zoom account through a Server-to-Server OAuth app (ZOOM_ACCOUNT_ID, ZOOM_CLIENT_ID,
  ZOOM_CLIENT_SECRET), set up once by an administrator. A meeting is created for the broker's own Zoom user, found by
  their email; brokers never log in. DealHack emails the invitation (the Zoom link inside), as for a pasted link.
* Google Meet: the broker's own Google account (CallConnection, OAuth, calendar.events scope). The booking becomes an
  event on their Google Calendar with a Meet link; Google emails the seller the invitation and later changes.
* Microsoft Teams: the broker's own Microsoft 365 account (OAuth, Calendars.ReadWrite). The booking becomes an Outlook
  event with a Teams meeting; Outlook emails the invitation.

Fathom records the call as before: it is on the broker's calendar or Zoom account. Tokens are encrypted at rest and
never sent to the client. Every problem becomes a ServiceError in plain words.
"""
import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta, timezone as dt_timezone

from django.conf import settings
from django.core import signing
from django.utils import timezone

from accounts.crypto import decrypt, encrypt

PROVIDERS = ('zoom', 'google', 'microsoft')
NAMES = {'zoom': 'Zoom', 'google': 'Google Meet', 'microsoft': 'Microsoft Teams', 'link': 'Pasted link'}
INVITERS = {'google': 'Google Calendar', 'microsoft': 'Outlook'}  # services that email the seller themselves
CONNECTED = ('google', 'microsoft')  # services each broker connects to their own account
STATE_SALT, STATE_AGE = 'call-oauth', 600
USER_AGENT = 'DealHack/1.0'
GOOGLE_AUTH, GOOGLE_TOKEN = 'https://accounts.google.com/o/oauth2/v2/auth', 'https://oauth2.googleapis.com/token'
GOOGLE_SCOPES = 'openid email https://www.googleapis.com/auth/calendar.events'
GOOGLE_EVENTS = 'https://www.googleapis.com/calendar/v3/calendars/primary/events'
MS_SCOPES = 'offline_access openid email User.Read Calendars.ReadWrite'
GRAPH = 'https://graph.microsoft.com/v1.0'
ZOOM_API = 'https://api.zoom.us/v2'
_zoom_token = {'value': '', 'until': 0.0}


class ServiceError(Exception):
    pass


# ---- set-up and status ---------------------------------------------------------------------------------------
# The owner enters the apps in the owner console (operations.CallServiceSettings, D83); a field left empty there
# falls back to the server's .env value.

def _stored():
    from operations.models import CallServiceSettings

    return CallServiceSettings.objects.first()


def _secret(value):
    return decrypt(value) if value else ''


def zoom_credentials():
    """(account id, client id, client secret) of the company Zoom app."""
    row = _stored()
    return ((row and row.zoom_account_id) or settings.ZOOM_ACCOUNT_ID,
            (row and row.zoom_client_id) or settings.ZOOM_CLIENT_ID,
            (row and _secret(row.zoom_client_secret_encrypted)) or settings.ZOOM_CLIENT_SECRET)


def app_credentials(provider):
    """(client id, client secret, tenant) of the Google or Microsoft app brokers connect through."""
    row = _stored()
    if provider == 'google':
        return ((row and row.google_client_id) or settings.GOOGLE_OAUTH_CLIENT_ID,
                (row and _secret(row.google_client_secret_encrypted)) or settings.GOOGLE_OAUTH_CLIENT_SECRET, '')
    return ((row and row.ms_client_id) or settings.MS_OAUTH_CLIENT_ID,
            (row and _secret(row.ms_client_secret_encrypted)) or settings.MS_OAUTH_CLIENT_SECRET,
            (row and row.ms_tenant) or settings.MS_OAUTH_TENANT or 'common')


def zoom_ready():
    return all(zoom_credentials())


def app_ready(provider):
    """True when the company has the OAuth app the broker connects through."""
    if provider not in CONNECTED:
        return False
    client_id, secret, _tenant = app_credentials(provider)
    return bool(client_id and secret)


def paste_allowed():
    """A pasted link on a new booking (D83: off; ALLOW_PASTED_LINK turns it on for emergencies)."""
    return bool(getattr(settings, 'ALLOW_PASTED_LINK', False))


def connection(user, provider):
    from .models import CallConnection

    return CallConnection.objects.filter(user=user, provider=provider).first()


def choices(user):
    """The call services this broker can book with now, in the order shown; a pasted link always."""
    found = ['zoom'] if zoom_ready() else []
    found += [p for p in CONNECTED if app_ready(p) and connection(user, p) is not None]
    return found + (['link'] if paste_allowed() else [])


def status(user):
    """{service: {name, available (the server has its app), ready (usable now), account}} plus the choices."""
    out = {'zoom': {'name': NAMES['zoom'], 'available': zoom_ready(), 'ready': zoom_ready(), 'account': ''}}
    for provider in CONNECTED:
        row = connection(user, provider)
        out[provider] = {'name': NAMES[provider], 'available': app_ready(provider),
                         'ready': app_ready(provider) and row is not None,
                         'account': row.account_email if row else '', 'error': row.last_error if row else ''}
    out['choices'] = choices(user)
    out['pasteAllowed'] = paste_allowed()
    return out


# ---- HTTP -------------------------------------------------------------------------------------------------

def _send(method, url, body=None, token=None, form=False, basic=None):
    headers = {'User-Agent': USER_AGENT, 'Accept': 'application/json'}
    data = None
    if body is not None:
        data = urllib.parse.urlencode(body).encode() if form else json.dumps(body).encode()
        headers['Content-Type'] = 'application/x-www-form-urlencoded' if form else 'application/json'
    if token:
        headers['Authorization'] = f'Bearer {token}'
    if basic:
        headers['Authorization'] = 'Basic ' + base64.b64encode(basic.encode()).decode()
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        try:
            detail = json.loads(error.read() or b'{}')
        except ValueError:
            detail = {}
        error.detail = detail
        raise
    except (urllib.error.URLError, OSError) as error:
        raise ServiceError(f'{urllib.parse.urlsplit(url).hostname} could not be reached. Try again in a minute.') from error
    return json.loads(raw) if raw else {}


def _message(error):
    detail = getattr(error, 'detail', {}) or {}
    inner = detail.get('error')
    if isinstance(inner, dict):
        return str(inner.get('message') or '')
    return str(detail.get('message') or detail.get('error_description') or inner or '')


# ---- Zoom (company account) ----------------------------------------------------------------------------------

def _zoom_access():
    if _zoom_token['value'] and _zoom_token['until'] > time.time() + 60:
        return _zoom_token['value']
    account, client_id, secret = zoom_credentials()
    url = f'https://zoom.us/oauth/token?grant_type=account_credentials&account_id={urllib.parse.quote(account)}'
    try:
        data = _send('POST', url, basic=f'{client_id}:{secret}')
    except urllib.error.HTTPError as error:
        detail = getattr(error, 'detail', {}) or {}
        reason = detail.get('reason') or detail.get('error_description') or detail.get('error') or error.code
        raise ServiceError(f'Zoom refused the company app ({reason}). The owner checks the Zoom account ID, client ID '
                           'and client secret in Owner > Call services.') from error
    _zoom_token.update(value=data.get('access_token', ''), until=time.time() + int(data.get('expires_in') or 3000))
    return _zoom_token['value']


def _zoom_body(booking):
    minutes = int((booking.ends_at - booking.starts_at).total_seconds() // 60)
    return {'topic': booking.title, 'type': 2, 'duration': minutes, 'timezone': 'UTC',
            'start_time': booking.starts_at.astimezone(dt_timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'agenda': (booking.notes or '')[:2000], 'settings': {'join_before_host': False, 'waiting_room': True}}


def _zoom(method, path, body=None):
    try:
        return _send(method, f'{ZOOM_API}{path}', body, token=_zoom_access())
    except urllib.error.HTTPError as error:
        if error.code == 404 and method == 'POST':
            raise ServiceError('Zoom: your email is not a user in the company Zoom account. Ask an administrator to add '
                               'you to it, or choose another call service.') from error
        if error.code == 404:
            return {}  # the meeting was already deleted in Zoom
        raise ServiceError(f'Zoom refused the request ({error.code}: {_message(error) or error.reason}).') from error


# ---- Google and Microsoft (each broker's own account) ---------------------------------------------------------

def redirect_uri(provider):
    return f'{settings.CALL_OAUTH_BASE_URL}/api/connections/{provider}/callback'


def start_url(user, provider, popup=False):
    """The consent page to send the broker to; `state` names the broker, says whether the booking form opened it in a
    popup, and expires (STATE_AGE seconds)."""
    if provider not in CONNECTED or not app_ready(provider):
        raise ServiceError(f'{NAMES.get(provider, provider)} is not set up yet: the owner adds it in Owner > Call services.')
    state = signing.dumps({'u': str(user.id), 'p': provider, **({'w': 1} if popup else {})}, salt=STATE_SALT)
    client_id, _secret_value, tenant = app_credentials(provider)
    if provider == 'google':
        query = {'client_id': client_id, 'redirect_uri': redirect_uri(provider),
                 'response_type': 'code', 'scope': GOOGLE_SCOPES, 'access_type': 'offline', 'prompt': 'consent',
                 'include_granted_scopes': 'true', 'state': state, 'login_hint': user.email}
        return f'{GOOGLE_AUTH}?{urllib.parse.urlencode(query)}'
    query = {'client_id': client_id, 'redirect_uri': redirect_uri(provider), 'response_type': 'code',
             'response_mode': 'query', 'scope': MS_SCOPES, 'state': state, 'login_hint': user.email}
    return f'https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize?{urllib.parse.urlencode(query)}'


def read_state(state, provider):
    """(user id, popup) the consent was started for; ServiceError when the state is forged, for another service or old."""
    try:
        data = signing.loads(state or '', salt=STATE_SALT, max_age=STATE_AGE)
    except signing.BadSignature as error:  # also SignatureExpired
        raise ServiceError('The connection request was not valid or has expired. Start again in Preferences.') from error
    if data.get('p') != provider:
        raise ServiceError('The connection request was for another service. Start again in Preferences.')
    return data['u'], bool(data.get('w'))


def _token_url(provider):
    if provider == 'google':
        return GOOGLE_TOKEN
    return f'https://login.microsoftonline.com/{app_credentials(provider)[2]}/oauth2/v2.0/token'


def _client(provider):
    client_id, secret, _tenant = app_credentials(provider)
    return {'client_id': client_id, 'client_secret': secret}


def finish(user, provider, code):
    """Exchange the consent code for tokens and keep them (encrypted) for this broker."""
    from .models import CallConnection

    body = {**_client(provider), 'code': code, 'grant_type': 'authorization_code', 'redirect_uri': redirect_uri(provider)}
    if provider == 'microsoft':
        body['scope'] = MS_SCOPES
    try:
        tokens = _send('POST', _token_url(provider), body, form=True)
        if provider == 'google':
            account = _send('GET', 'https://openidconnect.googleapis.com/v1/userinfo', token=tokens['access_token'])
            email = account.get('email', '')
        else:
            account = _send('GET', f'{GRAPH}/me', token=tokens['access_token'])
            email = account.get('mail') or account.get('userPrincipalName') or ''
    except urllib.error.HTTPError as error:
        raise ServiceError(f'{NAMES[provider]} did not accept the connection ({_message(error) or error.code}).') from error
    row, _ = CallConnection.objects.update_or_create(user=user, provider=provider, defaults={
        'account_email': email[:254], 'access_token_encrypted': encrypt(tokens['access_token']),
        'refresh_token_encrypted': encrypt(tokens.get('refresh_token') or ''), 'last_error': '',
        'expires_at': timezone.now() + timedelta(seconds=int(tokens.get('expires_in') or 3600))})
    return row


def disconnect(user, provider):
    row = connection(user, provider)
    if row is None:
        return False
    if provider == 'google':  # Google lets an app give its access back; Microsoft's is removed from the account page
        try:
            _send('POST', f'https://oauth2.googleapis.com/revoke?token={urllib.parse.quote(decrypt(row.refresh_token_encrypted) or decrypt(row.access_token_encrypted))}')
        except (urllib.error.HTTPError, ServiceError):
            pass
    row.delete()
    return True


def _access(row, force=False):
    """A usable access token for the broker's connection, refreshed when it is about to expire (or `force`)."""
    if not force and row.expires_at > timezone.now() + timedelta(seconds=60):
        return decrypt(row.access_token_encrypted)
    refresh = decrypt(row.refresh_token_encrypted)
    body = {**_client(row.provider), 'grant_type': 'refresh_token', 'refresh_token': refresh}
    if row.provider == 'microsoft':
        body['scope'] = MS_SCOPES
    try:
        tokens = _send('POST', _token_url(row.provider), body, form=True)
    except urllib.error.HTTPError as error:
        row.last_error = f'{NAMES[row.provider]} needs to be connected again'
        row.save(update_fields=['last_error', 'updated_at'])
        raise ServiceError(f'{NAMES[row.provider]} needs to be connected again in Preferences '
                           '(the access was withdrawn or has expired).') from error
    row.access_token_encrypted = encrypt(tokens['access_token'])
    if tokens.get('refresh_token'):
        row.refresh_token_encrypted = encrypt(tokens['refresh_token'])
    row.expires_at = timezone.now() + timedelta(seconds=int(tokens.get('expires_in') or 3600))
    row.last_error = ''
    row.save(update_fields=['access_token_encrypted', 'refresh_token_encrypted', 'expires_at', 'last_error', 'updated_at'])
    return tokens['access_token']


def _own(user, provider, method, url, body=None):
    """A request to the broker's own Google or Microsoft account; one refresh and retry when the token is refused."""
    row = connection(user, provider)
    if row is None or not app_ready(provider):
        raise ServiceError(f'Connect {"Google" if provider == "google" else "Microsoft"} in Preferences to book on '
                           f'{NAMES[provider]}, or choose another call service.')
    for attempt in range(2):
        try:
            return _send(method, url, body, token=_access(row, force=attempt == 1))
        except urllib.error.HTTPError as error:
            if error.code == 401 and attempt == 0:
                continue
            if error.code in (404, 410) and method in ('DELETE', 'POST') and url.endswith(('/cancel', 'sendUpdates=all')):
                return {}  # the event was already deleted in the calendar
            raise ServiceError(f'{NAMES[provider]} refused the request ({error.code}: {_message(error) or error.reason}).') from error


def _google_body(booking):
    attendee = {'email': booking.attendee_email}
    if booking.attendee_name:
        attendee['displayName'] = booking.attendee_name
    return {'summary': booking.title, 'description': booking.notes or '',
            'start': {'dateTime': booking.starts_at.astimezone(dt_timezone.utc).isoformat()},
            'end': {'dateTime': booking.ends_at.astimezone(dt_timezone.utc).isoformat()}, 'attendees': [attendee]}


def _microsoft_body(booking):
    def when(value):
        return {'dateTime': value.astimezone(dt_timezone.utc).strftime('%Y-%m-%dT%H:%M:%S'), 'timeZone': 'UTC'}

    return {'subject': booking.title, 'body': {'contentType': 'text', 'content': booking.notes or ''},
            'start': when(booking.starts_at), 'end': when(booking.ends_at),
            'attendees': [{'emailAddress': {'address': booking.attendee_email, 'name': booking.attendee_name or booking.attendee_email},
                           'type': 'required'}]}


# ---- the meeting of a booking ----------------------------------------------------------------------------------

def create_meeting(user, provider, booking):
    """(join link, the service's id) of a new meeting for the booking."""
    if provider == 'zoom':
        if not zoom_ready():
            raise ServiceError('Zoom is not set up on this server yet: an administrator adds the company Zoom app.')
        data = _zoom('POST', f'/users/{urllib.parse.quote(user.email, safe="@")}/meetings', _zoom_body(booking))
        return data.get('join_url', ''), str(data.get('id', ''))
    if provider == 'google':
        body = {**_google_body(booking), 'conferenceData': {'createRequest': {
            'requestId': booking.uid[:60], 'conferenceSolutionKey': {'type': 'hangoutsMeet'}}}}
        data = _own(user, provider, 'POST', f'{GOOGLE_EVENTS}?conferenceDataVersion=1&sendUpdates=all', body)
        link = data.get('hangoutLink') or next((e.get('uri') for e in (data.get('conferenceData') or {}).get('entryPoints') or []
                                                if e.get('entryPointType') == 'video'), '')
        return link, str(data.get('id', ''))
    if provider == 'microsoft':
        body = {**_microsoft_body(booking), 'isOnlineMeeting': True, 'onlineMeetingProvider': 'teamsForBusiness'}
        data = _own(user, provider, 'POST', f'{GRAPH}/me/events', body)
        return ((data.get('onlineMeeting') or {}).get('joinUrl') or ''), str(data.get('id', ''))
    raise ServiceError('Choose a call service.')


def update_meeting(booking):
    if not booking.external_id:
        return
    if booking.provider == 'zoom':
        _zoom('PATCH', f'/meetings/{booking.external_id}', _zoom_body(booking))
    elif booking.provider == 'google':
        _own(booking.user, 'google', 'PATCH', f'{GOOGLE_EVENTS}/{booking.external_id}?sendUpdates=all', _google_body(booking))
    elif booking.provider == 'microsoft':
        _own(booking.user, 'microsoft', 'PATCH', f'{GRAPH}/me/events/{booking.external_id}', _microsoft_body(booking))


def cancel_meeting(booking):
    if not booking.external_id:
        return
    if booking.provider == 'zoom':
        _zoom('DELETE', f'/meetings/{booking.external_id}')
    elif booking.provider == 'google':
        _own(booking.user, 'google', 'DELETE', f'{GOOGLE_EVENTS}/{booking.external_id}?sendUpdates=all')
    elif booking.provider == 'microsoft':
        _own(booking.user, 'microsoft', 'POST', f'{GRAPH}/me/events/{booking.external_id}/cancel',
             {'comment': 'This meeting was cancelled.'})


# ---- a Zoom meeting on the broker's own calendar (D108) -------------------------------------------------------------

def calendar_for(user):
    """The broker's connected calendar that carries a Zoom meeting and invites the seller: 'google', else 'microsoft',
    else '' (DealHack emails the invitation)."""
    return next((p for p in CONNECTED if app_ready(p) and connection(user, p) is not None), '')


def _event_body(booking):
    """The calendar event of a meeting held elsewhere (Zoom): the seller as guest and the join link as its place."""
    notes = (booking.notes or '').strip()
    text = (notes + '\n\n' if notes else '') + f'Join: {booking.link}'
    if booking.calendar == 'google':
        return {**_google_body(booking), 'description': text, 'location': booking.link}
    body = _microsoft_body(booking)
    return {**body, 'body': {'contentType': 'text', 'content': text}, 'location': {'displayName': booking.link}}


def create_event(booking, calendar):
    """Put the booking on the broker's calendar; the calendar invites the seller. Returns the event's id."""
    booking.calendar = calendar
    if calendar == 'google':
        data = _own(booking.user, 'google', 'POST', f'{GOOGLE_EVENTS}?sendUpdates=all', _event_body(booking))
    else:
        data = _own(booking.user, 'microsoft', 'POST', f'{GRAPH}/me/events', _event_body(booking))
    return str(data.get('id', ''))


def update_event(booking):
    if not booking.calendar_event_id:
        return
    if booking.calendar == 'google':
        _own(booking.user, 'google', 'PATCH', f'{GOOGLE_EVENTS}/{booking.calendar_event_id}?sendUpdates=all', _event_body(booking))
    elif booking.calendar == 'microsoft':
        _own(booking.user, 'microsoft', 'PATCH', f'{GRAPH}/me/events/{booking.calendar_event_id}', _event_body(booking))


def cancel_event(booking):
    if not booking.calendar_event_id:
        return
    if booking.calendar == 'google':
        _own(booking.user, 'google', 'DELETE', f'{GOOGLE_EVENTS}/{booking.calendar_event_id}?sendUpdates=all')
    elif booking.calendar == 'microsoft':
        _own(booking.user, 'microsoft', 'POST', f'{GRAPH}/me/events/{booking.calendar_event_id}/cancel',
             {'comment': 'The meeting was cancelled.'})

