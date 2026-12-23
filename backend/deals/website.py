"""Read a company's public website for research (RES-01): its home page and a few same-site pages.

Only public web addresses are read. The host must resolve to public IP addresses only, and the connection goes to
the address that was checked, so a DNS change between the check and the connection cannot point it into a private
network; every redirect is checked again. robots.txt is respected, and every response is limited in time and size.
Returns plain text per page; nothing is stored here.
"""
import http.client
import ipaddress
import re
import socket
import ssl
import time
import zlib
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

AGENT = 'DealHackResearch'
USER_AGENT = f'Mozilla/5.0 (compatible; {AGENT}/1.0)'
TIMEOUT = 8  # seconds per network step
PAGE_SECONDS = 15  # the most one page may take to arrive
MAX_BYTES = 1_500_000
MAX_REDIRECTS = 4
MAX_PAGES = 6  # the home page and up to five more
PAGE_CHARS = 4000
TOTAL_CHARS = 14000
# Same-site pages most likely to describe the business: one per group, best group first (path or link text).
PRIORITY = (
    ('about', 'our-story', 'story', 'who-we-are', 'company', 'mission'),
    ('products', 'product', 'collections', 'collection', 'shop', 'store', 'catalog', 'catalogue', 'services', 'service',
     'solutions', 'menu'),
    ('faq', 'faqs', 'how-it-works'),
    ('shipping', 'delivery', 'returns'),
    ('wholesale', 'retailers', 'stockists', 'partners', 'pricing'),
    ('contact', 'locations', 'team'),
)
SKIP = re.compile(r'(?:cart|checkout|login|log-in|signin|sign-in|account|register|search|wishlist|privacy|terms'
                  r'|cookie|/blog/|/news/|/tag/|\.(?:jpe?g|png|gif|webp|svg|pdf|zip|mp4|css|js|xml|json|txt))', re.I)
SKIPPED_TAGS = {'script', 'style', 'noscript', 'svg', 'template', 'iframe', 'nav', 'footer', 'form', 'button', 'select'}
BLOCK_TAGS = {'p', 'div', 'section', 'article', 'li', 'ul', 'ol', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'br', 'tr',
              'td', 'th', 'dd', 'dt', 'blockquote', 'main', 'aside', 'header', 'table', 'figcaption'}
VOID_TAGS = {'br', 'img', 'meta', 'link', 'input', 'hr', 'source', 'wbr', 'area', 'base', 'col', 'embed'}


class SiteError(Exception):
    """The website (or one page of it) could not be read; the message says why, in plain words."""


# ---- addresses ----------------------------------------------------------------------------------

def without_tracking(address):
    """The address as people write it ('oatsovernight.com', 'acme.test/shop?page=2'): no scheme, no 'www.', no fragment,
    no tracking parameters (utm_source=chatgpt.com, from a link copied out of an AI answer) and no trailing slash (D103)."""
    value = re.sub(r'^[a-z][a-z0-9+.-]*://', '', (address or '').strip(), flags=re.I)
    value = re.sub(r'^www\.', '', value, flags=re.I).split('#', 1)[0]
    path, _sep, query = value.partition('?')
    kept = [part for part in query.split('&') if part and not part.lower().startswith('utm_')]
    return path.rstrip('/') + ('?' + '&'.join(kept) if kept else '')


def normalize(website):
    """An http(s) URL for what the broker typed ('acme.com/shop' -> 'https://acme.com/shop'). Refuses other schemes,
    user names in the address and ports other than the web's own (80, 443)."""
    text = (website or '').strip()
    if not text:
        raise SiteError('No website was entered.')
    if not re.match(r'^[a-z][a-z0-9+.-]*:', text, re.I) or re.match(r'^[^:/]+:\d', text):
        text = 'https://' + text
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise SiteError('The website is not a valid web address.') from exc
    if parts.scheme.lower() not in ('http', 'https') or not parts.hostname:
        raise SiteError('The website is not a web address (http or https).')
    if parts.username or parts.password or port not in (None, 80, 443):
        raise SiteError('The website address uses a login or an unusual port, so it is not read.')
    host = parts.hostname.lower()
    netloc = f'[{host}]' if ':' in host else host
    if port:
        netloc += f':{port}'
    return urlunsplit((parts.scheme.lower(), netloc, parts.path or '/', parts.query, ''))


def _resolve(host):
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise SiteError(f'{host} could not be found.') from exc
    return [info[4][0] for info in infos]


