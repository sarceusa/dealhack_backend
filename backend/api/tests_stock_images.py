"""Free stock photos from Unsplash on the CIM Images tab (IMG-01). Unsplash is never called: urlopen is faked."""
import copy
import io
import json
import urllib.error
import urllib.parse
from email.message import Message
from unittest import mock

from django.test import override_settings
from PIL import Image

from collateral import images, stock
from deals.models import Deal, StoredFile

from .testing import ApiTestBase

PHOTO = {
    'id': 'abc123', 'width': 4000, 'height': 3000, 'alt_description': 'pouring wax',
    'urls': {'raw': 'https://images.unsplash.com/photo-1?ixid=x', 'small': 'https://images.unsplash.com/photo-1?ixid=x&w=400'},
    'links': {'html': 'https://unsplash.com/photos/abc123',
              'download_location': 'https://api.unsplash.com/photos/abc123/download?ixid=x'},
    'user': {'name': 'Ana Field', 'links': {'html': 'https://unsplash.com/@anafield'}},
    'premium': False,
}


def jpeg(width=2400, height=1800):
    out = io.BytesIO()
    Image.new('RGB', (width, height), (120, 90, 60)).save(out, 'JPEG')
    return out.getvalue()


class FakeResponse:
    def __init__(self, body, headers=None):
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.headers = headers or {}

    def read(self, limit=-1):
        return self.body if limit is None or limit < 0 else self.body[:limit]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeUnsplash:
    """Answers like Unsplash: search, a photo by id, the image file and the download trigger."""

    def __init__(self, photos=None, fail=None, trigger_error=None):
        self.photos = photos if photos is not None else [PHOTO]
        self.fail = fail  # an exception raised for every API call
        self.trigger_error = trigger_error
        self.calls = []

    def __call__(self, request, timeout=None):
        url = request.full_url
        self.calls.append(request)
        parsed = urllib.parse.urlparse(url)
        if self.fail and parsed.netloc == 'api.unsplash.com':
            raise self.fail
        if parsed.netloc == 'images.unsplash.com':
            return FakeResponse(jpeg())
        if parsed.path == '/search/photos':
            return FakeResponse({'total': len(self.photos), 'results': self.photos})
        if parsed.path.endswith('/download'):
            if self.trigger_error:
                raise self.trigger_error
            return FakeResponse({'url': 'https://images.unsplash.com/photo-1'})
        if parsed.path.startswith('/photos/'):
            photo_id = parsed.path.split('/')[2]
            photo = next((p for p in self.photos if p['id'] == photo_id), None)
            if photo is None:
                raise urllib.error.HTTPError(url, 404, 'Not Found', Message(), None)
            return FakeResponse(photo)
        raise AssertionError(f'unexpected request {url}')

    def urls(self):
        return [r.full_url for r in self.calls]


def http_error(code, headers=None):
    message = Message()
    for key, value in (headers or {}).items():
        message[key] = value
    return urllib.error.HTTPError('https://api.unsplash.com/search/photos', code, 'error', message, None)


