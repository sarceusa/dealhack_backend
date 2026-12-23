"""Pictures the CIM picks by itself (D79): the cover and a few text pages get the client's own pictures first, then free
Unsplash photos, then AI-generated images; queries and prompts never name the business; each CIM fills the slots still
empty (D93), never replaces what the broker placed and never fills a slot the broker emptied. Unsplash and OpenAI are never called: they are faked."""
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
         {'key': 'operations-team', 'title': 'Operations & Team', 'section': 'Company Overview', 'layout': 'text',
          'body': 'Operations.'},
         {'key': 'reason-for-sale-transition', 'title': 'Reason for Sale & Transition', 'section': 'Growth',
          'layout': 'text', 'body': 'Retiring.'},
         {'key': 'products-services', 'title': 'Products & Services', 'section': 'Company Overview', 'layout': 'text',
          'body': 'Products.'},
         {'key': 'growth-opportunities', 'title': 'Growth Opportunities', 'section': 'Growth', 'layout': 'text',
          'body': '• A: b', 'points': [{'title': 'A', 'text': 'b'}]},
         {'key': 'industry-market', 'title': 'Industry & Market', 'section': 'Company Overview', 'layout': 'text',
          'body': 'Demand for home fragrance is steady.'}]
# The same CIM with a customers page: a stock photo may show customers of the category, captioned "Illustrative image" (D93).
WITH_CUSTOMERS = PAGES + [{'key': 'customers-market', 'title': 'Customers & Market', 'section': 'Company Overview',
                           'layout': 'text', 'body': 'Repeat buyers order seasonal scents.'}]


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

    def placed(self, pages=PAGES):
        found = images.placed(self.deal, pages)
        return {'cover': found['cover'], **{pages[n - 1]['key']: s for n, s in found['pages'].items()}}

    def client_picture(self, width=2400, height=1600, source='company_supplied'):
        stored = save_upload(self.deal, SimpleUploadedFile('shop.jpg', jpeg(width, height), content_type='image/jpeg'),
                             'image', self.broker)
        stored.source_platform = source
        stored.save(update_fields=['source_platform'])
        return stored


