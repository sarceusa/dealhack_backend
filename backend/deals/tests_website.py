"""Reading a company website for research: public addresses only, robots.txt, same-site pages, readable text.

The network is replaced by a fake web (website._resolve and website._request), except the last test, which reads
from a local HTTP server to check that a connection goes to the address that was checked.
"""
import gzip
import http.server
import ipaddress
import socket
import threading
from unittest import mock

from django.test import SimpleTestCase

from deals import website

PUBLIC = '93.184.216.34'
HTML = {'Content-Type': 'text/html; charset=utf-8'}
HOME = '''<html><head><title>Acme Pet Supply | Natural Dog Treats</title>
<meta name="description" content="Natural dog treats made in Oregon.">
<style>.x{color:red}</style><script>var tracking = "secret";</script></head>
<body><nav><a href="/cart">Cart</a> <a href="/about-us">About us</a></nav>
<h1>Natural dog treats</h1><p>We make single-ingredient treats in Portland, Oregon.</p>
<p>We make single-ingredient treats in Portland, Oregon.</p>
<a href="/collections/all">Shop all treats</a> <a href="/faq">FAQ</a> <a href="https://other.test/about">Partner</a>
<a href="/pages/shipping-policy">Shipping</a> <a href="mailto:hi@acme.test">Email</a> <a href="#top">Top</a>
<a href="/privacy-policy">Privacy</a> <a href="/blog/news-1">News</a> <a href="/catalog.pdf">Catalog</a>
<footer>&copy; 2026 Acme. All rights reserved.</footer></body></html>'''


def page(text, title='Page'):
    return 200, HTML, f'<html><head><title>{title}</title></head><body><p>{text}</p></body></html>'


class FakeWeb:
    """DNS and HTTP for tests: pages {url: (status, headers, body)}; unknown URLs answer 404."""

    def __init__(self, pages, hosts=None):
        self.pages = pages
        self.hosts = {'acme.test': PUBLIC, 'www.acme.test': PUBLIC, 'other.test': PUBLIC, **(hosts or {})}
        self.requested = []

    def resolve(self, host):
        try:
            ipaddress.ip_address(host)
            return [host]
        except ValueError:
            pass
        if host not in self.hosts:
            raise website.SiteError(f'{host} could not be found')
        return [self.hosts[host]]

    def request(self, url, ip):
        self.requested.append(url)
        status, headers, body = self.pages.get(url, (404, HTML, '<p>Not found</p>'))
        if isinstance(body, Exception):
            raise body
        return status, {k.lower(): v for k, v in headers.items()}, body.encode() if isinstance(body, str) else body

    def patch(self):
        return mock.patch.multiple(website, _resolve=self.resolve, _request=self.request)


def read(pages, site='acme.test', hosts=None):
    web = FakeWeb(pages, hosts)
    with web.patch():
        return website.read_site(site), web


SITE = {
    'https://acme.test/': (200, HTML, HOME),
    'https://acme.test/about-us': page('Founded by two dog owners who wanted better treats.', 'About'),
    'https://acme.test/collections/all': page('Beef liver bites. Salmon skin rolls.', 'Shop'),
    'https://acme.test/faq': (200, {**HTML, 'Content-Encoding': 'gzip'},
                              gzip.compress(b'<html><body><p>Orders ship within 2 business days.</p></body></html>')),
    'https://acme.test/pages/shipping-policy': page('Free shipping on orders over $50.', 'Shipping'),
}