@override_settings(UNSPLASH_ACCESS_KEY='test-key', UNSPLASH_APP_NAME='dealhack')
class StockClientTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        created = self.create_deal(companyName='Glowworks Candles', website='https://www.glowworks.test',
                                   sellerName='Ann Owner', businessType='Candle making')
        self.deal = Deal.objects.get(id=created['_id'])

    def fake(self, **kwargs):
        fake = FakeUnsplash(**kwargs)
        patcher = mock.patch('collateral.stock.urllib.request.urlopen', fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def test_search_maps_results_with_credits_and_utm_links(self):
        fake = self.fake()
        found = stock.search(self.deal, '  candle making ', 'cover')
        self.assertEqual(found['query'], 'candle making')
        self.assertEqual(found['total'], 1)
        photo = found['results'][0]
        self.assertEqual(photo['id'], 'abc123')
        self.assertEqual(photo['thumb'], PHOTO['urls']['small'])
        self.assertEqual((photo['width'], photo['height']), (4000, 3000))
        self.assertEqual(photo['alt'], 'pouring wax')
        self.assertEqual(photo['photographer'], 'Ana Field')
        self.assertEqual(photo['profileUrl'], 'https://unsplash.com/@anafield?utm_source=dealhack&utm_medium=referral')
        self.assertEqual(photo['photoUrl'], 'https://unsplash.com/photos/abc123?utm_source=dealhack&utm_medium=referral')
        request = fake.calls[0]
        params = urllib.parse.parse_qs(urllib.parse.urlparse(request.full_url).query)
        self.assertEqual(params['orientation'], ['portrait'])  # the cover photo fills the cover's right part (D88)
        self.assertEqual(params['content_filter'], ['high'])
        self.assertEqual(params['per_page'], ['24'])
        self.assertEqual(request.get_header('Authorization'), 'Client-ID test-key')
        self.assertEqual(request.get_header('Accept-version'), 'v1')
        stock.search(self.deal, 'candle making', 'page')
        params = urllib.parse.parse_qs(urllib.parse.urlparse(fake.calls[1].full_url).query)
        self.assertEqual(params['orientation'], ['portrait'])

    def test_plus_photos_and_foreign_hosts_are_refused(self):
        plus = {**copy.deepcopy(PHOTO), 'id': 'plus1', 'premium': True}
        plus_flag = {**copy.deepcopy(PHOTO), 'id': 'plus2', 'plus': True}
        foreign = copy.deepcopy(PHOTO)
        foreign['id'] = 'evil1'
        foreign['urls']['raw'] = 'https://evil.example/x.jpg'
        fake = self.fake(photos=[PHOTO, plus, plus_flag, foreign])
        found = stock.search(self.deal, 'candles', 'page')
        self.assertEqual([p['id'] for p in found['results']], ['abc123'])
        for photo_id in ('plus1', 'plus2', 'evil1'):
            with self.assertRaises(stock.StockError):
                stock.fetch(photo_id)
        self.assertFalse([u for u in fake.urls() if 'evil.example' in u or 'images.unsplash.com' in u])

    def test_a_query_naming_the_business_is_refused_and_not_sent(self):
        fake = self.fake()
        for query in ('GLOWWORKS CANDLES workshop', 'glowworks.test', 'www.glowworks.test shop', 'ann owner'):
            with self.assertRaises(stock.StockError) as caught:
                stock.search(self.deal, query, 'page')
            self.assertEqual(caught.exception.status, 400, query)
        self.assertEqual(fake.calls, [])

    def test_rate_limit_and_errors_are_plain_503s(self):
        cases = [(http_error(403, {'X-Ratelimit-Remaining': '0'}), 'hourly limit'),
                 (http_error(401), 'access key'),
                 (urllib.error.URLError('down'), 'Unsplash')]
        for error, words in cases:
            self.fake(fail=error)
            with self.assertRaises(stock.StockError) as caught:
                stock.search(self.deal, 'candles', 'page')
            self.assertEqual(caught.exception.status, 503)
            self.assertIn(words, str(caught.exception))
            self.assertNotIn('test-key', str(caught.exception))

    @override_settings(UNSPLASH_ACCESS_KEY='')
    def test_without_a_key_search_says_how_to_connect(self):
        fake = self.fake()
        self.assertFalse(stock.connected())
        with self.assertRaises(stock.StockError) as caught:
            stock.search(self.deal, 'candles', 'page')
        self.assertEqual(caught.exception.status, 503)
        self.assertIn('UNSPLASH_ACCESS_KEY', str(caught.exception))
        self.assertEqual(fake.calls, [])

    def test_suggested_query_uses_the_industry_without_identifiers(self):
        self.deal.industry = 'Glowworks Candle making'
        self.deal.save(update_fields=['industry'])
        self.assertEqual(stock.suggested_query(self.deal), 'candle making')
        self.deal.industry = 'Glowworks Candles'
        self.deal.save(update_fields=['industry'])
        self.assertEqual(stock.suggested_query(self.deal), '')

    def test_fetch_downloads_from_unsplash_with_provenance(self):
        fake = self.fake()
        data, provenance = stock.fetch('abc123')
        self.assertTrue(data.startswith(b'\xff\xd8'))
        download = next(u for u in fake.urls() if 'images.unsplash.com' in u)
        self.assertTrue(download.startswith('https://images.unsplash.com/photo-1?ixid=x&w=2400&fm=jpg&q=85'))
        self.assertEqual(provenance['provider'], 'unsplash')
        self.assertEqual(provenance['id'], 'abc123')
        self.assertEqual(provenance['photographer'], 'Ana Field')
        self.assertEqual(provenance['licence'], 'Unsplash License')
        self.assertEqual(provenance['downloadLocation'], PHOTO['links']['download_location'])
        self.assertEqual(provenance['thumbUrl'], PHOTO['urls']['small'])
        self.assertIn('utm_source=dealhack', provenance['photoUrl'])
        self.assertTrue(provenance['addedAt'])
        with self.assertRaises(stock.StockError):
            stock.fetch('../../etc')

    def test_unsplash_source_is_set_only_by_the_stock_flow(self):
        def picture(name, platform=None):
            return StoredFile.objects.create(deal=self.deal, category='image', original_name=name,
                                             storage_key=f'x/{name}', source_platform=platform)

        uploaded = picture('own.jpg')
        with self.assertRaises(images.ImageError):
            images.set_placement(self.deal, uploaded, 'cover', 'unsplash', '', [])
        from_stock = picture('unsplash-abc123.jpg', 'unsplash')
        with self.assertRaises(images.ImageError):
            images.set_placement(self.deal, from_stock, 'cover', 'company_supplied', '', [])
        self.assertEqual(images.SOURCES['unsplash'], 'Free stock (Unsplash)')


@override_settings(UNSPLASH_ACCESS_KEY='test-key', UNSPLASH_APP_NAME='dealhack')
class StockApiTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal_id = self.create_deal(companyName='Glowworks Candles', businessType='Candle making')['_id']
        self.url = f'/api/deals/{self.deal_id}/images/stock'

    def fake(self, **kwargs):
        fake = FakeUnsplash(**kwargs)
        patcher = mock.patch('collateral.stock.urllib.request.urlopen', fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def add(self, photo_id='abc123'):
        return self.send('post', self.url, {'photoId': photo_id})

    def test_search_endpoint_and_access(self):
        from operations.models import AuditEvent  # noqa: F401 - keeps the import list in one place

        self.fake()
        start = self.client.get(self.url)
        self.assertEqual(start.status_code, 200)
        self.assertTrue(start.json()['connected'])
        self.assertEqual(start.json()['suggested'], 'candle making')
        self.assertIn('utm_source=dealhack', start.json()['unsplashUrl'])
        found = self.client.get(self.url, {'q': 'candle making', 'slot': 'cover'})
        self.assertEqual(found.status_code, 200)
        self.assertEqual(found.json()['results'][0]['photographer'], 'Ana Field')
        self.assertNotIn('test-key', found.content.decode())
        refused = self.client.get(self.url, {'q': 'glowworks candles', 'slot': 'page'})
        self.assertEqual(refused.status_code, 400)
        self.sign_out()
        self.make_user('sf@example.com', 'Sam Sf', self.sf, 'broker')
        self.sign_in('sf@example.com')
        self.assertEqual(self.client.get(self.url).status_code, 404)

    @override_settings(UNSPLASH_ACCESS_KEY='')
    def test_search_without_a_key_is_a_plain_503(self):
        self.fake()
        self.assertFalse(self.client.get(self.url).json()['connected'])
        response = self.client.get(self.url, {'q': 'candles'})
        self.assertEqual(response.status_code, 503)
        self.assertIn('UNSPLASH_ACCESS_KEY', response.json()['error'])

    def test_adding_a_photo_stores_it_with_private_provenance(self):
        from operations.models import AuditEvent

        fake = self.fake()
        response = self.add()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['notice'], 'Photo added. Choose where it appears below.')
        added = [f for f in response.json()['deal']['files'] if f['category'] == 'image']
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0]['source'], 'unsplash')
        self.assertEqual(added[0]['name'], 'unsplash-abc123.jpg')
        self.assertEqual(added[0]['credit']['photographer'], 'Ana Field')
        self.assertEqual(added[0]['credit']['thumbUrl'], PHOTO['urls']['small'])
        stored = StoredFile.objects.get(id=added[0]['_id'])
        self.assertEqual(stored.provenance['id'], 'abc123')
        self.assertEqual(stored.license_name, 'Unsplash License')
        self.assertIn('unsplash.com/photos/abc123', stored.license_url)
        triggers = [r for r in fake.calls if r.full_url.startswith('https://api.unsplash.com/photos/abc123/download')]
        self.assertEqual(len(triggers), 1)
        self.assertEqual(triggers[0].get_header('Authorization'), 'Client-ID test-key')
        self.assertTrue(AuditEvent.objects.filter(action='cim.stock_image_added', data__photo='abc123').exists())

    def test_an_added_photo_is_placed_like_an_upload(self):
        self.fake()
        file_id = next(f['_id'] for f in self.add().json()['deal']['files'] if f['category'] == 'image')
        placed = self.send('patch', f'/api/deals/{self.deal_id}/files/{file_id}/image', {'use': 'cover', 'source': 'unsplash'})
        self.assertEqual(placed.status_code, 200, placed.content)
        self.assertEqual(StoredFile.objects.get(id=file_id).cim_use, 'cover')

    def test_the_same_photo_twice_is_one_file_and_one_trigger(self):
        from operations.models import Job

        fake = self.fake()
        first = self.add()
        second = self.add()
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()['notice'], 'This photo is already on the deal.')
        self.assertEqual(StoredFile.objects.filter(deal_id=self.deal_id, category='image').count(), 1)
        self.assertEqual(len([u for u in fake.urls() if '/download' in u]), 1)
        self.assertEqual(Job.objects.filter(kind='unsplash_download').count(), 1)
        self.assertEqual(first.json()['deal']['files'], second.json()['deal']['files'])

    def test_a_failed_download_trigger_never_undoes_the_add(self):
        from operations.models import Job

        self.fake(trigger_error=urllib.error.URLError('down'))
        response = self.add()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(StoredFile.objects.filter(deal_id=self.deal_id, category='image').count(), 1)
        job = Job.objects.get(kind='unsplash_download')
        self.assertNotEqual(job.status, Job.Status.SUCCEEDED)
        self.assertTrue(job.error)

    def test_a_plus_photo_is_refused_and_nothing_is_stored(self):
        self.fake(photos=[{**copy.deepcopy(PHOTO), 'premium': True}])
        response = self.add()
        self.assertEqual(response.status_code, 400)
        self.assertFalse(StoredFile.objects.filter(deal_id=self.deal_id, category='image').exists())

    def test_the_owner_cannot_add(self):
        from accounts.models import User

        from .testing import PASSWORD

        self.fake()
        self.sign_out()
        User.objects.create_user('owner@example.com', password=PASSWORD, full_name='Olive Owner', is_owner=True)
        self.sign_in('owner@example.com')
        self.assertEqual(self.add().status_code, 403)