@override_settings(UNSPLASH_ACCESS_KEY='test-key', UNSPLASH_APP_NAME='dealhack')
class StockPictureTest(AutoPictureTestBase):
    def run_pictures(self, fake, pages=PAGES):
        with mock.patch('collateral.stock.urllib.request.urlopen', fake), \
                mock.patch('collateral.autopicture.generate_image') as generate:
            result = autopicture.choose_pictures(self.deal, pages)
        generate.assert_not_called()
        return result

    def test_client_pictures_come_first_then_unsplash_photos(self):
        own = self.client_picture()
        fake = DistinctUnsplash(photos=photos(4))
        self.run_pictures(fake)
        placed = self.placed()
        self.assertEqual(placed['cover'].id, own.id)
        self.assertEqual(placed['industry-market'].source_platform, 'unsplash')  # the category, not the company
        # a stock photo of a team or a product would pass for the company's own (D88)
        self.assertNotIn('operations-team', placed)
        self.assertNotIn('products-services', placed)
        self.assertNotIn('reason-for-sale-transition', placed)  # no generic deal imagery such as a handshake (D85)
        self.assertNotIn('executive-summary', placed)  # its snapshot sits beside the text
        self.assertNotIn('growth-opportunities', placed)  # numbered points fill the page
        searches = [r.full_url.lower() for r in fake.calls if '/search/photos' in r.full_url]
        self.assertTrue(searches)
        for url in searches:
            self.assertIn('candle', url)
            self.assertNotIn('glowworks', url)
            self.assertNotIn('owner', url)

    def test_the_customers_page_may_show_a_stock_photo_but_never_the_products_or_the_team(self):
        self.run_pictures(DistinctUnsplash(photos=photos(6)), WITH_CUSTOMERS)
        placed = self.placed(WITH_CUSTOMERS)
        self.assertEqual(placed['customers-market'].source_platform, 'unsplash')
        self.assertNotIn('products-services', placed)  # these would pass for the company's own (D88)
        self.assertNotIn('operations-team', placed)

    def test_a_later_cim_fills_a_slot_still_empty_and_leaves_the_filled_ones(self):
        self.run_pictures(DistinctUnsplash(photos=photos(1)))  # one photo found: the cover takes it, the industry page stays empty
        first = self.placed()
        self.assertNotIn('industry-market', first)
        self.run_pictures(DistinctUnsplash(photos=photos(5)))  # REGENERATE CIM
        found = self.placed()
        self.assertEqual(found['cover'].id, first['cover'].id)
        self.assertEqual(found['industry-market'].source_platform, 'unsplash')

    def test_a_picture_the_broker_took_off_is_not_put_back_even_their_own(self):
        own = self.client_picture(source='licensed')
        self.run_pictures(DistinctUnsplash(photos=photos(4)))
        self.assertEqual(self.placed()['cover'].id, own.id)
        images.set_placement(self.deal, own, '', '', '', PAGES)  # the broker wants no cover picture
        self.run_pictures(DistinctUnsplash(photos=photos(4)))
        self.assertIsNone(self.placed()['cover'])

    def test_a_picture_whose_file_the_broker_deleted_is_not_put_back(self):
        own = self.client_picture(source='licensed')
        self.client_picture(width=2600, height=1700, source='licensed')  # another of theirs that would fit
        self.run_pictures(DistinctUnsplash(photos=photos(4)))
        self.assertEqual(self.placed()['cover'].id, own.id)
        response = self.send('delete', f'/api/deals/{self.deal.id}/files/{own.id}')
        self.assertEqual(response.status_code, 200, response.content)
        self.run_pictures(DistinctUnsplash(photos=photos(4)))
        self.assertIsNone(self.placed()['cover'])

    def test_it_runs_once_and_never_replaces_what_the_broker_chose(self):
        fake = DistinctUnsplash(photos=photos(4))
        self.run_pictures(fake)
        cover = self.placed()['cover']
        images.set_placement(self.deal, cover, '', '', '', PAGES)  # the broker takes the cover picture off
        again = DistinctUnsplash(photos=photos(4))
        self.run_pictures(again)
        self.assertIsNone(self.placed()['cover'])
        self.assertEqual(again.calls, [])


