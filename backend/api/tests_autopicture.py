"""Pictures the CIM picks by itself (D79): the cover and a few text pages get the client's own pictures first, then free
Unsplash photos, then AI-generated images; queries and prompts never name the business; it runs once per deal and
never replaces what the broker placed. Unsplash and OpenAI are never called: they are faked."""
import base64
import copy
import json
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from collateral import autopicture, images
from deals.models import Deal, StoredFile
from operations.models import AiCall

from .testing import ApiTestBase
from .tests_stock_images import PHOTO, FakeUnsplash, jpeg
from .views import save_upload

PAGES = [{'key': 'executive-summary', 'title': 'Executive Summary', 'section': 'Executive Summary', 'layout': 'text',
          'body': 'Summary.', 'snapshot': [['Founded', '2016']]},
         {'key': 'business-overview', 'title': 'Business Overview', 'section': 'Company Overview', 'layout': 'text',
          'body': 'Overview.'},
         {'key': 'products-services', 'title': 'Products & Services', 'section': 'Company Overview', 'layout': 'text',
          'body': 'Products.'},
         {'key': 'growth-opportunities', 'title': 'Growth Opportunities', 'section': 'Growth', 'layout': 'text',
          'body': '• A: b', 'points': [{'title': 'A', 'text': 'b'}]}]


class DistinctUnsplash(FakeUnsplash):
    """Unsplash with a different picture behind each photo (the same bytes would be one file on the deal)."""

    def __call__(self, request, timeout=None):
        if 'images.unsplash.com' in request.full_url:
            from .tests_stock_images import FakeResponse

            shade = sum(1 for r in self.calls if 'images.unsplash.com' in r.full_url)
            self.calls.append(request)
            return FakeResponse(jpeg_shade(2400, 1800, shade))
        return super().__call__(request, timeout)


def jpeg_shade(width, height, shade):
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new('RGB', (width, height), (40 + 30 * shade, 90, 60)).save(out, 'JPEG')
    return out.getvalue()


def photos(count):
    found = []
    for n in range(count):
        photo = copy.deepcopy(PHOTO)
        photo['id'] = f'photo{n}'
        found.append(photo)
    return found


