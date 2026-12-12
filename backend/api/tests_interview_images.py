"""Pictures in the Seller Interview (Track A2).

An uploaded picture is checked and cleaned (rotation applied, location and camera data removed) and becomes a picture
block: shown on the broker's page and the seller's page, printed in the Word file, kept by version restore,
Regenerate and a Word round trip. A picture in use cannot be removed from the deal's files."""
import io
import json

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from PIL import Image

from deals.models import StoredFile
from interviews.models import Interview, Question

from .testing import ApiTestBase


def jpeg_bytes(size=(400, 300), colour=(40, 120, 90), exif=None):
    buffer = io.BytesIO()
    image = Image.new('RGB', size, colour)
    image.save(buffer, 'JPEG', **({'exif': exif} if exif is not None else {}))
    return buffer.getvalue()


def rotated_with_gps():
    """A 400x300 photo whose EXIF says 'rotate 90°' (orientation 6) and carries a GPS position."""
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation
    exif[0x8825] = {1: 'N', 2: (51.0, 30.0, 0.0), 3: 'W', 4: (0.0, 7.0, 0.0)}  # GPSInfo
    return jpeg_bytes(exif=exif.tobytes())


class ImageTestBase(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"

    def upload(self, content, name='photo.jpg', category='image'):
        upload = SimpleUploadedFile(name, content, content_type='image/jpeg')
        return self.client.post(f'{self.url}/files', {'file': upload, 'category': category}, **self.csrf())

    def picture(self, content=None, name='photo.jpg'):
        response = self.upload(content or jpeg_bytes(), name)
        self.assertIn(response.status_code, (200, 201), response.content)
        return response.json()['file']

    def rows(self):
        return self.client.get(self.url).json()['deal']['interview']['questions']

    def save(self, questions, status=200, **extra):
        response = self.send('patch', f'{self.url}/interview', {'questions': questions, **extra})
        self.assertEqual(response.status_code, status, response.content)
        return response.json()

    def add_picture_block(self, file_id, caption='Warehouse, front view', after=1):
        rows = self.rows()
        block = {'tmpId': 'pic', 'kind': 'image', 'text': caption, 'answer': '', 'section': rows[after]['section'],
                 'attachmentId': file_id}
        body = self.save(rows[:after + 1] + [block] + rows[after + 1:], removed=[])
        return next(q for q in body['deal']['interview']['questions'] if q['_id'] == body['createdIds']['pic'])


class ImageUploadTest(ImageTestBase):
    def test_a_picture_is_turned_upright_and_its_location_data_removed(self):
        stored = StoredFile.objects.get(id=self.picture(rotated_with_gps())['_id'])
        from deals.storage import file_path

        with Image.open(file_path(stored)) as image:
            self.assertEqual(image.size, (300, 400))  # the rotation is applied to the pixels
            exif = image.getexif()
            self.assertNotIn(0x8825, exif)  # no GPS
            self.assertNotIn(0x0112, exif)  # no orientation left to apply twice
        self.assertEqual(stored.mime_type, 'image/jpeg')

    def test_only_readable_pictures_are_accepted_as_images(self):
        broken = self.upload(b'not really a picture', 'fake.png')
        self.assertEqual(broken.status_code, 400)
        self.assertIn('not a readable picture', broken.json()['error'])
        self.assertEqual(self.upload(b'%PDF-1.4 x', 'doc.pdf').status_code, 400)

    def test_the_same_picture_again_reuses_the_file(self):
        first = self.picture(jpeg_bytes(), 'a.jpg')
        again = self.upload(jpeg_bytes(), 'copy.jpg')
        self.assertEqual(again.status_code, 200, again.content)
        self.assertEqual(again.json()['file']['_id'], first['_id'])
        self.assertIn('already', again.json()['notice'])

    def test_an_uploaded_picture_comes_back_with_its_upright_size(self):
        """The editor lays out the picture block from this size before the block is saved."""
        body = self.upload(rotated_with_gps()).json()
        self.assertEqual(body['picture'], {'_id': body['file']['_id'], 'width': 300, 'height': 400})
        self.assertNotIn('picture', self.client.post(f'{self.url}/files', {
            'file': SimpleUploadedFile('notes.txt', b'plain notes', content_type='text/plain'),
            'category': 'supporting'}, **self.csrf()).json())


class InterviewPictureTest(ImageTestBase):
    def test_a_picture_block_shows_its_picture_and_size(self):
        file = self.picture(jpeg_bytes((800, 600)))
        block = self.add_picture_block(file['_id'])
        self.assertEqual(block['kind'], 'image')
        self.assertEqual(block['image'], {'_id': file['_id'], 'width': 800, 'height': 600})
        self.assertFalse(block['required'])

    def test_only_this_deals_pictures_can_be_attached(self):
        other = self.create_deal(companyName='Other Co')
        self.url = f"/api/deals/{other['_id']}"
        foreign = self.picture(jpeg_bytes(colour=(1, 2, 3)))
        self.url = f"/api/deals/{self.deal['_id']}"
        rows = self.rows()
        block = {'kind': 'image', 'text': '', 'answer': '', 'section': rows[0]['section'], 'attachmentId': foreign['_id']}
        self.save(rows + [block], status=400, removed=[])
        pdf =self.client.post(f'{self.url}/files', {'file': SimpleUploadedFile('s.pdf', b'%PDF-1.4 s'), 'category': 'financial'},
                               **self.csrf()).json()['file']
        block['attachmentId'] = pdf['_id']
        self.save(rows + [block], status=400, removed=[])

    def test_saving_without_the_attachment_field_keeps_the_picture_and_null_removes_it(self):
        file = self.picture()
        block = self.add_picture_block(file['_id'])
        rows = self.rows()
        unchanged = [{k: v for k, v in q.items() if k != 'attachmentId'} for q in rows]
        self.save(unchanged, removed=[])
        self.assertEqual(str(Question.objects.get(id=block['_id']).attachment_id), file['_id'])
        cleared = [dict(q, attachmentId=None) if q['_id'] == block['_id'] else q for q in self.rows()]
        self.save(cleared, removed=[])
        self.assertIsNone(Question.objects.get(id=block['_id']).attachment_id)

    def test_a_picture_in_the_interview_cannot_be_removed_from_the_files(self):
        file = self.picture()
        self.add_picture_block(file['_id'])
        refused = self.send('delete', f"{self.url}/files/{file['_id']}")
        self.assertEqual(refused.status_code, 409)
        self.assertIn('Seller Interview', refused.json()['error'])

    def test_the_broker_sees_the_picture_inline_with_safe_headers(self):
        file = self.picture()
        response = self.client.get(f"{self.url}/files/{file['_id']}/view")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/jpeg')
        self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
        self.assertIn('private', response['Cache-Control'])
        self.assertTrue(response['Content-Disposition'].startswith('inline'))
        pdf = self.client.post(f'{self.url}/files', {'file': SimpleUploadedFile('s.pdf', b'%PDF-1.4 s'), 'category': 'financial'},
                               **self.csrf()).json()['file']
        self.assertEqual(self.client.get(f"{self.url}/files/{pdf['_id']}/view").status_code, 404)

    def test_the_seller_sees_only_pictures_placed_in_the_interview(self):
        file = self.picture()
        loose = self.picture(jpeg_bytes(colour=(200, 10, 10)), 'loose.jpg')
        block = self.add_picture_block(file['_id'])
        self.assertEqual(self.send('post', f'{self.url}/interview/approve').status_code, 200)
        token = self.send('post', f'{self.url}/interview/invite').json()['sellerUrl'].rsplit('/', 1)[-1]
        seller = Client(enforce_csrf_checks=True)
        page = seller.get(f'/api/seller/{token}').json()['interview']
        shown = next(q for q in page['questions'] if q['id'] == block['_id'])
        self.assertEqual(shown['image'], {'_id': file['_id'], 'width': 400, 'height': 300})
        picture = seller.get(f"/api/seller/{token}/images/{file['_id']}")
        self.assertEqual(picture.status_code, 200)
        self.assertEqual(picture['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(seller.get(f"/api/seller/{token}/images/{loose['_id']}").status_code, 404)

    def test_restore_and_snapshots_keep_the_picture(self):
        file = self.picture()
        block = self.add_picture_block(file['_id'])
        interview = Interview.objects.get(deal_id=self.deal['_id'])
        version_with_picture = interview.version
        snapshot = interview.versions.get(number=version_with_picture).snapshot['questions']
        rows = {r['id']: r for r in snapshot}
        self.assertEqual(rows[block['_id']]['attachmentId'], file['_id'])
        self.assertTrue(all('attachmentId' not in r for r in snapshot if r['id'] != block['_id']))  # others unchanged
        self.save([q for q in self.rows() if q['_id'] != block['_id']], removed=[{'_id': block['_id']}])
        restored = self.send('post', f'{self.url}/interview/versions/{version_with_picture}/restore')
        self.assertEqual(restored.status_code, 200, restored.content)
        pictures = [q for q in restored.json()['deal']['interview']['questions'] if q['kind'] == 'image']
        self.assertEqual([p['image']['_id'] for p in pictures], [file['_id']])

    def test_regenerate_keeps_pictures_and_notes_after_their_question(self):
        file = self.picture()
        rows = self.rows()
        anchor = rows[2]
        note = {'tmpId': 'n', 'kind': 'note', 'text': 'Please attach the lease', 'answer': '', 'section': anchor['section']}
        picture = {'tmpId': 'p', 'kind': 'image', 'text': 'Shop floor', 'answer': '', 'section': anchor['section'],
                   'attachmentId': file['_id']}
        self.save(rows[:3] + [note, picture] + rows[3:], removed=[])
        response = self.send('post', f'{self.url}/interview/regenerate')
        self.assertEqual(response.status_code, 200, response.content)
        after = response.json()['deal']['interview']['questions']
        texts = [q['text'] for q in after]
        at = texts.index(anchor['text'])
        self.assertEqual(texts[at + 1:at + 3], ['Please attach the lease', 'Shop floor'])
        self.assertEqual(after[at + 2]['image']['_id'], file['_id'])


class WordPictureTest(ImageTestBase):
    def docx(self):
        response = self.client.get(f'{self.url}/interview.docx')
        self.assertEqual(response.status_code, 200)
        return response.content

    def import_docx(self, data):
        upload = SimpleUploadedFile('back.docx', data)
        return self.client.post(f'{self.url}/interview/import', {'file': upload}, **self.csrf())

    def test_the_word_file_shows_the_picture_and_a_round_trip_keeps_it(self):
        from docx import Document

        file = self.picture()
        block = self.add_picture_block(file['_id'], caption='')
        data = self.docx()
        document = Document(io.BytesIO(data))
        self.assertEqual(len(document.inline_shapes), 1)
        self.assertIn(('Workbook Caption', 'Picture'), [(p.style.name, p.text) for p in document.paragraphs])  # no caption
        response = self.import_docx(data)
        self.assertEqual(response.status_code, 200, response.content)
        pictures = [q for q in response.json()['deal']['interview']['questions'] if q['kind'] == 'image']
        self.assertEqual([(p['_id'], p['image']['_id']) for p in pictures], [(block['_id'], file['_id'])])

    def test_the_picture_is_a_standalone_block_at_most_6_5_by_4_5_inches(self):
        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.oxml.ns import qn
        from docx.text.paragraph import Paragraph

        tall = self.add_picture_block(self.picture(jpeg_bytes((300, 600)), 'tall.jpg')['_id'])
        document = Document(io.BytesIO(self.docx()))
        tag = f"q_{tall['_id'].replace('-', '')}"
        content = list(document.iter_inner_content())
        at = next(i for i, item in enumerate(content) if isinstance(item, Paragraph)
                  and tag in [b.get(qn('w:name')) for b in item._p.iter(qn('w:bookmarkStart'))])
        caption, figure = content[at], content[at + 1]
        self.assertEqual((caption.style.name, caption.text), ('Workbook Caption', 'Picture · Warehouse, front view'))
        self.assertEqual(figure.style.paragraph_format.alignment, WD_ALIGN_PARAGRAPH.CENTER)
        self.assertIsNotNone(figure._p.find(f".//{qn('w:drawing')}"))
        shape = document.inline_shapes[0]
        self.assertEqual((round(shape.width.inches, 2), round(shape.height.inches, 2)), (2.25, 4.5))  # tall: 4.5" high
        self.assertFalse(any(tag in [b.get(qn('w:name')) for b in t._tbl.iter(qn('w:bookmarkStart'))]
                             for t in document.tables))  # not a row of a question table

    def test_two_pictures_without_captions_keep_their_own_files(self):
        first, second = self.picture(jpeg_bytes(colour=(10, 10, 10)), 'a.jpg'), self.picture(jpeg_bytes(colour=(250, 250, 0)), 'b.jpg')
        rows = self.rows()
        section = rows[0]['section']
        blocks = [{'tmpId': 'a', 'kind': 'image', 'text': '', 'answer': '', 'section': section, 'attachmentId': first['_id']},
                  {'tmpId': 'b', 'kind': 'image', 'text': '', 'answer': '', 'section': section, 'attachmentId': second['_id']}]
        self.save(rows[:1] + blocks + rows[1:], removed=[])
        response = self.import_docx(self.docx())
        pictures = [q['image']['_id'] for q in response.json()['deal']['interview']['questions'] if q['kind'] == 'image']
        self.assertEqual(pictures, [first['_id'], second['_id']])

    def test_pictures_added_inside_word_are_not_imported_and_the_broker_is_told(self):
        from docx import Document
        from docx.shared import Inches

        document = Document(io.BytesIO(self.docx()))
        table = next(t for t in document.tables if t.rows[0].cells[0].text.strip() == 'Question / Diligence Topic')
        table.rows[1].cells[1].paragraphs[0].add_run().add_picture(io.BytesIO(jpeg_bytes()), width=Inches(1))
        buffer = io.BytesIO()
        document.save(buffer)
        response = self.import_docx(buffer.getvalue())
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn('picture', response.json()['notice'].lower())
        self.assertFalse(any(q['kind'] == 'image' for q in response.json()['deal']['interview']['questions']))


class BackupKeepsBlockSettingsTest(ImageTestBase):
    def test_the_export_carries_block_settings(self):
        from deals.models import Deal
        from operations.backup import export_deal

        question = Question.objects.filter(interview__deal_id=self.deal['_id']).first()
        question.settings = {'anchorId': 'x'}
        question.save()
        exported = export_deal(Deal.objects.get(id=self.deal['_id']))
        self.assertIn({'anchorId': 'x'}, [q.get('settings') for q in exported['interview']['questions']])
        json.dumps(exported)