@override_settings(UNSPLASH_ACCESS_KEY='', AI_PROVIDERS_ENABLED=['openai'], OPENAI_API_KEY='test-key', CIM_GENERATE_PICTURES=True,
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
        self.assertEqual(placed['industry-market'].source_platform, 'generated')
        self.assertNotIn('operations-team', placed)  # never a made-up picture of the company's people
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


class PictureSubjectTest(AutoPictureTestBase):
    def test_the_search_names_what_the_business_sells_not_only_its_type(self):
        # Seen in a real run: "e-commerce products" found a papaya and make-up for a candle maker.
        self.deal.industry = 'E-commerce'
        self.deal.description = ('Maple Hollow is an e-commerce business selling hand-poured soy lanterns and home fragrance '
                                 'directly to customers.')
        self.deal.save(update_fields=['industry', 'description'])
        self.assertEqual(autopicture._subject(self.deal), 'hand-poured soy lanterns')
        self.deal.description = 'A store.'
        self.deal.save(update_fields=['description'])
        # D103: a generic business type alone says nothing a photo can show ("e-commerce customers" found a card reader
        # for an oatmeal brand).
        self.assertEqual(autopicture._subject(self.deal), '')
        self.deal.industry = 'Candle making'
        self.deal.save(update_fields=['industry'])
        self.assertEqual(autopicture._subject(self.deal), 'candle making')

    def test_without_a_description_the_cims_own_words_name_what_it_sells(self):
        self.deal.industry, self.deal.description = 'E-commerce', ''
        self.deal.save(update_fields=['industry', 'description'])
        pages = [{'key': 'executive-summary', 'lede': 'DealPipe presents Glowworks Candles (glowworks.test/?utm_source=chatgpt.com), an '
                  'established brand offering high-protein overnight oatmeal in a variety of flavors.'}]
        self.assertEqual(autopicture._subject(self.deal, pages), 'high-protein overnight oatmeal')


@override_settings(UNSPLASH_ACCESS_KEY='test-key', UNSPLASH_APP_NAME='dealhack')
class GenericSubjectTest(AutoPictureTestBase):
    def test_a_page_gets_no_stock_photo_when_only_a_generic_business_type_is_known(self):
        self.deal.industry, self.deal.description = 'E-commerce', ''
        self.deal.save(update_fields=['industry', 'description'])
        fake = DistinctUnsplash(photos=photos(6))
        with mock.patch('collateral.stock.urllib.request.urlopen', fake), \
                mock.patch('collateral.autopicture.generate_image') as generate:
            autopicture.choose_pictures(self.deal, WITH_CUSTOMERS)
        generate.assert_not_called()
        placed = self.placed(WITH_CUSTOMERS)
        self.assertNotIn('customers-market', placed)
        self.assertNotIn('industry-market', placed)
        searches = [r.full_url.lower() for r in fake.calls if '/search/photos' in r.full_url]
        self.assertFalse(any('customers' in u for u in searches), searches)


def png_shade(width, height, shade):
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new('RGB', (width, height), (shade, 120, 200 - shade)).save(out, 'PNG')
    return out.getvalue()


@override_settings(CIM_WEBSITE_PICTURES=True)
class WebsitePictureTest(AutoPictureTestBase):
    """With no pictures uploaded, the company's own website supplies them (D91): its logo, a large picture on the cover, products on
    the products page, and on the operations page only a picture about the work."""
    SITE = [{'url': 'https://glowworks.test/logo.png', 'page': 'https://glowworks.test/', 'alt': 'Glowworks logo', 'logo': True, 'shared': False},
            {'url': 'https://glowworks.test/hero.jpg', 'page': 'https://glowworks.test/', 'alt': '', 'logo': False, 'shared': True},
            {'url': 'https://glowworks.test/products/amber.jpg', 'page': 'https://glowworks.test/products/amber', 'alt': 'Amber candle', 'logo': False, 'shared': False},
            {'url': 'https://glowworks.test/tiny.jpg', 'page': 'https://glowworks.test/', 'alt': 'Small', 'logo': False, 'shared': False},
            {'url': 'https://glowworks.test/pages/our-workshop/pouring.jpg', 'page': 'https://glowworks.test/pages/our-workshop', 'alt': 'Pouring wax in our workshop', 'logo': False, 'shared': False}]
    BYTES = {'logo.png': (600, 200), 'hero.jpg': (2400, 1500), 'amber.jpg': (1200, 1200), 'tiny.jpg': (300, 200), 'pouring.jpg': (1600, 1067)}

    def fetch(self, url):
        name = url.rsplit('/', 1)[1]
        return png_shade(*self.BYTES[name], shade=list(self.BYTES).index(name) * 40)

    def run_site(self, pictures=None):
        self.fetched = []

        def fetch(url):
            self.fetched.append(url)
            return self.fetch(url)
        with mock.patch('deals.website.site_pictures', return_value={'pictures': pictures if pictures is not None else self.SITE, 'error': ''}) as read, \
                mock.patch('deals.website.fetch_picture', side_effect=fetch):
            placed = autopicture.website_pictures(self.deal, PAGES)
        return placed, read

    def test_the_site_supplies_the_logo_the_cover_and_the_pages_when_nothing_was_uploaded(self):
        placed, read = self.run_site()
        self.assertIn('glowworks.test', read.call_args[0][0])  # the deal's own website
        found = self.placed()
        logo = images.placed(self.deal, PAGES)['logo']
        self.assertEqual(logo.provenance['picture'], 'https://glowworks.test/logo.png')
        self.assertEqual(found['cover'].provenance['picture'], 'https://glowworks.test/hero.jpg')
        self.assertEqual(found['products-services'].provenance['picture'], 'https://glowworks.test/products/amber.jpg')
        self.assertEqual(found['operations-team'].provenance['picture'], 'https://glowworks.test/pages/our-workshop/pouring.jpg')
        self.assertTrue(all(s.source_platform == 'company_website' for s in (logo, found['cover'], found['products-services'])))
        self.assertEqual(found['cover'].provenance['page'], 'https://glowworks.test/')
        self.assertNotIn('industry-market', found)  # the company's pictures show the company, not its market
        self.assertEqual(set(placed), {'logo', 'cover', 'key:products-services', 'key:operations-team'})

    def test_a_picture_about_something_else_never_goes_on_the_operations_page(self):
        self.run_site([p for p in self.SITE if 'pouring' not in p['url']])
        self.assertNotIn('operations-team', self.placed())

    def test_the_brokers_own_pictures_come_first_and_the_site_is_not_read(self):
        self.client_picture()
        placed, read = self.run_site()
        self.assertEqual(placed, {})
        read.assert_not_called()

    def test_a_stock_picture_the_cim_placed_gives_way_and_one_the_broker_placed_does_not(self):
        stock_cover = self.client_picture(source='unsplash')
        images.set_placement(self.deal, stock_cover, 'cover', 'unsplash', '', PAGES)
        from operations.models import Job

        Job.objects.create(kind=autopicture.KIND, idempotency_key=f'cim-pictures:{self.deal.id}', deal=self.deal, status=Job.Status.SUCCEEDED,
                           checkpoint={'placed': {'cover': 'unsplash'}})
        self.run_site()
        self.assertEqual(self.placed()['cover'].source_platform, 'company_website')
        mine = self.client_picture(width=2000, height=1400, source='licensed')
        images.set_placement(self.deal, mine, 'cover', 'licensed', 'Bought for this CIM', PAGES)
        self.run_site()
        self.assertEqual(self.placed()['cover'].id, mine.id)

    def test_it_can_be_turned_off(self):
        with override_settings(CIM_WEBSITE_PICTURES=False):
            placed, read = self.run_site()
        self.assertEqual(placed, {})
        read.assert_not_called()

    def test_a_site_that_could_not_be_read_is_read_again_by_the_next_cim(self):
        with mock.patch('deals.website.site_pictures', return_value={'pictures': [], 'error': 'glowworks.test is not a public web address, so it is not read.'}):
            self.assertEqual(autopicture.website_pictures(self.deal, PAGES), {})
        placed, read = self.run_site()  # REGENERATE CIM
        read.assert_called_once()
        self.assertEqual(self.placed()['cover'].source_platform, 'company_website')
        self.assertEqual(self.deal.auto_research['pictures']['error'], '')

    def test_a_place_the_broker_emptied_is_not_filled_from_the_site(self):
        stock_cover = self.client_picture(source='unsplash')
        images.set_placement(self.deal, stock_cover, 'cover', 'unsplash', '', PAGES)
        images.set_placement(self.deal, stock_cover, '', '', '', PAGES)  # the broker takes it off: no cover picture
        self.run_site()
        self.assertIsNone(self.placed()['cover'])

    def test_the_site_is_read_once_and_a_picture_the_broker_removed_is_not_put_back(self):
        self.run_site()
        cover = self.placed()['cover']
        images.set_placement(self.deal, cover, '', '', '', PAGES)
        _placed, read = self.run_site()
        read.assert_not_called()
        self.assertIsNone(self.placed()['cover'])
