"""Free stock photos from Unsplash for the CIM (IMG-01, D52).

The access key stays on the server: the browser asks our API, which searches Unsplash, leaves out paid Unsplash+
photos, and maps each result with its credit ("Photo by <name> on Unsplash", links carrying utm_source/utm_medium as
Unsplash's API guidelines require). Adding a photo re-reads it from Unsplash by id (nothing the page sends is trusted),
downloads it from Unsplash's image server only and returns the bytes with a private provenance record; a job then
triggers Unsplash's download endpoint. A search naming the business, its website or its owner is refused before
anything is sent. No credit is printed in the CIM (D38).
"""
import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings
from django.utils import timezone

from dealhack.tasks import JobBlocked, JobFailed, handler

from .listing_rules import fragments, identifiers

API = 'https://api.unsplash.com'
API_HOST = 'api.unsplash.com'
IMAGE_HOST = 'images.unsplash.com'
UNSPLASH_HOME = 'https://unsplash.com/'
LICENCE = 'Unsplash License'
PER_PAGE = 24
MAX_DOWNLOAD = 15 * 1024 * 1024
ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,40}$')
SUFFIX_RE = re.compile(r'[\s,]+(llc|l\.l\.c\.|inc|ltd|co|corp|corporation|company|limited)\.?$', re.I)
ORIENTATION = {'cover': 'portrait', 'page': 'portrait'}  # both slots are taller than wide (renderer i1)
DOWNLOAD_KIND = 'unsplash_download'
NOT_CONNECTED = 'Free stock search: add an Unsplash access key (UNSPLASH_ACCESS_KEY).'


class StockError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def connected():
    return bool(getattr(settings, 'UNSPLASH_ACCESS_KEY', ''))


def utm(url):
    """The link with Unsplash's referral parameters (utm_source = this app's name on Unsplash)."""
    app = getattr(settings, 'UNSPLASH_APP_NAME', '') or 'dealhack'
    joiner = '&' if urllib.parse.urlparse(url).query else '?'
    return f'{url}{joiner}' + urllib.parse.urlencode({'utm_source': app, 'utm_medium': 'referral'})


def _headers():
    return {'Authorization': f'Client-ID {settings.UNSPLASH_ACCESS_KEY}', 'Accept-Version': 'v1',
            'User-Agent': 'DealHack/1.0'}


def _http_error(exc):
    remaining = (exc.headers.get('X-Ratelimit-Remaining') if exc.headers is not None else None)
    if exc.code == 429 or (exc.code == 403 and str(remaining) == '0'):
        return StockError("Unsplash's hourly limit is reached (50 requests an hour until the app is approved for "
                          'production). Try again later.', status=503)
    if exc.code in (401, 403):
        return StockError('Unsplash refused the access key. Check UNSPLASH_ACCESS_KEY in the server settings.',
                          status=503)
    if exc.code == 404:
        return StockError('That photo is no longer on Unsplash.', status=404)
    return StockError('Unsplash did not answer. Try again in a few minutes.', status=503)


def _get(url, params=None):
    """GET a JSON resource from the Unsplash API; returns (payload, headers). Errors become plain StockErrors."""
    if not connected():
        raise StockError(NOT_CONNECTED, status=503)
    if urllib.parse.urlparse(url).netloc != API_HOST:
        raise StockError('Only the Unsplash API can be called.', status=400)
    if params:
        url = f'{url}{"&" if "?" in url else "?"}{urllib.parse.urlencode(params)}'
    request = urllib.request.Request(url, headers=_headers())
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            payload, headers = json.loads(response.read().decode('utf-8') or '{}'), response.headers
    except urllib.error.HTTPError as exc:
        raise _http_error(exc) from None
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
        raise StockError('Unsplash did not answer. Try again in a few minutes.', status=503) from None
    if not isinstance(payload, dict):
        raise StockError('Unsplash sent an unexpected reply. Try again in a few minutes.', status=503)
    return payload, headers


def _names(deal):
    """Everything that would identify the business: the listing identifiers plus the website without its scheme,
    'www.' or path, and the website's name."""
    names = [value for _label, value in identifiers(deal)]
    company = SUFFIX_RE.sub('', (deal.company_name or '').strip())
    if len(company) >= 3:
        names.append(company)  # "Glowworks Candles" for "Glowworks Candles LLC"
    # Distinctive words of the company name ("Glowworks"); a word of the business type, singular or plural, stays usable.
    industry = {w.lower().rstrip('s') for w in re.findall(r'[A-Za-z]+', deal.industry or '')}
    names += [w for w in fragments(deal) if w.lower().rstrip('s') not in industry]
    site = (deal.website or '').strip().lower()
    site = re.sub(r'^[a-z]+://', '', site).split('/')[0]
    site = site[4:] if site.startswith('www.') else site
    if site:
        names.append(site)
        stem = site.split('.')[0]
        if len(stem) >= 4:
            names.append(stem)
    return [n for n in dict.fromkeys(n.strip() for n in names) if n]


