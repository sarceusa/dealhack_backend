"""The Seller Interview Word workbook in the layout of the client's sample (Direct Peptides): a title block on page 1
instead of a cover, numbered sections of "Question / Diligence Topic | Seller Response" tables, tables, charts,
pictures and notes as standalone blocks between them, a centred footer; labels, brand mark, file name, and an importer
that reads the blocks back, drops the suggestion label and question numbers and still reads the older layouts."""
import io
import json

from django.core.files.uploadedfile import SimpleUploadedFile
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches
from docx.table import Table
from docx.text.paragraph import Paragraph
from lxml import etree
from PIL import Image

from accounts.models import Membership, Organization
from interviews.docx_io import SUGGESTED_LABEL, answer_text, import_interview, picture_width
from interviews.models import Interview, Question
from interviews.services import INDUSTRY_SECTION

from .testing import ApiTestBase

HEADER = ['Question / Diligence Topic', 'Seller Response']
ITEM_KEYS = {'section', 'text', 'answer', 'required', 'kind', 'notApplicable', 'naReason', 'suggested', 'tag', 'pictures',
             'chart'}


def jpeg_bytes(size=(400, 300), colour=(40, 120, 90)):
    buffer = io.BytesIO()
    Image.new('RGB', size, colour).save(buffer, 'JPEG')
    return buffer.getvalue()


def fill(cell):
    shading = cell._tc.tcPr.find(qn('w:shd'))
    return shading.get(qn('w:fill')) if shading is not None else None


def margins(cell):
    padding = cell._tc.tcPr.find(qn('w:tcMar'))
    return {side: int(padding.find(qn(f'w:{side}')).get(qn('w:w'))) for side in ('top', 'left', 'bottom', 'right')}


def table_left_edge(table):
    """Where Word draws a table's left border, in twips from the margin. In the compatibility mode python-docx
    writes (Word 2010), that is the table's indent less its first cell's left padding."""
    indent = table._tbl.tblPr.find(qn('w:tblInd'))
    return (int(indent.get(qn('w:w'))) if indent is not None else 0) - margins(table.rows[0].cells[0])['left']


def rows_of(table):
    return [[cell.text for cell in row.cells] for row in table.rows]


def is_question_table(item):
    return isinstance(item, Table) and [cell.text for cell in item.rows[0].cells] == HEADER


def tags_of(element):
    return [mark.get(qn('w:name')) for mark in element.iter(qn('w:bookmarkStart'))]


def tag(question_id):
    return f"q_{str(question_id).replace('-', '')}"


def alignment(paragraph):
    return paragraph.alignment if paragraph.alignment is not None else paragraph.style.paragraph_format.alignment


