"""A completed Seller Interview uploaded as a PDF (the workbook saved or printed to PDF), by the seller or the broker."""
import io
import textwrap
from unittest import skipUnless

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, SimpleTestCase

from collateral.render import soffice_path
from interviews.docx_io import SUGGESTED_LABEL
from interviews.models import Question
from interviews.pdf_import import NOT_WORKBOOK, SCAN, import_interview_pdf

from .testing import ApiTestBase

LEFT, COLUMN = 50, 330  # the question column's left edge and the response column's


def workbook_pdf(sections, note=None, block=None):
    """A PDF laid out like the workbook: per section a heading, the table header, then numbered rows with the answer
    lines in the response column. `block` adds a captioned table between the first section's rows and the next."""
    import pymupdf

    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((LEFT, 40), 'Seller Interview Workbook', fontsize=14)
    y = 80
    for number, (section, rows) in enumerate(sections, start=1):
        if y > 640:
            page = document.new_page()
            y = 60
        page.insert_text((LEFT, y), f'{number}. {section}', fontsize=12)
        y += 26
        page.insert_text((LEFT, y), 'Question / Diligence Topic', fontsize=10)
        page.insert_text((COLUMN, y), 'Seller Response', fontsize=10)
        y += 22
        for index, (prompt, answer_lines) in enumerate(rows, start=1):
            if y > 700:  # a new page repeats the header row
                page.insert_text((LEFT, 790), 'Mark | Seller Interview Workbook | Glowworks Candles', fontsize=8)
                page = document.new_page()
                y = 60
                page.insert_text((LEFT, y), 'Question / Diligence Topic', fontsize=10)
                page.insert_text((COLUMN, y), 'Seller Response', fontsize=10)
                y += 22
            page.insert_text((LEFT, y), f'{number}.{index}', fontsize=10)
            prompt_lines = textwrap.wrap(prompt, 38)  # the question cell wraps, as in the workbook
            for offset, line in enumerate(prompt_lines):
                page.insert_text((LEFT + 28, y + 12 * offset), line, fontsize=10)
            for offset, line in enumerate(answer_lines):
                page.insert_text((COLUMN, y + 12 * offset), line, fontsize=10)
            y += 12 * max(1, len(answer_lines), len(prompt_lines)) + 14
        if number == 1 and block:
            page.insert_text((LEFT, y), block, fontsize=10)
            page.insert_text((LEFT, y + 14), 'Supplier', fontsize=10)
            page.insert_text((COLUMN, y + 14), 'Share of spend', fontsize=10)
            y += 44
        if number == 1 and note:
            page.insert_text((LEFT, y), note, fontsize=10)
            y += 24
    page.insert_text((LEFT, 790), 'Mark | Seller Interview Workbook | Glowworks Candles', fontsize=8)
    data = document.tobytes()
    document.close()
    return data


class PdfReaderTest(SimpleTestCase):
    def test_rows_answers_sections_and_labels_are_read(self):
        data = workbook_pdf([
            ('General Information', [('What does the business sell?', ['Hand-poured candles', 'and diffusers.']),
                                     ('How many staff work there? (optional)', ['N/A - owner only']),
                                     ('Who are the main suppliers?', [SUGGESTED_LABEL, 'Two wax suppliers'])]),
            ('Operations', [('Who runs operations day to day?', ['The owner']), ('What are the lease terms?', [])]),
        ], block='Table 1.4 · Top suppliers',
            note='Please add anything else a buyer should know about the business, its staff and its premises here.')
        rows = import_interview_pdf(data)
        self.assertEqual([(r['section'], r['text']) for r in rows], [
            ('General Information', 'What does the business sell?'),
            ('General Information', 'How many staff work there?'),
            ('General Information', 'Who are the main suppliers?'),
            ('Operations', 'Who runs operations day to day?'),
            ('Operations', 'What are the lease terms?')])
        self.assertEqual(rows[0]['answer'], 'Hand-poured candles and diffusers.')
        self.assertFalse(rows[1]['required'])
        self.assertTrue(rows[1]['notApplicable'])
        self.assertEqual(rows[1]['naReason'], 'owner only')
        self.assertTrue(rows[2]['suggested'])
        self.assertEqual(rows[2]['answer'], 'Two wax suppliers')
        self.assertEqual(rows[3]['answer'], 'The owner')
        self.assertEqual(rows[4]['answer'], '')
        self.assertTrue(all(r['kind'] == 'question' for r in rows))

    def test_rows_continue_on_a_new_page_under_the_repeated_header(self):
        many = [(f'Question number {i} about the business?', [f'Answer {i}']) for i in range(1, 41)]
        rows = import_interview_pdf(workbook_pdf([('General Information', many)]))
        self.assertEqual(len(rows), 40)
        self.assertEqual(rows[-1]['answer'], 'Answer 40')

    def test_a_scan_or_a_pdf_that_is_not_the_workbook_says_what_to_do(self):
        import pymupdf
        from PIL import Image

        picture = io.BytesIO()
        Image.new('RGB', (200, 100), (200, 200, 200)).save(picture, 'PNG')
        scan = pymupdf.open()
        scan.new_page().insert_image(pymupdf.Rect(50, 50, 450, 250), stream=picture.getvalue())
        with self.assertRaisesMessage(ValueError, SCAN):
            import_interview_pdf(scan.tobytes())
        letter = pymupdf.open()
        letter.new_page().insert_text((50, 60), 'Dear broker, here are my thoughts about the sale.', fontsize=11)
        with self.assertRaisesMessage(ValueError, NOT_WORKBOOK):
            import_interview_pdf(letter.tobytes())
        with self.assertRaises(ValueError):
            import_interview_pdf(b'not a pdf at all')


class PdfUploadTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"
        self.seller = Client(enforce_csrf_checks=True)

    def questions(self):
        return list(Question.objects.filter(interview__deal_id=self.deal['_id'], kind='question')
                    .order_by('section_position', 'position'))

    def pdf_for(self, chosen, answer):
        """The whole workbook as a PDF (every question row), with answers in the `chosen` questions' rows."""
        picked, sections = {q.id for q in chosen}, {}
        for question in self.questions():
            lines = [answer(question)] if question.id in picked else []
            sections.setdefault(question.section_title, []).append((question.prompt, lines))
        return workbook_pdf(list(sections.items()))

    def seller_workbook(self, token):
        from docx import Document

        return Document(io.BytesIO(self.seller.get(f'/api/seller/{token}/interview.docx').content))

    def test_a_document_missing_a_section_is_refused_and_changes_nothing(self):
        token = self.invite()
        document = self.seller_workbook(token)
        tables = [t for t in document.tables if t.rows[0].cells[0].text == 'Question / Diligence Topic']
        first = tables[0]
        first.rows[1].cells[1].text = 'Answer in a table that stays'
        tables[1].rows[1].cells[1].text = 'Answer that must not be saved'
        first._element.getparent().remove(first._element)  # the first section's question table is deleted in Word
        document.save(buffer := io.BytesIO())
        response = self.seller_upload(token, buffer.getvalue(), name='edited.docx')
        self.assertEqual(response.status_code, 400, response.content)
        message = response.json()['error']
        self.assertIn("doesn't match your interview", message)
        self.assertIn(self.questions()[0].section_title, message)
        self.assertFalse(Question.objects.filter(interview__deal_id=self.deal['_id'], answer='Answer that must not be saved').exists())

    def test_an_older_copy_missing_a_question_is_filled_in_and_says_so(self):
        token = self.invite()
        document = self.seller_workbook(token)
        table = next(t for t in document.tables if t.rows[0].cells[0].text == 'Question / Diligence Topic')
        table.rows[1].cells[1].text = 'Answered in Word'
        last = table.rows[-1]._tr
        last.getparent().remove(last)  # one question is not in this copy
        document.save(buffer := io.BytesIO())
        response = self.seller_upload(token, buffer.getvalue(), name='older.docx')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.json()['imported'], response.json()['missing']), (1, 1))

    def invite(self):
        self.assertEqual(self.send('post', f'{self.url}/interview/approve').status_code, 200)
        response = self.send('post', f'{self.url}/interview/invite')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['sellerUrl'].rsplit('/', 1)[-1]

    def seller_upload(self, token, content, name='filled.pdf', confirm='1'):
        self.seller.get(f'/api/seller/{token}')
        return self.seller.post(f'/api/seller/{token}/import', {'file': SimpleUploadedFile(name, content), 'confirm': confirm},
                                HTTP_X_CSRFTOKEN=self.seller.cookies['csrftoken'].value)

    def short_questions(self, count=3):
        return self.questions()[:count]

    def test_the_seller_uploads_a_pdf_and_its_answers_are_filled_in(self):
        token = self.invite()
        chosen = self.short_questions()
        data = self.pdf_for(chosen, lambda q: f'Seller answer for {q.prompt[:20]}')
        response = self.seller_upload(token, data)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['imported'], len(chosen))
        for question in chosen:
            question.refresh_from_db()
            self.assertTrue(question.answer.startswith('Seller answer for'))
            self.assertEqual(question.answer_state, Question.AnswerState.CONFIRMED)
            self.assertEqual(question.prefill_source, 'Seller PDF upload')

    def test_a_scan_uploaded_by_the_seller_is_a_plain_400(self):
        import pymupdf

        token = self.invite()
        scan = pymupdf.open()
        scan.new_page()
        response = self.seller_upload(token, scan.tobytes())
        self.assertEqual(response.status_code, 400)
        self.assertIn('no readable text', response.json()['error'])

    def test_the_broker_uploads_the_sellers_pdf_and_only_answers_change(self):
        from collateral.composition import buyer_ready

        before = Question.objects.filter(interview__deal_id=self.deal['_id']).count()
        chosen = self.short_questions(2)
        upload = SimpleUploadedFile('returned.pdf', self.pdf_for(chosen, lambda q: 'From the seller document'))
        response = self.client.post(f'{self.url}/interview/import', {'file': upload}, **self.csrf())
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn('2 answers', response.json()['notice'])
        self.assertEqual(Question.objects.filter(interview__deal_id=self.deal['_id']).count(), before)
        for question in chosen:
            question.refresh_from_db()
            self.assertEqual(question.answer, 'From the seller document')
            self.assertTrue(question.prefill_source.startswith('Seller'))
            self.assertTrue(buyer_ready(question))

    def test_the_broker_uploads_the_sellers_word_file_as_answers_only(self):
        from docx import Document

        token = self.invite()  # the seller still has the link: answers may come back by email meanwhile
        workbook = self.client.get(f'{self.url}/interview.docx').content
        document = Document(io.BytesIO(workbook))
        table = next(t for t in document.tables if t.rows[0].cells[0].text == 'Question / Diligence Topic')
        table.rows[1].cells[1].text = 'Emailed answer from the seller'
        document.save(buffer := io.BytesIO())
        before = Question.objects.filter(interview__deal_id=self.deal['_id']).count()
        upload = SimpleUploadedFile('returned.docx', buffer.getvalue())
        response = self.client.post(f'{self.url}/interview/import', {'file': upload}, **self.csrf())  # one Upload button
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn('1 answer', response.json()['notice'])
        self.assertEqual(Question.objects.filter(interview__deal_id=self.deal['_id']).count(), before)
        answered = Question.objects.get(interview__deal_id=self.deal['_id'], answer='Emailed answer from the seller')
        self.assertEqual(answered.prefill_source, 'Seller Word (uploaded by the broker)')
        self.assertTrue(token)

    def test_an_unchanged_confirmed_answer_stays_confirmed_when_uploaded_again(self):
        from collateral.composition import buyer_ready

        chosen = self.short_questions(1)[0]
        Question.objects.filter(id=chosen.id).update(answer='Confirmed by the seller', answer_state='confirmed',
                                                     prefill_source='AI draft from: notes')
        upload = SimpleUploadedFile('returned.pdf', self.pdf_for([chosen], lambda q: 'Confirmed by the seller'))
        self.assertEqual(self.client.post(f'{self.url}/interview/import', {'file': upload}, **self.csrf()).status_code, 200)
        chosen.refresh_from_db()
        self.assertEqual(chosen.answer_state, 'confirmed')
        self.assertTrue(buyer_ready(chosen))

    @skipUnless(soffice_path(), 'LibreOffice not installed')
    def test_the_real_workbook_saved_as_pdf_round_trips(self):
        from docx import Document

        from collateral.render import to_pdf

        token = self.invite()
        workbook = self.seller.get(f'/api/seller/{token}/interview.docx').content
        document = Document(io.BytesIO(workbook))
        filled = 0
        for table in document.tables:
            if table.rows[0].cells[0].text != 'Question / Diligence Topic':
                continue
            for row in table.rows[1:]:
                row.cells[1].text = f'Answer number {filled}'
                filled += 1
        buffer = io.BytesIO()
        document.save(buffer)
        response = self.seller_upload(token, to_pdf(buffer.getvalue(), '.docx'))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.json()['imported'], response.json()['unmatched']), (filled, 0))
        answered = [q for q in response.json()['interview']['questions'] if q['answer'].startswith('Answer number')]
        self.assertEqual(len(answered), filled)


class PdfReviewFixesTest(SimpleTestCase):
    def test_a_numbered_list_in_an_answer_is_not_a_section_heading(self):
        data = workbook_pdf([('Customers', [('Who are the main customers?', ['1. Restaurants', '2. Hotels', '3. Cafes']),
                                            ('How do they order?', ['Online'])])])
        rows = import_interview_pdf(data)
        self.assertEqual([r['text'] for r in rows], ['Who are the main customers?', 'How do they order?'])
        self.assertEqual(rows[0]['answer'], '1. Restaurants 2. Hotels 3. Cafes')
        self.assertEqual(rows[1]['section'], 'Customers')

