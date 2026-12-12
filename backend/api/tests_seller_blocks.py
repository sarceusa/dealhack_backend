"""The seller adds a table, chart or picture after a question (Track A4).

The block goes right after the question (after any block the seller already added there), remembers that question
(settings.anchorId) and who added it (settings.addedBy = 'seller'), is never required, and can be changed or removed
by the seller until the interview is submitted. The broker sees it marked as added by the seller; the broker's editor
keeps it even when it loaded before the seller added it."""
import json

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from collateral.composition import buyer_ready
from deals.models import StoredFile
from interviews.models import Question

from .testing import ApiTestBase
from .tests_interview_images import jpeg_bytes


class SellerBlocksTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"
        self.assertEqual(self.send('post', f'{self.url}/interview/approve').status_code, 200)
        invite = self.send('post', f'{self.url}/interview/invite')
        self.assertEqual(invite.status_code, 200, invite.content)
        self.token = invite.json()['sellerUrl'].rsplit('/', 1)[-1]
        self.seller = Client(enforce_csrf_checks=True)
        self.page = self.seller.get(f'/api/seller/{self.token}').json()['interview']
        self.question = next(q for q in self.page['questions'] if q['kind'] == 'question')

    def seller_csrf(self):
        return {'HTTP_X_CSRFTOKEN': self.seller.cookies['csrftoken'].value}

    def seller_json(self, method, path, data=None):
        return getattr(self.seller, method)(f'/api/seller/{self.token}{path}', json.dumps(data or {}),
                                            content_type='application/json', **self.seller_csrf())

    def add(self, **data):
        return self.seller_json('post', '/blocks', {'after': self.question['id'], **data})

    def add_picture(self, caption='Our warehouse', name='warehouse.jpg', **extra):
        upload = SimpleUploadedFile(name, jpeg_bytes((800, 600)), content_type='image/jpeg')
        return self.seller.post(f'/api/seller/{self.token}/blocks', {'after': self.question['id'], 'kind': 'image',
                                                                     'text': caption, 'file': upload, **extra}, **self.seller_csrf())

    def ids(self, interview):
        return [q['id'] for q in interview['questions']]

    # ---- adding ------------------------------------------------------------------------------------------

    def test_the_seller_adds_a_table_right_after_a_question(self):
        response = self.add(kind='table', text='Our three largest suppliers', columns=['Supplier', 'Since'])
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        rows = body['interview']['questions']
        ids = self.ids(body['interview'])
        added = rows[ids.index(self.question['id']) + 1]
        self.assertEqual(added['id'], body['block'])
        self.assertEqual((added['kind'], added['text'], added['columns']), ('table', 'Our three largest suppliers', ['Supplier', 'Since']))
        self.assertEqual(added['section'], self.question['section'])
        self.assertFalse(added['required'])  # never required: it does not hold up FINISH
        self.assertEqual(added['addedBy'], 'seller')
        stored = Question.objects.get(id=added['id'])
        self.assertEqual(stored.settings['anchorId'], self.question['id'])
        self.assertEqual(stored.settings['addedBy'], 'seller')
        # the seller fills it like any table; the rows are buyer-ready as the seller's own words
        saved = self.seller_json('patch', '/answers', {'answers': [{'id': added['id'], 'answer': json.dumps([['Acme Parts', '2019']])}]})
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertTrue(buyer_ready(Question.objects.get(id=added['id'])))

    def test_a_chart_gets_headings_and_a_chart_type(self):
        chart = self.add(kind='chart', text='Orders per year').json()['interview']['questions']
        added = next(q for q in chart if q['kind'] == 'chart' and q['addedBy'] == 'seller')
        self.assertEqual(added['columns'], ['Label', 'Value'])
        self.assertEqual(added['chartType'], 'bar')
        line = self.add(kind='chart', chartType='line', columns=['Year', 'Orders']).json()
        added = next(q for q in line['interview']['questions'] if q['id'] == line['block'])
        self.assertEqual((added['chartType'], added['columns']), ('line', ['Year', 'Orders']))

    def test_the_seller_adds_a_picture_with_a_caption(self):
        response = self.add_picture()
        self.assertEqual(response.status_code, 201, response.content)
        body = response.json()
        added = next(q for q in body['interview']['questions'] if q['id'] == body['block'])
        self.assertEqual((added['kind'], added['text'], added['addedBy']), ('image', 'Our warehouse', 'seller'))
        self.assertEqual((added['image']['width'], added['image']['height']), (800, 600))
        picture = self.seller.get(f"/api/seller/{self.token}/images/{added['image']['_id']}")
        self.assertEqual(picture.status_code, 200)
        stored = StoredFile.objects.get(id=added['image']['_id'])
        self.assertEqual(stored.category, 'image')
        self.assertTrue(stored.uploaded_by_seller)

    def test_blocks_added_after_the_same_question_keep_their_order(self):
        first = self.add(kind='table', text='First').json()['block']
        second = self.add(kind='chart', text='Second').json()['block']
        ids = self.ids(self.seller.get(f'/api/seller/{self.token}').json()['interview'])
        at = ids.index(self.question['id'])
        self.assertEqual(ids[at + 1:at + 3], [first, second])
        original = self.ids(self.page)
        following = original[original.index(self.question['id']) + 1]
        self.assertEqual(ids[at + 3], following)  # the next question still follows

    def test_bad_requests_are_refused(self):
        self.assertEqual(self.add(kind='note', text='x').status_code, 400)
        self.assertEqual(self.seller_json('post', '/blocks', {'after': '00000000-0000-0000-0000-000000000000', 'kind': 'table'}).status_code, 404)
        self.assertEqual(self.add_picture(name='notes.txt').status_code, 400)
        missing = self.seller.post(f'/api/seller/{self.token}/blocks', {'after': self.question['id'], 'kind': 'image'}, **self.seller_csrf())
        self.assertEqual(missing.status_code, 400)
        other = self.create_deal(companyName='Other Co')
        foreign = Question.objects.filter(interview__deal_id=other['_id']).first()
        self.assertEqual(self.seller_json('post', '/blocks', {'after': str(foreign.id), 'kind': 'table'}).status_code, 404)

    def test_refused_after_submission(self):
        Question.objects.filter(interview__deal_id=self.deal['_id']).update(is_required=False)
        self.assertEqual(self.seller_json('post', '/submit').status_code, 200)
        self.assertEqual(self.add(kind='table', text='Too late').status_code, 409)

    # ---- changing and removing ---------------------------------------------------------------------------

    def test_the_seller_changes_and_removes_only_blocks_they_added(self):
        block = self.add(kind='chart', text='Orders').json()['block']
        changed = self.seller_json('patch', f'/blocks/{block}', {'text': 'Orders per year', 'columns': ['Year', 'Orders'], 'chartType': 'pie'})
        self.assertEqual(changed.status_code, 200, changed.content)
        row = next(q for q in changed.json()['interview']['questions'] if q['id'] == block)
        self.assertEqual((row['text'], row['columns'], row['chartType']), ('Orders per year', ['Year', 'Orders'], 'pie'))
        self.assertEqual(self.seller_json('patch', f"/blocks/{self.question['id']}", {'text': 'Rewritten'}).status_code, 403)
        self.assertEqual(self.seller_json('delete', f"/blocks/{self.question['id']}").status_code, 403)
        removed = self.seller_json('delete', f'/blocks/{block}')
        self.assertEqual(removed.status_code, 200, removed.content)
        self.assertNotIn(block, self.ids(removed.json()['interview']))

    def test_removing_a_picture_block_removes_the_sellers_picture(self):
        body = self.add_picture().json()
        file_id = next(q for q in body['interview']['questions'] if q['id'] == body['block'])['image']['_id']
        self.assertEqual(self.seller_json('delete', f"/blocks/{body['block']}").status_code, 200)
        self.assertIsNotNone(StoredFile.objects.get(id=file_id).deleted_at)
        self.assertEqual(self.seller.get(f'/api/seller/{self.token}/images/{file_id}').status_code, 404)

    # ---- the broker ----------------------------------------------------------------------------------------

    def test_the_broker_sees_the_block_marked_and_an_older_editor_keeps_it(self):
        loaded = self.client.get(self.url).json()['deal']['interview']['questions']  # the broker's editor is open
        block = self.add(kind='table', text='Suppliers').json()['block']
        saved = self.send('patch', f'{self.url}/interview', {'questions': loaded, 'removed': []})
        self.assertEqual(saved.status_code, 200, saved.content)
        rows = saved.json()['deal']['interview']['questions']
        ids = [q['_id'] for q in rows]
        self.assertEqual(ids[ids.index(self.question['id']) + 1], block)
        row = rows[ids.index(block)]
        self.assertEqual(row['addedBy'], 'seller')
        self.assertIsNone(rows[0]['addedBy'])