def save(document):
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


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
        return [t for t in document.tables if is_question_table(t)]

    def test_page_and_text_match_the_client_sample(self):
        document = self.workbook()
        section = document.sections[0]
        self.assertEqual((section.page_width.inches, section.page_height.inches), (8.5, 11))
        margins_ = [round(m.inches, 2) for m in (section.top_margin, section.bottom_margin, section.left_margin,
                                                 section.right_margin)]
        self.assertEqual(margins_, [0.7, 0.65, 0.7, 0.7])
        normal = document.styles['Normal'].font
        self.assertEqual((normal.name, normal.size.pt, str(normal.color.rgb)), ('Aptos', 10, '222222'))
        # Calibri stands in for Aptos where it is not installed (older Office versions).
        fonts = next(p for p in document.part.package.iter_parts() if p.partname == '/word/fontTable.xml')
        aptos = etree.fromstring(fonts.blob).find(f"{qn('w:font')}[@{qn('w:name')}='Aptos']")
        self.assertEqual(aptos.find(qn('w:altName')).get(qn('w:val')), 'Calibri')

    def test_page_one_opens_with_the_title_block_and_how_to_complete_it(self):
        document = self.workbook()
        paragraphs = document.paragraphs
        self.assertEqual([p.text for p in paragraphs[:2]], ['Website Closers®', 'Seller Interview Workbook'])
        for title in paragraphs[:2]:
            font = title.style.font
            self.assertEqual(alignment(title), WD_ALIGN_PARAGRAPH.RIGHT)
            self.assertEqual((font.bold, font.size.pt, str(font.color.rgb)), (True, 20, '1F4E79'))
        rule = paragraphs[2]
        bottom = rule._p.pPr.find(qn('w:pBdr')).find(qn('w:bottom'))
        self.assertEqual((rule.text, bottom.get(qn('w:val')), bottom.get(qn('w:sz')), bottom.get(qn('w:color'))),
                         ('', 'single', '12', 'auto'))  # 1.5 pt
        self.assertEqual(rule.style.paragraph_format.space_after.pt, 3)
        book = self.client.get(self.url).json()['deal']['interview']['workbook']
        steps = paragraphs[3:3 + len(book['steps'])]
        self.assertEqual([p.text for p in steps], [f'{n}. {step}' for n, step in enumerate(book['steps'], start=1)])
        self.assertEqual({(str(p.style.font.color.rgb), p.style.font.size.pt) for p in steps}, {('5A5A5A', 10)})
        self.assertEqual(steps[0].style.paragraph_format.space_after.pt, 2)
        self.assertEqual(steps[-1].paragraph_format.space_after.pt, 10)
        heading = paragraphs[3 + len(steps)]
        self.assertEqual((heading.style.name, heading.text),
                         ('Workbook Section', f'1. {self.interview.questions.first().section_title}'))
        # No cover page or contents page: nothing before the title, no page breaks, no links, no tables before 1.
        body = document.element.body
        self.assertIs(body[0], paragraphs[0]._p)
        self.assertLess(list(body).index(heading._p), list(body).index(body.find(qn('w:tbl'))))
        self.assertEqual(list(body.iter(qn('w:hyperlink'))), [])
        self.assertFalse(any(p.paragraph_format.page_break_before for p in paragraphs))
        self.assertFalse([br for br in body.iter(qn('w:br')) if br.get(qn('w:type')) == 'page'])
        text = '\n'.join(p.text for p in paragraphs)
        for old in ('Contents', 'Confidential transaction materials', 'How to complete this workbook', 'Prepared for'):
            self.assertNotIn(old, text)

    def test_a_centred_footer_on_every_page_and_no_header(self):
        section = self.workbook().sections[0]
        self.assertFalse(section.different_first_page_header_footer)
        self.assertTrue(section.header.is_linked_to_previous)  # no header of its own: nothing at the top of a page
        footer = section.footer.paragraphs
        self.assertEqual([p.text for p in footer], ['Website Closers® | Seller Interview Workbook | Acme Supplies'])
        self.assertEqual(alignment(footer[0]), WD_ALIGN_PARAGRAPH.CENTER)
        self.assertEqual((footer[0].style.font.size.pt, str(footer[0].style.font.color.rgb)), (8.5, '5A5A5A'))
        self.assertNotIn('PAGE', section.footer._element.xml)  # no page number

    def test_sections_are_numbered_with_their_introductions(self):
        Question.objects.create(interview=self.interview, section_title=INDUSTRY_SECTION, section_position=99,
                                position=999, prompt='Which competitors do you meet most often?', is_required=False)
        document = self.workbook()
        headings = [p for p in document.paragraphs if p.style.name == 'Workbook Section']
        titles = list(dict.fromkeys(q.section_title for q in self.interview.questions.all()))
        self.assertEqual([p.text for p in headings], [f'{n}. {title}' for n, title in enumerate(titles, start=1)])
        self.assertIn(f'{len(headings)}. {INDUSTRY_SECTION}', [p.text for p in headings])
        style = headings[0].style
        self.assertEqual((style.font.bold, style.font.size.pt, str(style.font.color.rgb)), (True, 12.5, '1F4E79'))
        self.assertEqual({run.font.color.rgb for p in headings for run in p.runs}, {None})  # all one colour
        self.assertTrue(style.paragraph_format.keep_with_next)
        self.assertEqual(headings[0].paragraph_format.space_before, 0)  # the first follows the steps
        self.assertIsNone(headings[1].paragraph_format.space_before)
        self.assertEqual(style.paragraph_format.space_before.pt, 12)
        intro = next(p for p in document.paragraphs if 'industry and market' in p.text)  # the AI section's introduction
        self.assertEqual((intro.style.name, str(intro.style.font.color.rgb), intro.style.font.size.pt),
                         ('Workbook Intro', '5A5A5A', 10.5))

    def test_question_tables_repeat_their_header_number_questions_and_keep_rows_whole(self):
        table = self.question_tables(self.workbook())[0]
        header = table.rows[0]
        self.assertEqual([c.text for c in header.cells], HEADER)
        self.assertIsNotNone(header._tr.trPr.find(qn('w:tblHeader')))  # repeated at the top of every page
        self.assertEqual({fill(cell) for cell in header.cells}, {'EAF0F8'})
        head = header.cells[0].paragraphs[0].style.font
        self.assertEqual((head.bold, head.size.pt, str(head.color.rgb)), (True, 9, '222222'))
        self.assertTrue(table.rows[1].cells[0].text.startswith('1.1\t'))
        self.assertTrue(table.rows[2].cells[0].text.startswith('1.2\t'))
        number = table.rows[1].cells[0].paragraphs[0].runs[0]
        self.assertEqual((number.text, number.font.size.pt, str(number.font.color.rgb), number.bold),
                         ('1.1', 8.5, '7A8691', None))
        for row in table.rows[1:]:
            self.assertIsNotNone(row._tr.trPr.find(qn('w:cantSplit')))
            self.assertIsNone(row._tr.trPr.find(qn('w:trHeight')))  # no minimum height
            self.assertEqual([fill(cell) for cell in row.cells], ['FFFFFF', 'F8F9FB'])
            self.assertEqual(margins(row.cells[1]), {'top': 120, 'left': 120, 'bottom': 160, 'right': 120})
            self.assertEqual(row.cells[0].paragraphs[0].style.font.size.pt, 9.5)
            self.assertEqual(row.cells[1].paragraphs[-1].style.font.size.pt, 9.5)  # under a suggestion's label too
        self.assertEqual([cell.width.twips for cell in header.cells], [5752, 4472])  # the 7.1" text width
        borders = table._tbl.tblPr.find(qn('w:tblBorders'))
        for side in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'):
            line = borders.find(qn(f'w:{side}'))
            self.assertEqual((line.get(qn('w:val')), line.get(qn('w:sz')), line.get(qn('w:color'))),
                             ('single', '6', 'CFD8E5'))

    def test_tables_line_up_with_the_margins(self):
        self.assertEqual({table_left_edge(table) for table in self.workbook().tables}, {0})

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

        def marks():
            document = Document(io.BytesIO(self.client.get(f"/api/deals/{deal['_id']}/interview.docx").content))
            return document.paragraphs[0].text, document.sections[0].footer.paragraphs[0].text

        self.assertEqual(marks(), ('Harbor Advisors', 'Harbor Advisors | Seller Interview Workbook | Plain Co'))
        other.listing_rules = {'brand_mark': 'Harbor Advisors™'}
        other.save()
        self.assertEqual(marks(), ('Harbor Advisors™', 'Harbor Advisors™ | Seller Interview Workbook | Plain Co'))

    def test_the_editor_pages_get_the_word_files_design(self):
        book = self.client.get(self.url).json()['deal']['interview']['workbook']
        self.assertEqual((book['mark'], book['primary'], book['onPrimary']), ('Website Closers®', '#1F4E79', '#FFFFFF'))
        self.assertEqual((book['company'], book['version']), ('Acme Supplies', self.interview.version))
        # The cover's fields stay in the payload (the pages no longer show them).
        self.assertIn({'label': 'Prepared for', 'value': 'Ann Owner'}, book['details'])
        self.assertIn({'label': 'Deal reference', 'value': self.deal['code']}, book['details'])
        self.assertTrue(book['subtitle'] and book['note'] and book['broker'])
        self.assertEqual(len(book['steps']), 4)
        self.assertIn('Questions about the industry and market', book['intros'][INDUSTRY_SECTION])
        document = self.workbook()  # one source: the Word file shows the same brand, title and steps
        texts = [p.text for p in document.paragraphs]
        self.assertEqual(texts[0], book['mark'])
        for number, step in enumerate(book['steps'], start=1):
            self.assertIn(f'{number}. {step}', texts)
        self.assertEqual(document.sections[0].footer.paragraphs[0].text,
                         f"{book['mark']} | Seller Interview Workbook | {book['company']}")

    def test_download_is_named_after_the_company_and_version(self):
        disposition = self.download()['Content-Disposition']
        self.assertIn(f'filename="Acme_Supplies_Seller_Interview_v{self.interview.version}.docx"', disposition)


