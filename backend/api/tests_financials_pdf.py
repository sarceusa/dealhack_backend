"""FIN-01: figures read from a financial statement PDF that has a text layer, the same way as from a spreadsheet. Rows
stay unverified with a note naming the file and page; a PDF without text (a scan) asks for the figures by hand. When
no table is recognised, an AI reading of the page text is accepted only if every amount appears on the cited page."""
import pymupdf
from django.core.files.uploadedfile import SimpleUploadedFile

from operations.models import AiCall

from .testing import ApiTestBase
from .tests_financials import GOOD, TTM_ROW
from .tests_listing_writer import replying

TABLE = [('Metric', 50), ('2023', 260), ('2024', 360), ('2025', 460)]


def pdf(*pages):
    """A PDF whose pages are lists of (y, [(text, x), ...]) lines."""
    document = pymupdf.open()
    for lines in pages:
        page = document.new_page()
        for y, words in lines:
            for text, x in words:
                page.insert_text((x, y), text, fontsize=10)
    return document.tobytes()


STATEMENT = pdf(
    [(80, [('Profit and Loss Statement', 50)]), (100, [('Prepared for the broker', 50)])],
    [(100, TABLE),
     (130, [('Revenue', 50), ('900,000', 260), ('1,000,000', 360), ('1,200,000', 460)]),
     (160, [('Gross Profit', 50), ('500,000', 260), ('560,000', 360), ('700,000', 460)]),
     (190, [('SDE', 50), ('250,000', 260), ('300,000', 360), ('350,000', 460)]),
     (220, [('EBITDA', 50), ('200,000', 260), ('(5,000)', 360), ('290,000', 460)])])
# Unruled tables, read line by line: a dash for an empty cell, and a Note column before the years.
GAP = pdf([(100, TABLE),
           (130, [('Revenue', 50), ('900,000', 260), ('-', 360), ('1,200,000', 460)]),
           (160, [('SDE', 50), ('250,000', 260), ('300,000', 360), ('350,000', 460)])])
NOTED = pdf([(100, [('Metric', 50), ('Note', 200), ('2024', 300), ('2025', 420)]),
             (130, [('Revenue', 50), ('3', 200), ('1,000,000', 300), ('1,200,000', 420)]),
             (160, [('SDE', 50), ('4', 200), ('300,000', 300), ('350,000', 420)])])
PROSE = pdf([(100, [('In 2024 the business had revenue of 1,000,000 and owner earnings of 300,000.', 50)])])


class PdfStatementTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"

    def upload(self, content, name='statement.pdf'):
        response = self.client.post(f'{self.url}/files', {'file': SimpleUploadedFile(name, content, content_type='application/pdf'),
                                                          'category': 'financial'}, **self.csrf())
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()

    def test_a_table_with_years_as_columns_on_page_two(self):
        body = self.upload(STATEMENT)
        self.assertIn('Extracted 3 year', body['notice'])
        self.assertIn('page 2', body['notice'])
        rows = {r['year']: r for r in body['deal']['financials']}
        self.assertEqual(sorted(rows), [2023, 2024, 2025])
        self.assertEqual((rows[2025]['revenue'], rows[2025]['sde']), (1200000.0, 350000.0))
        self.assertEqual(rows[2024]['ebitda'], -5000.0)
        self.assertTrue(all(not r['brokerVerified'] for r in rows.values()))
        self.assertEqual(rows[2023]['sourceNote'], 'Extracted from statement.pdf, page 2')
        self.assertFalse(AiCall.objects.filter(task_type='financial_extract').exists())

    def test_a_pdf_without_text_asks_for_the_figures(self):
        body = self.upload(pdf([]))
        self.assertIn('no readable text', body['notice'])
        self.assertEqual(body['deal']['financials'], [])

    def test_a_damaged_pdf_is_kept_and_the_figures_asked_for(self):
        body = self.upload(b'%PDF-1.4 not really a pdf')
        self.assertIn('could not be read', body['notice'])
        self.assertEqual(body['deal']['financials'], [])

    def test_the_ai_reading_is_used_when_every_amount_is_on_the_page(self):
        reply = {'rows': [{'year': 2024, 'page': 1, 'revenue': '1,000,000', 'sde': '300,000'}]}
        with replying(reply, task='financial_extract'):
            body = self.upload(PROSE, name='letter.pdf')
        self.assertIn('Extracted 1 year', body['notice'])
        row = body['deal']['financials'][0]
        self.assertEqual((row['year'], row['revenue'], row['sde']), (2024, 1000000.0, 300000.0))
        self.assertFalse(row['brokerVerified'])
        self.assertEqual(row['sourceNote'], 'Read by AI from letter.pdf, page 1')

    def test_the_ai_reading_is_refused_when_an_amount_is_not_on_the_page(self):
        reply = {'rows': [{'year': 2024, 'page': 1, 'revenue': '2,000,000'}]}
        with replying(reply, task='financial_extract'):
            body = self.upload(PROSE, name='letter.pdf')
        self.assertIn('please enter the figures', body['notice'].lower())
        self.assertEqual(body['deal']['financials'], [])

    def test_the_development_stand_in_never_invents_figures(self):
        body = self.upload(PROSE, name='letter.pdf')
        self.assertEqual(body['deal']['financials'], [])
        self.assertTrue(AiCall.objects.filter(task_type='financial_extract').exists())

    def test_a_figure_goes_to_the_year_it_sits_under(self):
        rows = {r['year']: r for r in self.upload(GAP)['deal']['financials']}
        self.assertEqual((rows[2023]['revenue'], rows[2024]['revenue'], rows[2025]['revenue']), (900000.0, None, 1200000.0))
        self.assertEqual(rows[2024]['sde'], 300000.0)

    def test_a_note_column_is_not_read_as_a_year(self):
        rows = {r['year']: r for r in self.upload(NOTED)['deal']['financials']}
        self.assertEqual(sorted(rows), [2024, 2025])
        self.assertEqual((rows[2024]['revenue'], rows[2025]['revenue']), (1000000.0, 1200000.0))
        self.assertEqual((rows[2024]['sde'], rows[2025]['sde']), (300000.0, 350000.0))

    def test_a_password_protected_pdf_asks_for_the_figures(self):
        document = pymupdf.open()
        document.new_page().insert_text((50, 100), 'Revenue 2024 1,000,000', fontsize=10)
        locked = document.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw='secret', owner_pw='owner')
        body = self.upload(locked)
        self.assertIn('password', body['notice'])
        self.assertEqual(body['deal']['financials'], [])

    def test_figures_already_entered_are_never_replaced(self):
        # The broker typed (and verified) the figures; the statement uploaded afterwards is evidence, not a reset.
        self.send('patch', f'{self.url}/financials', {'financials': [TTM_ROW, *GOOD]})
        body = self.upload(STATEMENT)
        self.assertIn('not filled in', body['notice'])
        self.assertIn('page 2', body['notice'])
        rows = body['deal']['financials']
        self.assertEqual([r['year'] for r in rows], [2024, 2025, 'TTM'])
        self.assertTrue(all(r['brokerVerified'] for r in rows))
        self.assertFalse(AiCall.objects.filter(task_type='financial_extract').exists())

    def test_an_upload_never_reopens_approved_figures(self):
        self.upload_statement()
        self.send('patch', f'{self.url}/financials', {'financials': [TTM_ROW, *GOOD]})
        approved = self.send('post', f'{self.url}/financials/approve')
        self.assertEqual(approved.status_code, 200, approved.content)
        version = approved.json()['deal']['financialReview']['version']
        for content, name in ((STATEMENT, 'statement.pdf'), (PROSE, 'letter.pdf')):
            body = self.upload(content, name=name)
            review = body['deal']['financialReview']
            self.assertEqual((review['version'], review['approvedVersion']), (version, version), name)
        self.assertFalse(AiCall.objects.filter(task_type='financial_extract').exists())
