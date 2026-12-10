"""The Seller Interview Word workbook: the client's sample workbooks' layout (cover, contents, numbered sections of
"Question / Diligence Topic | Seller Response" tables), labels, brand mark, file name, and an importer that reads
only workbook tables, drops the suggestion label and question numbers and still reads the older layout."""
import io
import re

from django.core.files.uploadedfile import SimpleUploadedFile
from docx import Document
from docx.oxml.ns import qn
from docx.shared import Emu

from accounts.models import Membership, Organization
from interviews.docx_io import SUGGESTED_LABEL, import_interview
from interviews.models import Interview, Question
from interviews.services import INDUSTRY_SECTION

from .testing import ApiTestBase


def text_of(part):
    return '\n'.join(p.text for p in part.paragraphs)


def fill(cell):
    shading = cell._tc.tcPr.find(qn('w:shd'))
    return shading.get(qn('w:fill')) if shading is not None else None


def table_left_edge(table):
    """Where Word draws a table's left border, in twips from the margin. In the compatibility mode python-docx
    writes (Word 2010), that is the table's indent less its first cell's left padding."""
    indent = table._tbl.tblPr.find(qn('w:tblInd'))
    padding = table.rows[0].cells[0]._tc.tcPr.find(qn('w:tcMar')).find(qn('w:left'))
    return (int(indent.get(qn('w:w'))) if indent is not None else 0) - int(padding.get(qn('w:w')))


def box_edges(paragraph):
    """Where a bordered paragraph's box starts and ends, in points inside the left and right margins: Word draws
    each border its spacing plus its width outside the text, the left one from a hanging line's start."""
    borders = paragraph._p.pPr.find(qn('w:pBdr'))

    def outside(side):
        line = borders.find(qn(f'w:{side}'))
        return int(line.get(qn('w:space'))) + int(line.get(qn('w:sz'))) / 8

    form = paragraph.paragraph_format
    left = min(form.left_indent or 0, (form.left_indent or 0) + (form.first_line_indent or 0))
    return round(Emu(left).pt - outside('left'), 1), round(Emu(form.right_indent or 0).pt - outside('right'), 1)


class WorkbookTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"
        self.interview = Interview.objects.get(id=self.deal['interview']['_id'])

    def download(self):
        response = self.client.get(f'{self.url}/interview.docx')
        self.assertEqual(response.status_code, 200)
        return response

    def workbook(self):
        return Document(io.BytesIO(self.download().content))

    def question(self, keyword):
        return next(q for q in self.interview.questions.all() if keyword in q.prompt.lower())

    def response_cell(self, document, keyword):
        for table in document.tables:
            for row in table.rows:
                if keyword in row.cells[0].text.lower():
                    return row.cells[1]
        raise AssertionError(f'no row for {keyword}')

    def question_tables(self, document):
        return [t for t in document.tables if t.rows[0].cells[0].text == 'Question / Diligence Topic']

    def test_page_and_text_match_the_client_samples(self):
        document = self.workbook()
        section = document.sections[0]
        self.assertEqual((section.page_width.inches, section.page_height.inches), (8.5, 11))
        margins = [round(m.inches, 2) for m in (section.top_margin, section.bottom_margin, section.left_margin,
                                                section.right_margin)]
        self.assertEqual(margins, [0.8, 0.75, 0.75, 0.75])
        normal = document.styles['Normal'].font
        # Calibri: the samples' theme font, installed with every Office version (Aptos is not)
        self.assertEqual((normal.name, normal.size.pt, str(normal.color.rgb)), ('Calibri', 10, '222222'))

    def test_cover_page_names_the_brand_company_and_people(self):
        document = self.workbook()
        section = document.sections[0]
        self.assertTrue(section.different_first_page_header_footer)  # the cover carries no header or footer
        self.assertEqual(text_of(section.first_page_header).strip() + text_of(section.first_page_footer).strip(), '')
        band = document.tables[0]
        self.assertEqual((len(band.rows), len(band.columns), fill(band.cell(0, 0))), (1, 1, '102433'))
        cover = band.cell(0, 0).text
        for text in ('Website Closers®', 'Confidential transaction materials', 'Acme Supplies',
                     'Seller Interview Workbook'):
            self.assertIn(text, cover)
        self.assertTrue(band.cell(0, 0).paragraphs[0].runs[0].font.all_caps)  # shown in capitals
        body = text_of(document)
        for text in ('Prepared for\tAnn Owner', 'Prepared by\tBea Broker', self.deal['code'],
                     f'Version {self.interview.version}', 'How to complete this workbook'):
            self.assertIn(text, body)

    def test_contents_link_to_every_section(self):
        Question.objects.create(interview=self.interview, section_title=INDUSTRY_SECTION, section_position=99,
                                position=999, prompt='Which competitors do you meet most often?', is_required=False)
        document = self.workbook()
        body = document.element.body
        anchors = [link.get(qn('w:anchor')) for link in body.iter(qn('w:hyperlink'))]
        bookmarks = {mark.get(qn('w:name')) for mark in body.iter(qn('w:bookmarkStart'))}
        headings = [p.text for p in document.paragraphs if re.match(r'^\d+\. ', p.text)]
        self.assertEqual(len(anchors), len(headings))
        self.assertTrue(set(anchors) <= bookmarks)
        self.assertIn(f'{len(headings)}. {INDUSTRY_SECTION}', headings)
        contents = text_of(document)
        self.assertIn(f'{INDUSTRY_SECTION}\t1 question', contents)
        self.assertIn('Questions about the industry and market', contents)  # the AI section's introduction

    def test_header_and_footer_of_the_question_pages(self):
        section = self.workbook().sections[0]
        header, footer = text_of(section.header), text_of(section.footer)
        self.assertIn('Website Closers®', header)
        self.assertIn('Confidential', header)
        self.assertIn('Acme Supplies', footer)
        self.assertIn('Seller Interview Workbook', footer)
        footer_xml = section.footer._element.xml
        self.assertIn('NUMPAGES', footer_xml)
        self.assertIn(' PAGE ', footer_xml)

    def test_question_tables_repeat_their_header_number_questions_and_keep_rows_whole(self):
        table = self.question_tables(self.workbook())[0]
        header = table.rows[0]
        self.assertEqual([c.text for c in header.cells], ['Question / Diligence Topic', 'Seller Response'])
        self.assertIsNotNone(header._tr.trPr.find(qn('w:tblHeader')))
        self.assertEqual(fill(header.cells[0]), '1F4E79')  # the brand colour, white text
        self.assertEqual({str(r.font.color.rgb) for r in header.cells[0].paragraphs[0].runs}, {'FFFFFF'})
        self.assertTrue(table.rows[1].cells[0].text.startswith('1.1\t'))
        self.assertTrue(table.rows[2].cells[0].text.startswith('1.2\t'))
        for row in table.rows[1:]:
            self.assertIsNotNone(row._tr.trPr.find(qn('w:cantSplit')))
        widths = [round(cell.width.inches, 2) for cell in header.cells]
        self.assertAlmostEqual(sum(widths), 7.0, places=1)  # the full text width, question column wider
        self.assertGreater(widths[0], widths[1])

    def test_tables_and_the_instructions_box_line_up_with_the_margins(self):
        document = self.workbook()
        self.assertEqual({table_left_edge(table) for table in document.tables}, {0})  # the cover band too
        boxed = [p for p in document.paragraphs if p.style.name == 'Workbook Callout']
        self.assertEqual(len(boxed), 5)  # the heading and four steps: one box
        self.assertEqual({box_edges(p) for p in boxed}, {(0, 0)})

    def test_a_section_that_starts_a_page_has_no_space_above_its_heading(self):
        headings = [p for p in self.workbook().paragraphs if p.style.name == 'Workbook Section']
        self.assertTrue(headings[0].paragraph_format.page_break_before)
        self.assertEqual(headings[0].paragraph_format.space_before, 0)
        self.assertGreater(headings[1].paragraph_format.space_before or headings[1].style.paragraph_format.space_before,
                           0)  # later sections keep the space that sets them apart

    def test_suggested_answers_are_labelled_and_confirmed_ones_are_not(self):
        legal = self.question('legal name')
        Question.objects.filter(id=legal.id).update(answer='Acme LLC', answer_state='confirmed')
        document = self.workbook()
        domains = self.response_cell(document, 'domains')
        self.assertEqual(domains.paragraphs[0].text, SUGGESTED_LABEL)
        self.assertIn('acme.test', domains.text)
        self.assertNotIn(SUGGESTED_LABEL, self.response_cell(document, 'legal name').text)

    def test_the_sellers_own_unconfirmed_answers_carry_no_label(self):
        legal = self.question('legal name')
        Question.objects.filter(id=legal.id).update(answer='Acme LLC', answer_state='prefilled',
                                                    prefill_source='Seller Word upload')
        cell = self.response_cell(self.workbook(), 'legal name')
        self.assertEqual(cell.text, 'Acme LLC')

    def test_round_trip_drops_the_label_and_keeps_the_suggestion_unconfirmed(self):
        upload = SimpleUploadedFile('interview.docx', self.download().content)
        response = self.client.post(f'{self.url}/interview/import', {'file': upload}, **self.csrf())
        self.assertEqual(response.status_code, 200, response.content)
        domains = self.question('domains')
        self.assertEqual((domains.answer, domains.answer_state), ('acme.test', 'prefilled'))
        self.assertTrue(domains.prefill_source.startswith('From intake'))

    def test_registered_mark_only_for_brands_that_use_one(self):
        other = Organization.objects.create(name='Harbor Advisors', slug='harbor-advisors')
        Membership.objects.create(user=self.broker, organization=other, role='broker')
        deal = self.create_deal(brand='Harbor Advisors', companyName='Plain Co')
        document = Document(io.BytesIO(self.client.get(f"/api/deals/{deal['_id']}/interview.docx").content))
        self.assertEqual(document.tables[0].cell(0, 0).paragraphs[0].text, 'Harbor Advisors')
        other.listing_rules = {'brand_mark': 'Harbor Advisors™'}
        other.save()
        document = Document(io.BytesIO(self.client.get(f"/api/deals/{deal['_id']}/interview.docx").content))
        self.assertEqual(document.tables[0].cell(0, 0).paragraphs[0].text, 'Harbor Advisors™')

    def test_the_editor_pages_get_the_word_files_cover(self):
        book = self.client.get(self.url).json()['deal']['interview']['workbook']
        self.assertEqual((book['mark'], book['primary'], book['onPrimary']), ('Website Closers®', '#1F4E79', '#FFFFFF'))
        self.assertEqual((book['company'], book['version']), ('Acme Supplies', self.interview.version))
        self.assertIn({'label': 'Prepared for', 'value': 'Ann Owner'}, book['details'])
        self.assertIn({'label': 'Deal reference', 'value': self.deal['code']}, book['details'])
        self.assertEqual(len(book['steps']), 4)
        self.assertIn('Questions about the industry and market', book['intros'][INDUSTRY_SECTION])
        document = self.workbook()  # one source: the Word file shows the same lines
        body = text_of(document) + '\n' + document.tables[0].cell(0, 0).text
        for item in book['details']:
            self.assertIn(f"{item['label']}\t{item['value']}", body)
        for text in [book['subtitle'], book['note'], *book['steps']]:
            self.assertIn(text, body)

    def test_download_is_named_after_the_company_and_version(self):
        disposition = self.download()['Content-Disposition']
        self.assertIn(f'filename="Acme_Supplies_Seller_Interview_v{self.interview.version}.docx"', disposition)