class WorkbookBlocksTest(ApiTestBase):
    """Tables, charts, pictures and notes are standalone blocks between question tables, and come back from Word."""
    SUPPLIERS = [['Acme', '40%'], ['Bolt', '25%']]
    REVENUE = [['2024', '$1.0M'], ['2025', '$1.2M']]

    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"
        upload = SimpleUploadedFile('floor.jpg', jpeg_bytes(), content_type='image/jpeg')
        picture = self.client.post(f'{self.url}/files', {'file': upload, 'category': 'image'}, **self.csrf())
        self.assertIn(picture.status_code, (200, 201), picture.content)
        self.picture_id = picture.json()['file']['_id']
        rows = self.client.get(self.url).json()['deal']['interview']['questions']
        section = rows[0]['section']
        blocks = [
            {'tmpId': 'note', 'kind': 'note', 'text': 'Please attach the lease', 'answer': '', 'section': section},
            {'tmpId': 'table', 'kind': 'table', 'text': 'Top suppliers', 'section': section, 'required': False,
             'columns': ['Supplier', 'Share'], 'answer': json.dumps(self.SUPPLIERS)},
            {'tmpId': 'chart', 'kind': 'chart', 'text': 'Revenue by year', 'section': section, 'chartType': 'pie',
             'columns': ['Year', 'Revenue'], 'answer': json.dumps(self.REVENUE)},
            {'tmpId': 'picture', 'kind': 'image', 'text': 'Shop floor', 'answer': '', 'section': section,
             'attachmentId': self.picture_id},
            {'tmpId': 'empty', 'kind': 'table', 'text': 'Licences held', 'section': section,
             'columns': ['Licence', 'Expires'], 'answer': ''},
        ]
        response = self.send('patch', f'{self.url}/interview', {'questions': rows[:2] + blocks + rows[2:], 'removed': []})
        self.assertEqual(response.status_code, 200, response.content)
        self.ids = response.json()['createdIds']
        self.interview = Interview.objects.get(id=self.deal['interview']['_id'])
        self.assertEqual(rows[2]['section'], section)  # a question follows the blocks in the same section

    def download(self):
        response = self.client.get(f'{self.url}/interview.docx')
        self.assertEqual(response.status_code, 200)
        return response.content

    def import_docx(self, data):
        response = self.client.post(f'{self.url}/interview/import', {'file': SimpleUploadedFile('back.docx', data)},
                                    **self.csrf())
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def question(self, key=None, keyword=None):
        if key:
            return Question.objects.get(id=self.ids[key])
        return next(q for q in self.interview.questions.all() if keyword in q.prompt.lower())

    def block(self, document, key):
        """A block's body items: its caption (or note) and what follows it, up to the next caption, note, section
        heading or question table (the spacer that keeps a table block from the next table left out)."""
        content = list(document.iter_inner_content())
        start = next(i for i, item in enumerate(content)
                     if isinstance(item, Paragraph) and tag(self.ids[key]) in tags_of(item._p))
        end = next((i for i in range(start + 1, len(content)) if is_question_table(content[i])
                    or isinstance(content[i], Paragraph)
                    and content[i].style.name in ('Workbook Caption', 'Workbook Note', 'Workbook Section')), len(content))
        return [item for item in content[start:end]
                if not (isinstance(item, Paragraph) and item.style.name == 'Workbook Spacer' and not item.text)]

    def snapshot(self):
        return [(q.id, q.kind, q.section_title, q.prompt, q.answer, q.answer_state, q.na_reason, q.is_required,
                 q.columns, (q.settings or {}).get('chartType'), q.attachment_id)
                for q in Interview.objects.get(id=self.interview.id).questions.all()]

    def test_blocks_stand_alone_between_question_tables(self):
        document = Document(io.BytesIO(self.download()))
        primary = '1F4E79'

        note = self.block(document, 'note')
        self.assertEqual([(p.style.name, p.text) for p in note], [('Workbook Note', 'Please attach the lease')])
        style = note[0].style
        self.assertEqual((str(style.font.color.rgb), style.font.size.pt, style.font.italic), ('5A5A5A', 10.5, None))
        self.assertEqual((style.paragraph_format.space_before.pt, style.paragraph_format.space_after.pt), (6, 6))

        caption, grid = self.block(document, 'table')
        self.assertEqual((caption.style.name, caption.text), ('Workbook Caption', 'Table 1.3 · Top suppliers (optional)'))
        self.assertEqual([(r.text, r.bold, str(r.font.color.rgb) if r.font.color.rgb else None) for r in caption.runs],
                         [('Table 1.3', True, primary), (' · ', None, '5A5A5A'), ('Top suppliers', True, None),
                          (' (optional)', None, '5A5A5A')])
        self.assertTrue(caption.style.paragraph_format.keep_with_next)
        self.assertEqual(rows_of(grid), [['Supplier', 'Share'], *self.SUPPLIERS])
        self.assertIsNotNone(grid.rows[0]._tr.trPr.find(qn('w:tblHeader')))
        self.assertEqual({fill(cell) for cell in grid.rows[0].cells}, {'EAF0F8'})
        self.assertEqual([cell.width.twips for cell in grid.rows[1].cells], [5112, 5112])  # equal, full width
        self.assertEqual({cell.paragraphs[0].style.font.size.pt for cell in grid.rows[1].cells}, {9.5})

        caption, label, figure, grid = self.block(document, 'chart')
        self.assertEqual((caption.text, label.style.name, label.text), ('Chart 1.4 · Revenue by year', 'Workbook Label', 'Chart: pie'))
        self.assertEqual(str(label.style.font.color.rgb), '5A5A5A')
        self.assertEqual((alignment(figure), len(figure._p.findall(f".//{qn('w:drawing')}"))), (WD_ALIGN_PARAGRAPH.CENTER, 1))
        self.assertEqual(rows_of(grid), [['Year', 'Revenue'], *self.REVENUE])

        caption, figure = self.block(document, 'picture')
        self.assertEqual(caption.text, 'Picture · Shop floor')  # no number: nothing to answer
        self.assertEqual((alignment(figure), len(figure._p.findall(f".//{qn('w:drawing')}"))), (WD_ALIGN_PARAGRAPH.CENTER, 1))

        caption, grid = self.block(document, 'empty')
        self.assertEqual(caption.text, 'Table 1.5 · Licences held')
        self.assertEqual(rows_of(grid), [['Licence', 'Expires']] + [['', '']] * 3)  # three rows to fill in

        # The chart is 6.0 x 3.2 in; the picture fills the 6.5 x 4.5 in box as far as its shape allows (4:3).
        sizes = sorted((round(shape.width.inches, 2), round(shape.height.inches, 2)) for shape in document.inline_shapes)
        self.assertEqual(sizes, [(6.0, 3.2), (6.0, 4.5)])
        # Blocks are not rows of a question table, and every question table starts with its header row.
        for table in document.tables:
            self.assertFalse(set(tags_of(table._tbl)) & {tag(i) for i in self.ids.values()})
        content = list(document.iter_inner_content())
        tables = [item for item in content if isinstance(item, Table)
                  and any(row.cells[0].text[:1].isdigit() and '\t' in row.cells[0].text for row in item.rows)]
        self.assertTrue(all(is_question_table(table) for table in tables))
        resumed = next(table for table in tables if table.rows[1].cells[0].text.startswith('1.6\t'))
        self.assertIs(content[content.index(resumed) - 2]._tbl, grid._tbl)  # after the last block and its spacer
        # Word joins two tables with nothing between them: a block's table never touches the next question table.
        body = list(document.element.body)
        self.assertFalse(any(a.tag == b.tag == qn('w:tbl') for a, b in zip(body, body[1:])))

    def test_every_block_comes_back_from_the_workbook_as_a_row(self):
        staff, domains = self.question(keyword='employees'), self.question(keyword='domains')
        optional = self.interview.questions.filter(kind='question').first()
        Question.objects.filter(id=staff.id).update(answer_state='not_applicable', na_reason='No employees')
        Question.objects.filter(id=self.ids['empty']).update(answer_state='not_applicable', na_reason='No licences needed')
        Question.objects.filter(id=optional.id).update(is_required=False)

        items = import_interview(self.download())
        questions = list(self.interview.questions.all())
        self.assertEqual([item['tag'] for item in items], [q.id.hex for q in questions])  # one row each, in order
        self.assertEqual({frozenset(item) for item in items}, {frozenset(ITEM_KEYS)})  # the rows' keys
        row = {item['tag']: item for item in items}
        hexes = {key: Question.objects.get(id=value).id.hex for key, value in self.ids.items()}

        def picked(key, *names):
            return {name: row[hexes[key] if key in hexes else key][name] for name in names}

        self.assertEqual(picked('note', 'kind', 'text', 'answer', 'pictures'),
                         {'kind': 'note', 'text': 'Please attach the lease', 'answer': '', 'pictures': 0})
        self.assertEqual(picked('table', 'kind', 'text', 'answer', 'required', 'notApplicable', 'chart'),
                         {'kind': 'question', 'text': 'Top suppliers', 'answer': 'Supplier | Share\nAcme | 40%\nBolt | 25%',
                          'required': False, 'notApplicable': False, 'chart': False})
        self.assertEqual(picked('chart', 'kind', 'text', 'answer', 'required', 'chart', 'pictures'),
                         {'kind': 'question', 'text': 'Revenue by year', 'required': True, 'chart': True, 'pictures': 1,
                          'answer': 'Chart: pie\nYear | Revenue\n2024 | $1.0M\n2025 | $1.2M'})
        self.assertEqual(picked('picture', 'kind', 'text', 'answer', 'pictures'),
                         {'kind': 'image', 'text': 'Shop floor', 'answer': '', 'pictures': 1})
        self.assertEqual(picked('empty', 'answer', 'notApplicable', 'naReason'),
                         {'answer': '', 'notApplicable': True, 'naReason': 'No licences needed'})
        self.assertEqual(picked(staff.id.hex, 'answer', 'notApplicable', 'naReason'),
                         {'answer': '', 'notApplicable': True, 'naReason': 'No employees'})
        self.assertEqual(picked(domains.id.hex, 'answer', 'suggested'), {'answer': 'acme.test', 'suggested': True})
        self.assertEqual(picked(optional.id.hex, 'text', 'required'), {'text': optional.prompt, 'required': False})
        for question in questions:  # the question numbers are removed; every row keeps its question's section
            self.assertEqual((row[question.id.hex]['text'], row[question.id.hex]['section']),
                             (question.prompt, question.section_title))

    def test_a_round_trip_keeps_every_block_and_answer(self):
        staff = self.question(keyword='employees')
        Question.objects.filter(id=staff.id).update(answer_state='not_applicable', na_reason='No employees')
        Question.objects.filter(id=self.ids['empty']).update(answer_state='not_applicable', na_reason='No licences needed')
        optional = self.interview.questions.filter(kind='question').first()
        Question.objects.filter(id=optional.id).update(is_required=False)
        before = self.snapshot()
        body = self.import_docx(self.download())
        self.assertEqual(self.snapshot(), before)  # ids, kinds, captions, rows, chart type, picture, N/A, states
        self.assertNotIn('picture', body['notice'].lower())  # the chart's and the picture block's own pictures
        domains = self.question(keyword='domains')
        self.assertTrue(domains.prefill_source.startswith('From intake'))  # a suggestion left as it was

    def test_changes_made_in_word_come_back(self):
        document = Document(io.BytesIO(self.download()))
        caption, grid = self.block(document, 'table')
        caption.runs[2].text = 'Our main suppliers'  # the caption's text edited
        cells = grid.add_row().cells
        cells[0].text, cells[1].text = 'Crate', '10%'
        caption, label, figure, chart = self.block(document, 'chart')
        for run in caption.runs[1:]:  # the whole caption retyped: still the chart's (its style and bookmark)
            run._r.getparent().remove(run._r)
        caption.runs[0].text = 'Revenue history'
        label.runs[0].text = 'Chart: bar'
        chart.rows[2].cells[1].text = '$1.3M'
        caption, empty = self.block(document, 'empty')
        empty.rows[1].cells[0].text, empty.rows[1].cells[1].text = 'Food permit', '2026-01'
        self.import_docx(save(document))
        table, chart, empty = (self.question(key) for key in ('table', 'chart', 'empty'))
        self.assertEqual((table.kind, table.prompt, table.is_required, json.loads(table.answer)),
                         ('table', 'Our main suppliers', False, self.SUPPLIERS + [['Crate', '10%']]))
        self.assertEqual((chart.kind, chart.prompt, chart.settings['chartType'], json.loads(chart.answer)),
                         ('chart', 'Revenue history', 'bar', [['2024', '$1.0M'], ['2025', '$1.3M']]))
        self.assertEqual((empty.kind, json.loads(empty.answer)), ('table', [['Food permit', '2026-01']]))

    def test_na_on_a_table_or_chart_follows_its_caption_and_comes_back(self):
        Question.objects.filter(id__in=[self.ids['chart'], self.ids['empty']]).update(
            answer_state='not_applicable', na_reason='No history yet')
        data = self.download()
        document = Document(io.BytesIO(data))
        caption, label, na, figure, grid = self.block(document, 'chart')
        self.assertEqual((label.text, na.text, rows_of(grid)[0]), ('Chart: pie', 'N/A - No history yet', ['Year', 'Revenue']))
        caption, na, grid = self.block(document, 'empty')
        self.assertEqual((na.text, na.style.font.size.pt, len(grid.rows)), ('N/A - No history yet', 9.5, 4))  # the table follows
        rows = {item['tag']: item for item in import_interview(data)}
        chart = rows[Question.objects.get(id=self.ids['chart']).id.hex]
        self.assertEqual((chart['answer'], chart['notApplicable']), ('Chart: pie\nN/A - No history yet', False))
        from interviews.docx_io import as_chart_row
        self.assertEqual({k: as_chart_row(chart)[k] for k in ('answer', 'notApplicable', 'naReason', 'chartType')},
                         {'answer': '', 'notApplicable': True, 'naReason': 'No history yet', 'chartType': 'pie'})
        empty = rows[Question.objects.get(id=self.ids['empty']).id.hex]
        self.assertEqual((empty['notApplicable'], empty['naReason']), (True, 'No history yet'))

    def test_an_older_workbook_with_blocks_as_rows_still_imports(self):
        """The previous layout: every block a row of its section's question table, with "Note: ", "Image: " and
        "Chart: " labels, the row tag on the question cell."""
        document = Document()
        cells_for = {
            self.ids['note']: ('Note: Please attach the lease', ''),
            self.ids['table']: ('1.3\tTop suppliers (optional)', 'Supplier | Share\nAcme | 55%'),
            self.ids['chart']: ('1.4\tRevenue by year', 'Chart: line\nYear | Revenue\n2024 | $2.0M'),
            self.ids['picture']: ('Image: Shop floor', ''),
            self.ids['empty']: ('1.5\tLicences held', 'Licence | Expires\nFood permit | 2026-01'),
        }
        table, section, number = None, None, 0
        for index, question in enumerate(self.interview.questions.all()):
            if question.section_title != section:
                section, number = question.section_title, number + 1
                document.add_paragraph(f'{number}. {section}')
                table = document.add_table(rows=1, cols=2)
                table.rows[0].cells[0].text, table.rows[0].cells[1].text = HEADER
            optional = '' if question.is_required else ' (optional)'
            prompt, answer = cells_for.get(str(question.id), (question.prompt + optional, answer_text(question)))
            cells = table.add_row().cells
            cells[0].text, cells[1].text = prompt, answer
            start = OxmlElement('w:bookmarkStart')
            start.set(qn('w:id'), str(10000 + index))
            start.set(qn('w:name'), tag(question.id))
            cells[0].paragraphs[0]._p.insert(0, start)
            if question.kind == 'image':
                cells[1].paragraphs[0].add_run().add_picture(io.BytesIO(jpeg_bytes()), width=Inches(1))
        before = {row[0]: row for row in self.snapshot()}
        body = self.import_docx(save(document))
        self.assertNotIn('picture', body['notice'].lower())
        after = {row[0]: row for row in self.snapshot()}
        self.assertEqual(set(after), set(before))  # every question kept, none added
        table, chart, empty = (self.question(key) for key in ('table', 'chart', 'empty'))
        self.assertEqual((table.kind, table.is_required, json.loads(table.answer)), ('table', False, [['Acme', '55%']]))
        self.assertEqual((chart.kind, chart.settings['chartType'], json.loads(chart.answer)), ('chart', 'line', [['2024', '$2.0M']]))
        self.assertEqual(json.loads(empty.answer), [['Food permit', '2026-01']])
        for key in ('note', 'picture'):
            self.assertEqual(after[self.question(key).id], before[self.question(key).id])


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
        return save(document)

    def test_older_workbooks_still_import(self):
        rows = import_interview(self.build([('General Information', [('What do you sell?', 'Gear'),
                                                                     ('Note: Answer briefly', '')], True)]))
        self.assertEqual([(r['section'], r['text'], r['answer'], r['kind']) for r in rows],
                         [('General Information', 'What do you sell?', 'Gear', 'question'),
                          ('General Information', 'Answer briefly', '', 'note')])

    def test_older_rows_for_pictures_tables_and_charts_still_import(self):
        rows = import_interview(self.build([('General', [
            ('Image: Shop floor', ''), ('Image:', ''), ('1.3\tTop suppliers (optional)', 'Supplier | Share\nAcme | 40%'),
            ('1.4\tRevenue by year', 'Chart: line\nYear | Revenue\n2024 | 1'), ('1.5\tStaff', 'N/A - none')], True)]))
        self.assertEqual([(r['kind'], r['text'], r['answer'], r['required'], r['chart'], r['notApplicable']) for r in rows],
                         [('image', 'Shop floor', '', True, False, False), ('image', '', '', True, False, False),
                          ('question', 'Top suppliers', 'Supplier | Share\nAcme | 40%', False, False, False),
                          ('question', 'Revenue by year', 'Chart: line\nYear | Revenue\n2024 | 1', True, True, False),
                          ('question', 'Staff', '', True, False, True)])
        self.assertEqual({frozenset(r) for r in rows}, {frozenset(ITEM_KEYS)})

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

    def test_a_picture_is_at_most_6_5_inches_wide_and_4_5_tall(self):
        self.assertEqual(picture_width((800, 300)), 6.5)  # wide: the full 6.5"
        self.assertEqual(picture_width((300, 600)), 2.25)  # tall: 4.5" high
        self.assertEqual(picture_width(None), 6.0)  # size unknown: taken as 4:3