def public_address(host):
    """The address to connect to, when every address the host resolves to is a public one."""
    addresses = _resolve(host)
    if not addresses:
        raise SiteError(f'{host} could not be found.')
    for address in addresses:
        ip = ipaddress.ip_address(address.split('%')[0])
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not ip.is_global or ip.is_multicast:
            raise SiteError(f'{host} is not a public web address, so it is not read.')
    return addresses[0]


def same_site(host, other):
    strip = lambda h: (h or '').lower().removeprefix('www.')  # noqa: E731
    return strip(host) == strip(other)


# ---- HTTP ---------------------------------------------------------------------------------------

class _PinnedHTTP(http.client.HTTPConnection):
    """Connects to a given (checked) address; the request still names the site (Host header)."""

    def __init__(self, host, port, address, **kwargs):
        super().__init__(host, port, **kwargs)
        self._address = address

    def connect(self):
        self.sock = socket.create_connection((self._address, self.port), self.timeout)


class _PinnedHTTPS(http.client.HTTPSConnection):
    """HTTPS to a given (checked) address; the certificate is checked against the site's name."""

    def __init__(self, host, port, address, **kwargs):
        super().__init__(host, port, **kwargs)
        self._address = address

    def connect(self):
        sock = socket.create_connection((self._address, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _request(url, address, most=MAX_BYTES):
    """(status, headers with lower-case names, body) of one GET to `address`. Reads at most `most` bytes and stops
    after PAGE_SECONDS. Raises OSError or http.client.HTTPException on network problems."""
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == 'https' else 80)
    path = (parts.path or '/') + (f'?{parts.query}' if parts.query else '')
    if parts.scheme == 'https':
        connection = _PinnedHTTPS(parts.hostname, port, address, timeout=TIMEOUT, context=ssl.create_default_context())
    else:
        connection = _PinnedHTTP(parts.hostname, port, address, timeout=TIMEOUT)
    try:
        connection.request('GET', path, headers={
            'User-Agent': USER_AGENT, 'Accept': 'text/html,application/xhtml+xml;q=0.9,text/plain;q=0.5',
            'Accept-Encoding': 'gzip, identity', 'Accept-Language': 'en'})
        response = connection.getresponse()
        deadline, body = time.monotonic() + PAGE_SECONDS, b''
        while len(body) < most and time.monotonic() < deadline:
            chunk = response.read(65536)
            if not chunk:
                break
            body += chunk
        return response.status, {k.lower(): v for k, v in response.getheaders()}, body[:most]
    finally:
        connection.close()


def fetch(url, most=MAX_BYTES):
    """(final url, status, headers, body) of a public page, following up to MAX_REDIRECTS redirects, each checked."""
    for _ in range(MAX_REDIRECTS + 1):
        url = normalize(url)
        host = urlsplit(url).hostname
        address = public_address(host)
        try:
            status, headers, body = _request(url, address, most)
        except (OSError, http.client.HTTPException) as exc:  # includes timeouts and certificate errors
            raise SiteError(f'{host} could not be reached ({type(exc).__name__}).') from exc
        if status in (301, 302, 303, 307, 308) and headers.get('location'):
            url = urljoin(url, headers['location'])
            continue
        return url, status, headers, body
    raise SiteError('The website redirected too many times.')


def decode(headers, body):
    """Text of a response body: gzip/deflate undone (bounded), charset from the headers or the page, else UTF-8."""
    encoding = (headers.get('content-encoding') or '').lower()
    if encoding in ('gzip', 'deflate'):
        try:
            body = zlib.decompressobj(47).decompress(body, MAX_BYTES * 3)  # 47: gzip or zlib header
        except zlib.error as exc:
            raise SiteError('A page could not be decoded.') from exc
    charset = re.search(r'charset=["\']?([\w-]+)', headers.get('content-type') or '', re.I) or \
        re.search(rb'<meta[^>]+charset=["\']?([\w-]+)', body[:4096], re.I)
    name = charset.group(1) if charset else 'utf-8'
    name = name.decode('ascii', 'ignore') if isinstance(name, bytes) else name
    try:
        return body.decode(name, errors='replace')
    except LookupError:
        return body.decode('utf-8', errors='replace')


def get_page(url):
    """(final url, html) of a web page; SiteError for error answers and files that are not web pages."""
    final, status, headers, body = fetch(url)
    if status >= 400:
        raise SiteError(f'The website answered HTTP {status}.')
    kind = (headers.get('content-type') or 'text/html').split(';')[0].strip().lower()
    if kind not in ('text/html', 'application/xhtml+xml', 'text/plain'):
        raise SiteError(f'{final} is not a web page ({kind}).')
    return final, decode(headers, body)


# ---- robots.txt ---------------------------------------------------------------------------------

def robots_for(url):
    """The site's robots.txt rules: None when it has none (a 4xx answer allows everything). A server error allows
    nothing (RFC 9309): SiteError. Network problems raise SiteError too."""
    _final, status, headers, body = fetch(urljoin(url, '/robots.txt'))
    if 400 <= status < 500:
        return None
    if status >= 500:
        raise SiteError('The website answered with a server error, so it was not read.')
    rules = RobotFileParser()
    rules.parse(decode(headers, body).splitlines())
    return rules


def allowed(rules, url):
    return rules is None or rules.can_fetch(AGENT, url)


# ---- page text ----------------------------------------------------------------------------------

class _Reader(HTMLParser):
    """Title, meta description, visible text lines and links of a page (menus' links count, their text does not)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.description, self.lines, self.links = '', '', [], []
        self._skip, self._in_title, self._line, self._link = 0, False, [], None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'meta' and (attrs.get('name') or attrs.get('property') or '').lower() in (
                'description', 'og:description') and not self.description:
            self.description = ' '.join(unescape(attrs.get('content') or '').split())
        if tag == 'a' and attrs.get('href'):
            self._link = [attrs['href'], []]
        if tag == 'title':
            self._in_title = True
        if tag in SKIPPED_TAGS and tag not in VOID_TAGS:
            self._skip += 1
        if tag in BLOCK_TAGS:
            self._break()

    def handle_endtag(self, tag):
        if tag == 'a' and self._link:
            self.links.append((self._link[0], ' '.join(' '.join(self._link[1]).split())))
            self._link = None
        if tag == 'title':
            self._in_title = False
        if tag in SKIPPED_TAGS and self._skip:
            self._skip -= 1
        if tag in BLOCK_TAGS:
            self._break()

    def handle_data(self, data):
        if self._link is not None:
            self._link[1].append(data)
        if self._in_title:
            self.title += data
        elif not self._skip:
            self._line.append(data)

    def _break(self):
        line = ' '.join(' '.join(self._line).split())
        if line:
            self.lines.append(line)
        self._line = []

    def close(self):
        super().close()
        self._break()


def extract(html, base_url):
    """(title, text, links [(absolute url, link text)]): text has one line per block, repeated lines once."""
    reader = _Reader()
    try:
        reader.feed(html)
        reader.close()
    except Exception:  # broken markup: keep what was read
        reader._break()
    seen, lines = set(), []
    for line in ([reader.description] if reader.description else []) + reader.lines:
        key = line.lower()
        if len(line) > 2 and key not in seen:
            seen.add(key)
            lines.append(line)
    links = []
    for href, text in reader.links:
        absolute = urljoin(base_url, href.strip())
        if absolute.split('#')[0] != base_url.split('#')[0]:
            links.append((absolute.split('#')[0], text))
    return ' '.join(reader.title.split()), '\n'.join(lines), links


def trim(text, limit):
    if len(text) <= limit:
        return text
    cut = text[:limit - 2].rsplit(' ', 1)[0]
    return cut + ' …'


def choose(links, host):
    """Up to MAX_PAGES - 1 same-site links, one per PRIORITY group, best group first."""
    candidates, seen = [], set()
    for url, text in links:
        parts = urlsplit(url)
        key = (parts.path.rstrip('/') or '/').lower()
        if parts.scheme not in ('http', 'https') or not same_site(parts.hostname, host) or key in seen \
                or key == '/' or SKIP.search(parts.path) or parts.query:
            continue
        seen.add(key)
        candidates.append((url, f'{key} {text}'.lower()))
    chosen = []
    for words in PRIORITY:
        for url, haystack in candidates:
            if url not in chosen and any(f' {_words(word)} ' in f' {_words(haystack)} ' for word in words):
                chosen.append(url)
                break
    return chosen[:MAX_PAGES - 1]


def _words(text):
    """'/Our-Story_2' -> 'our story 2': PRIORITY entries match whole words ('story' is not in 'history')."""
    return ' '.join(re.findall(r'[a-z0-9]+', text.lower()))


def read_site(website):
    """{'pages': [{'url', 'title', 'text'}], 'error': ''}: the home page first, then same-site pages chosen by
    PRIORITY. `error` says why nothing could be read (pages is then empty)."""
    try:
        home = normalize(website)
        public_address(urlsplit(home).hostname)  # a clear reason for private or unknown hosts, before any request
        rules = robots_for(home)
        if not allowed(rules, home):
            raise SiteError('The website does not allow automated reading (robots.txt).')
        final, html = get_page(home)
        host = urlsplit(final).hostname
        if not same_site(host, urlsplit(home).hostname):
            rules = robots_for(final)
            if not allowed(rules, final):
                raise SiteError('The website does not allow automated reading (robots.txt).')
    except SiteError as exc:
        return {'pages': [], 'error': str(exc)}
    title, text, links = extract(html, final)
    pages = [{'url': final, 'title': title, 'text': text}] if text else []
    for url in choose(links, host):
        if not allowed(rules, url):
            continue
        try:
            got, html = get_page(url)
        except SiteError:
            continue
        title, text, _ = extract(html, got)
        if text and same_site(urlsplit(got).hostname, host) and all(p['url'] != got for p in pages):
            pages.append({'url': got, 'title': title, 'text': text})
    room = TOTAL_CHARS
    for item in pages:
        limit = min(PAGE_CHARS, room)
        item['text'] = trim(item['text'], limit) if limit > 200 else ''
        room -= len(item['text'])
    pages = [p for p in pages if p['text']]
    if not pages:
        return {'pages': [], 'error': 'The website has little readable text (it may need a browser to show it).'}
    return {'pages': pages, 'error': ''}


CITED_PAGE_CHARS = 60000  # a cited page is read further than a company page: the quote may be anywhere on it


MAX_PDF_BYTES, MAX_PDF_PAGES = 12_000_000, 60


def pdf_text(body):
    """The text of a PDF report. SiteError when it is not whole or has no text."""
    import pymupdf

    try:
        with pymupdf.open(stream=body, filetype='pdf') as document:
            return '\n'.join(page.get_text() for _n, page in zip(range(MAX_PDF_PAGES), document))
    except Exception as exc:  # noqa: BLE001 - a damaged or protected file is a page that cannot be read
        raise SiteError('The PDF could not be read.') from exc


def read_page(url):
    """{'url', 'title', 'text'} of one public web page or PDF report a web search cited (robots.txt respected). SiteError when it
    cannot be read: a private or unknown host, an error answer, another kind of file, or no readable text."""
    url = normalize(url)
    public_address(urlsplit(url).hostname)
    if not allowed(robots_for(url), url):
        raise SiteError('The page does not allow automated reading (robots.txt).')
    report = urlsplit(url).path.lower().endswith('.pdf')
    if report:
        final, status, headers, body = fetch(url, MAX_PDF_BYTES)
        if status >= 400:
            raise SiteError(f'The website answered HTTP {status}.')
    else:
        final, html = get_page(url)
    if urlsplit(final).hostname != urlsplit(url).hostname and not allowed(robots_for(final), final):
        raise SiteError('The page does not allow automated reading (robots.txt).')
    title, text, _ = ('', pdf_text(body), []) if report else extract(html, final)
    if not text.strip():
        raise SiteError('The page has no readable text.')
    return {'url': url, 'title': title, 'text': text[:CITED_PAGE_CHARS]}


# ---- the company's own pictures (D91) ---------------------------------------------------------------------

MAX_PICTURE_BYTES = 12_000_000
PICTURE_HOSTS = ('cdn.shopify.com', 'images.squarespace-cdn.com', 'static.wixstatic.com', 'cdn11.bigcommerce.com')  # where shops keep their own pictures
PICTURE_PAGES = (re.compile(r'/products?/|/collections?/|/shop\b', re.I), re.compile(r'about|story|kitchen|facilit|factory|plant|production|team|how-we|made', re.I))
SRCSET = re.compile(r'\s*(\S+)\s+(\d+)w\s*(?:,|$)')
# Pictures that say "logo" but are other companies' marks: the payment cards a shop takes, badges and press mentions (D103).
NOT_OURS = re.compile(r'(?<![a-z])(?:payments?|visa|master[\s_-]*card|amex|american[\s_-]*express|pay[\s_-]*pal|apple[\s_-]*pay|'
                      r'google[\s_-]*pay|shop[\s_-]*pay|klarna|afterpay|badges?|trust(?:pilot)?|awards?|press|as[\s_-]*seen|'
                      r'featured|partners?)(?![a-z])', re.I)


class _Pictures(HTMLParser):
    """The pictures a page shows: [{'url', 'alt', 'logo', 'shared', 'header'}], the largest size of each, tracking pixels left
    out. `header`: shown in the page's <header>, where a site puts its own logo."""

    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base, self.found, self.headers = base, [], 0

    def add(self, url, alt='', logo=False, shared=False):
        url = urljoin(self.base, (url or '').strip())
        if urlsplit(url).scheme in ('http', 'https'):
            self.found.append({'url': url, 'alt': ' '.join(unescape(alt or '').split())[:200], 'logo': logo, 'shared': shared,
                               'header': self.headers > 0})

    def handle_endtag(self, tag):
        if tag == 'header' and self.headers:
            self.headers -= 1

    def handle_starttag(self, tag, attrs):
        attrs = {k: v or '' for k, v in attrs}
        if tag == 'header':
            self.headers += 1
        if tag == 'meta' and (attrs.get('property') or attrs.get('name') or '').lower() in ('og:image', 'og:image:secure_url', 'twitter:image'):
            self.add(attrs.get('content'), shared=True)
        if tag != 'img' or any(attrs.get(k) in ('1', '0') for k in ('width', 'height')):
            return
        sizes = [(int(w), u) for u, w in SRCSET.findall(attrs.get('srcset') or attrs.get('data-srcset') or '')]
        url = max(sizes)[1] if sizes else attrs.get('src') or attrs.get('data-src')
        marks = ' '.join(attrs.get(k, '') for k in ('alt', 'class', 'id', 'src')).lower()
        self.add(url, attrs.get('alt'), logo='logo' in marks and not NOT_OURS.search(marks))


def _picture_host(host, site):
    host, site = (host or '').lower().removeprefix('www.'), (site or '').lower().removeprefix('www.')
    return host == site or host.endswith(f'.{site}') or host in PICTURE_HOSTS


def site_pictures(website):
    """{'pictures': [{'url', 'page', 'alt', 'logo', 'shared', 'header'}], 'error': ''}: the pictures of the company's home page and up to
    five of its product, about and production pages, once each, from the site's own hosts only. Public addresses and robots.txt
    as for reading the site; nothing is downloaded here."""
    try:
        home = normalize(website)
        public_address(urlsplit(home).hostname)
        rules = robots_for(home)
        if not allowed(rules, home):
            raise SiteError('The website does not allow automated reading (robots.txt).')
        final, html = get_page(home)
    except SiteError as exc:
        return {'pictures': [], 'error': str(exc)}
    site = urlsplit(final).hostname
    _title, _text, links = extract(html, final)
    wanted, seen = [], set()
    for pattern, most in zip(PICTURE_PAGES, (3, 2)):
        for url, _label in links:
            key = url.split('?')[0].rstrip('/')
            if len([w for w in wanted if pattern.search(w)]) < most and same_site(urlsplit(url).hostname, site) and pattern.search(urlsplit(url).path) \
                    and key not in seen and not SKIP.search(urlsplit(url).path):
                seen.add(key)
                wanted.append(url)
    pages = [(final, html)]
    for url in wanted[:MAX_PAGES - 1]:
        if allowed(rules, url):
            try:
                pages.append(get_page(url))
            except SiteError:
                continue
    found, known = [], set()
    for url, body in pages:
        reader = _Pictures(url)
        try:
            reader.feed(body)
            reader.close()
        except Exception:  # noqa: BLE001 - broken markup: keep what was read
            pass
        for picture in reader.found:
            if picture['url'] not in known and _picture_host(urlsplit(picture['url']).hostname, site):
                known.add(picture['url'])
                found.append({**picture, 'page': url})
    return {'pictures': found[:60], 'error': '' if found else 'The website shows no pictures that could be read.'}


def fetch_picture(url):
    """The bytes of one picture the company's site shows (robots.txt and public addresses as above). SiteError unless it is a
    picture of a usual kind."""
    url = normalize(url) if not url.startswith(('http://', 'https://')) else url
    public_address(urlsplit(url).hostname)
    if not allowed(robots_for(url), url):
        raise SiteError('The website does not allow automated reading (robots.txt).')
    _final, status, headers, body = fetch(url, MAX_PICTURE_BYTES)
    kind = (headers.get('content-type') or '').split(';')[0].strip().lower()
    if status >= 400 or kind not in ('image/jpeg', 'image/png', 'image/webp'):
        raise SiteError(f'{url} is not a picture ({kind or status}).')
    return body