class WorkbookImportTest(ApiTestBase):
    def build(self, tables):
        """A .docx in the older layout: '1. Section' paragraphs, each followed by a two-column table."""
        document = Document()
        document.add_paragraph('Website Closers® Seller Interview Workbook')
        for section, rows, header in tables:
            document.add_paragraph(f'1. {section}')
            table = document.add_table(rows=0, cols=2)
            if header:
                cells = table.add_row().cells
                cells[0].text, cells[1].text = 'Question / Diligence Topic', 'Seller Response'
            for question, answer in rows:
                cells = table.add_row().cells
                cells[0].text, cells[1].text = question, answer
        buffer = io.BytesIO()
        document.save(buffer)
        return buffer.getvalue()

    def test_older_workbooks_still_import(self):
        rows = import_interview(self.build([('General Information', [('What do you sell?', 'Gear'),
                                                                     ('Note: Answer briefly', '')], True)]))
        self.assertEqual([(r['section'], r['text'], r['answer'], r['kind']) for r in rows],
                         [('General Information', 'What do you sell?', 'Gear', 'question'),
                          ('General Information', 'Answer briefly', '', 'note')])

    def test_tables_without_the_workbook_header_are_ignored(self):
        data = self.build([('Pasted', [('Revenue 2024', '1,000,000')], False),
                           ('General Information', [('What do you sell?', 'Gear')], True)])
        self.assertEqual([r['text'] for r in import_interview(data)], ['What do you sell?'])

    def test_question_numbers_are_removed(self):
        rows = import_interview(self.build([('General', [('2.4\tWhat do you sell? (optional)', 'Gear')], True)]))
        self.assertEqual([(r['text'], r['required']) for r in rows], [('What do you sell?', False)])

    def test_label_is_removed_from_an_answer(self):
        rows = import_interview(self.build([('General', [('What do you sell?', f'{SUGGESTED_LABEL}\nGear'),
                                                         ('Who are your customers?', 'Gyms')], True)]))
        self.assertEqual([(r['answer'], r['suggested']) for r in rows], [('Gear', True), ('Gyms', False)])