def _pattern(name):
    return re.compile(r'(?<![\w])' + re.escape(name) + r'(?![\w])', re.I)


def suggested_query(deal):
    """The deal's business type, lower case, with any identifier taken out; '' when nothing generic remains."""
    text = deal.industry or ''
    for name in _names(deal):
        text = _pattern(name).sub(' ', text)
    return ' '.join(text.split()).lower()


def _usable(photo):
    raw = ((photo.get('urls') or {}).get('raw') or '')
    parsed = urllib.parse.urlparse(raw)
    return not photo.get('premium') and not photo.get('plus') and parsed.scheme == 'https' and parsed.netloc == IMAGE_HOST


def _credit(photo):
    user = photo.get('user') or {}
    return {'photographer': user.get('name') or 'Unknown photographer',
            'profileUrl': utm((user.get('links') or {}).get('html') or UNSPLASH_HOME),
            'photoUrl': utm((photo.get('links') or {}).get('html') or UNSPLASH_HOME)}


def search(deal, query, slot):
    query = ' '.join(str(query or '').split())
    if not 1 <= len(query) <= 100:
        raise StockError('Type what the photo should show (up to 100 characters).')
    hits = [name for name in _names(deal) if _pattern(name).search(query)]
    if hits:
        raise StockError('The search names the business, its website or its owner. Describe the industry instead '
                         '(for example "candle making").')
    payload, _headers_ = _get(f'{API}/search/photos', {
        'query': query, 'per_page': PER_PAGE, 'content_filter': 'high',
        'orientation': ORIENTATION['cover' if slot == 'cover' else 'page']})
    results = []
    for photo in payload.get('results') or []:
        if not isinstance(photo, dict) or not _usable(photo) or not ID_RE.match(str(photo.get('id') or '')):
            continue
        results.append({'id': photo['id'], 'thumb': (photo.get('urls') or {}).get('small') or '',
                        'width': photo.get('width'), 'height': photo.get('height'),
                        'alt': photo.get('alt_description') or photo.get('description') or '', **_credit(photo)})
    return {'query': query, 'total': payload.get('total') or 0, 'results': results}


def fetch(photo_id):
    """Re-read the photo by id, download it from Unsplash's image server and return (bytes, provenance)."""
    photo_id = str(photo_id or '')
    if not ID_RE.match(photo_id):
        raise StockError('Choose a photo from the search results.')
    photo, _headers_ = _get(f'{API}/photos/{photo_id}')
    if not _usable(photo):
        raise StockError('That photo cannot be used: it is a paid Unsplash+ photo or not on Unsplash\'s image server.')
    raw = photo['urls']['raw']
    url = f'{raw}{"&" if "?" in raw else "?"}w=2400&fm=jpg&q=85'
    request = urllib.request.Request(url, headers={'User-Agent': 'DealHack/1.0'})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = response.read(MAX_DOWNLOAD + 1)
    except (urllib.error.URLError, http.client.HTTPException, OSError):
        raise StockError('The photo could not be downloaded from Unsplash. Try again in a few minutes.', status=503) from None
    if len(data) > MAX_DOWNLOAD:
        raise StockError('The photo is larger than 15 MB.')
    if not data:
        raise StockError('Unsplash sent an empty file. Try another photo.', status=503)
    provenance = {'provider': 'unsplash', 'id': photo_id, **_credit(photo),
                  'thumbUrl': (photo.get('urls') or {}).get('small') or '',
                  'downloadLocation': (photo.get('links') or {}).get('download_location') or '',
                  'licence': LICENCE, 'addedAt': timezone.now().isoformat()}
    return data, provenance


@handler(DOWNLOAD_KIND)
def trigger_download(job):
    """Tell Unsplash the photo was used (its API guidelines: trigger download_location with the Client-ID). A failure
    never undoes the add: the job is retried."""
    from deals.models import StoredFile

    file_id = job.idempotency_key.split(':', 1)[1]
    stored = StoredFile.objects.filter(id=file_id).first()
    location = ((stored.provenance or {}).get('downloadLocation') if stored else '') or ''
    if urllib.parse.urlparse(location).scheme != 'https' or urllib.parse.urlparse(location).netloc != API_HOST:
        raise JobFailed('No Unsplash download link for this photo')
    if not connected():
        raise JobBlocked(NOT_CONNECTED)
    try:
        _get(location)
    except StockError as exc:
        if exc.status == 404:
            raise JobFailed(str(exc)) from None
        raise
    return {**job.checkpoint, 'triggered': timezone.now().isoformat()}