@override_settings(UNSPLASH_ACCESS_KEY='test-key', UNSPLASH_APP_NAME='dealhack')
class StockReviewFixesTest(ApiTestBase):
    """Findings of the final review: the name check, plain errors for odd replies, the trigger never blocking."""

    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal_id = self.create_deal(companyName='Glowworks Candles', businessType='Candle making')['_id']
        self.deal = Deal.objects.get(id=self.deal_id)

    def fake(self, **kwargs):
        fake = FakeUnsplash(**kwargs)
        patcher = mock.patch('collateral.stock.urllib.request.urlopen', fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def test_a_query_naming_part_of_the_company_name_is_refused(self):
        Deal.objects.filter(id=self.deal_id).update(company_name='Glowworks Candles LLC', website='')
        self.deal.refresh_from_db()
        fake = self.fake()
        for query in ('glowworks candles', 'Glowworks', 'glowworks shop interior'):
            with self.assertRaises(stock.StockError) as caught:
                stock.search(self.deal, query, 'page')
            self.assertEqual(caught.exception.status, 400, query)
        self.assertEqual(fake.calls, [])
        self.assertEqual(stock.search(self.deal, 'candle making', 'page')['total'], 1)

    def test_a_dropped_connection_or_odd_reply_is_a_plain_503(self):
        import http.client

        for error in (http.client.IncompleteRead(b'{"res'), http.client.RemoteDisconnected('closed')):
            self.fake(fail=error)
            with self.assertRaises(stock.StockError) as caught:
                stock.search(self.deal, 'candles', 'page')
            self.assertEqual(caught.exception.status, 503)

        def odd(body):
            return mock.patch('collateral.stock.urllib.request.urlopen', lambda request, timeout=None: FakeResponse(body))

        with odd(b'null'), self.assertRaises(stock.StockError) as caught:
            stock.search(self.deal, 'candles', 'page')
        self.assertEqual(caught.exception.status, 503)
        with odd({'total': 2, 'results': ['nope', PHOTO]}):
            self.assertEqual([p['id'] for p in stock.search(self.deal, 'candles', 'page')['results']], ['abc123'])
        with odd(b'[]'), self.assertRaises(stock.StockError) as caught:
            stock.fetch('abc123')
        self.assertEqual(caught.exception.status, 503)

    @override_settings(JOBS_INLINE_BACKGROUND=True)
    def test_the_download_trigger_never_runs_inside_the_add_request(self):
        from operations.models import Job

        fake = self.fake()
        response = self.send('post', f'/api/deals/{self.deal_id}/images/stock', {'photoId': 'abc123'})
        self.assertEqual(response.status_code, 200)
        self.assertFalse([u for u in fake.urls() if '/download' in u])
        self.assertEqual(Job.objects.get(kind='unsplash_download').status, Job.Status.QUEUED)