class AutoPictureTestBase(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        created = self.create_deal(companyName='Glowworks Candles', website='https://www.glowworks.test',
                                   sellerName='Ann Owner', businessType='Candle making',
                                   description='Glowworks Candles pours soy wax candles by hand and sells them at glowworks.test.')
        self.deal = Deal.objects.get(id=created['_id'])

    def placed(self):
        found = images.placed(self.deal, PAGES)
        return {'cover': found['cover'], **{PAGES[n - 1]['key']: s for n, s in found['pages'].items()}}

    def client_picture(self, width=2400, height=1600, source='company_supplied'):
        stored = save_upload(self.deal, SimpleUploadedFile('shop.jpg', jpeg(width, height), content_type='image/jpeg'),
                             'image', self.broker)
        stored.source_platform = source
        stored.save(update_fields=['source_platform'])
        return stored


@override_settings(UNSPLASH_ACCESS_KEY='test-key', UNSPLASH_APP_NAME='dealhack')
class StockPictureTest(AutoPictureTestBase):
    def run_pictures(self, fake):
        with mock.patch('collateral.stock.urllib.request.urlopen', fake), \
                mock.patch('collateral.autopicture.generate_image') as generate:
            result = autopicture.choose_pictures(self.deal, PAGES)
        generate.assert_not_called()
        return result

    def test_client_pictures_come_first_then_unsplash_photos(self):
        own = self.client_picture()
        fake = DistinctUnsplash(photos=photos(4))
        self.run_pictures(fake)
        placed = self.placed()
        self.assertEqual(placed['cover'].id, own.id)
        self.assertEqual({placed[k].source_platform for k in ('business-overview', 'products-services')}, {'unsplash'})
        self.assertNotIn('executive-summary', placed)  # its snapshot sits beside the text
        self.assertNotIn('growth-opportunities', placed)  # numbered points fill the page
        searches = [r.full_url.lower() for r in fake.calls if '/search/photos' in r.full_url]
        self.assertTrue(searches)
        for url in searches:
            self.assertIn('candle', url)
            self.assertNotIn('glowworks', url)
            self.assertNotIn('owner', url)

    def test_it_runs_once_and_never_replaces_what_the_broker_chose(self):
        fake = DistinctUnsplash(photos=photos(4))
        self.run_pictures(fake)
        cover = self.placed()['cover']
        images.set_placement(self.deal, cover, '', '', '', PAGES)  # the broker takes the cover picture off
        again = DistinctUnsplash(photos=photos(4))
        self.run_pictures(again)
        self.assertIsNone(self.placed()['cover'])
        self.assertEqual(again.calls, [])


@override_settings(UNSPLASH_ACCESS_KEY='', AI_PROVIDERS_ENABLED=['openai'], OPENAI_API_KEY='test-key',
                   OPENAI_API_BASE='https://api.openai.test/v1', OPENAI_IMAGE_MODEL='gpt-image-test')
class GeneratedPictureTest(AutoPictureTestBase):
    def test_without_stock_photos_the_pictures_are_generated_without_naming_the_business(self):
        prompts = []

        def urlopen(request, timeout=None):
            body = json.loads(request.data)
            prompts.append(body)
            width, height = map(int, body['size'].split('x'))
            data = base64.b64encode(jpeg_shade(width, height, len(prompts))).decode()
            from operations.tests_ai_reliability import FakeResponse
            return FakeResponse({'data': [{'b64_json': data}]})

        with mock.patch('operations.ai.urllib.request.urlopen', urlopen):
            autopicture.choose_pictures(self.deal, PAGES)
        placed = self.placed()
        self.assertEqual(placed['cover'].source_platform, 'generated')
        self.assertEqual(placed['business-overview'].source_platform, 'generated')
        self.assertTrue(prompts)
        for body in prompts:
            self.assertEqual(body['model'], 'gpt-image-test')
            text = body['prompt'].lower()
            self.assertIn('candle', text)
            for name in ('glowworks', 'ann owner'):
                self.assertNotIn(name, text)
            self.assertIn('no text', text)
            self.assertIn('soy wax', text)  # what the business sells, from its description without identifiers
        calls = AiCall.objects.filter(deal=self.deal, task_type=autopicture.GENERATE_KIND)
        self.assertEqual(calls.count(), len(prompts))
        self.assertTrue(all(c.cost_usd > 0 for c in calls))

    @override_settings(UNSPLASH_ACCESS_KEY='test-key')
    def test_when_unsplash_refuses_the_picture_is_generated_instead(self):
        from collateral import stock

        def busy(*args, **kwargs):
            raise stock.StockError("Unsplash's hourly limit is reached.", status=503)

        with mock.patch('collateral.autopicture.stock.search', busy), \
                mock.patch('collateral.autopicture.generate_image', side_effect=lambda *a, **k: jpeg_shade(1536, 1024, 1)
                           if k.get('landscape') else jpeg_shade(1024, 1536, len(StoredFile.objects.all()) + 2)):
            autopicture.choose_pictures(self.deal, PAGES)
        self.assertEqual(self.placed()['cover'].source_platform, 'generated')

    def test_a_generated_picture_keeps_its_source(self):
        stored = self.client_picture(source='generated')
        with self.assertRaises(images.ImageError):
            images.set_placement(self.deal, stored, 'cover', 'company_supplied', '', PAGES)


@override_settings(UNSPLASH_ACCESS_KEY='', AI_PROVIDERS_ENABLED=['mock'])
class NoSourceTest(AutoPictureTestBase):
    def test_without_stock_or_openai_nothing_is_placed_and_nothing_fails(self):
        autopicture.choose_pictures(self.deal, PAGES)
        self.assertEqual(StoredFile.objects.filter(deal=self.deal, cim_use__isnull=False).count(), 0)