class WebsiteReaderTest(SimpleTestCase):
    def test_a_bare_domain_is_read_over_https(self):
        self.assertEqual(website.normalize(' Acme.test/shop '), 'https://acme.test/shop')
        self.assertEqual(website.normalize('http://acme.test'), 'http://acme.test/')

    def test_addresses_that_are_not_public_web_addresses_are_refused(self):
        for site in ('http://localhost', 'http://10.0.0.5', 'http://169.254.169.254/latest/meta-data',
                     'http://[::1]/', 'http://[::ffff:10.0.0.1]/', 'ftp://acme.test', 'http://user:pw@acme.test',
                     'http://acme.test:8080', 'javascript:alert(1)', ''):
            with self.subTest(site=site):
                result, web = read(SITE, site, hosts={'localhost': '127.0.0.1'})
                self.assertEqual(result['pages'], [])
                self.assertTrue(result['error'])
                self.assertEqual(web.requested, [])

    def test_a_redirect_into_a_private_network_is_refused(self):
        pages = {'https://acme.test/': (302, {'Location': 'http://intranet.acme.test/admin'}, '')}
        result, web = read(pages, hosts={'intranet.acme.test': '10.1.2.3'})
        self.assertEqual(result['pages'], [])
        self.assertIn('not a public web address', result['error'])
        self.assertNotIn('http://intranet.acme.test/admin', web.requested)

    def test_the_home_page_and_the_most_useful_same_site_pages_are_read(self):
        result, web = read(SITE)
        self.assertEqual(result['error'], '')
        self.assertEqual([p['url'] for p in result['pages']], [
            'https://acme.test/', 'https://acme.test/about-us', 'https://acme.test/collections/all',
            'https://acme.test/faq', 'https://acme.test/pages/shipping-policy'])
        for skipped in ('cart', 'other.test', 'privacy', 'blog', 'catalog.pdf'):
            self.assertFalse(any(skipped in url for url in web.requested), skipped)
        home = result['pages'][0]
        self.assertEqual(home['title'], 'Acme Pet Supply | Natural Dog Treats')
        self.assertIn('Natural dog treats made in Oregon.', home['text'])  # the meta description
        self.assertEqual(home['text'].count('We make single-ingredient treats in Portland, Oregon.'), 1)
        for hidden in ('tracking', 'color:red', 'Cart', 'All rights reserved'):
            self.assertNotIn(hidden, home['text'])
        self.assertIn('Orders ship within 2 business days.', result['pages'][3]['text'])  # gzip decoded

    def test_pages_are_chosen_by_whole_words(self):
        links = [('https://acme.test/history-of-tea', 'History of tea'), ('https://acme.test/workshop', 'Workshops'),
                 ('https://acme.test/our-story', 'Our story'), ('https://acme.test/catalogue', 'Catalogue')]
        self.assertEqual(website.choose(links, 'acme.test'),
                         ['https://acme.test/our-story', 'https://acme.test/catalogue'])

    def test_robots_txt_that_disallows_reading_stops_the_research(self):
        pages = {**SITE, 'https://acme.test/robots.txt': (200, {'Content-Type': 'text/plain'}, 'User-agent: *\nDisallow: /')}
        result, web = read(pages)
        self.assertEqual(result['pages'], [])
        self.assertIn('robots.txt', result['error'])
        self.assertEqual(web.requested, ['https://acme.test/robots.txt'])

    def test_pages_robots_txt_disallows_are_skipped(self):
        pages = {**SITE, 'https://acme.test/robots.txt': (200, {'Content-Type': 'text/plain'},
                                                          'User-agent: *\nDisallow: /about')}
        result, web = read(pages)
        self.assertNotIn('https://acme.test/about-us', web.requested)
        self.assertEqual(len(result['pages']), 4)

    def test_an_unreachable_site_reports_why(self):
        result, _ = read({'https://acme.test/': (0, {}, socket.timeout('timed out'))})
        self.assertEqual(result['pages'], [])
        self.assertIn('could not be reached', result['error'])

    def test_error_pages_and_files_that_are_not_web_pages_are_not_read(self):
        result, _ = read({'https://acme.test/': (403, HTML, 'Forbidden')})
        self.assertIn('HTTP 403', result['error'])
        result, _ = read({'https://acme.test/': (200, {'Content-Type': 'application/json'}, '{"a": 1}')})
        self.assertIn('not a web page', result['error'])

    def test_long_pages_are_trimmed(self):
        long_text = ' '.join(f'Sentence number {i} about the treats.' for i in range(3000))
        pages = {**SITE, 'https://acme.test/': (200, HTML, f'<a href="/about-us">About</a><p>{long_text}</p>'),
                 'https://acme.test/about-us': page(long_text)}
        result, _ = read(pages)
        self.assertTrue(all(len(p['text']) <= website.PAGE_CHARS for p in result['pages']))
        self.assertLessEqual(sum(len(p['text']) for p in result['pages']), website.TOTAL_CHARS)

    def test_a_site_without_readable_text_says_so(self):
        result, _ = read({'https://acme.test/': (200, HTML, '<html><body><div id="root"></div></body></html>')})
        self.assertEqual(result['pages'], [])
        self.assertIn('little readable text', result['error'])


class PinnedConnectionTest(SimpleTestCase):
    def test_the_connection_goes_to_the_checked_address_with_the_site_name(self):
        seen = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen['host'] = self.headers['Host']
                body = b'<html><body><p>Hello from the pinned address.</p></body></html>'
                self.send_response(200)
                self.send_header('Content-Type', 'text/html')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            # "pinned.invalid" never resolves: the request can only succeed by connecting to the given address.
            status, headers, body = website._request(f'http://pinned.invalid:{port}/', '127.0.0.1')
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(status, 200)
        self.assertIn(b'Hello from the pinned address.', body)
        self.assertEqual(seen['host'], f'pinned.invalid:{port}')
