"""Tables and charts in the Seller Interview (Track A3).

A chart block is a table (rows under its columns, JSON) plus a chart type (bar, line or pie) kept in its settings.
The Word file shows the chart as a standalone block: its caption, a "Chart: <type>" line, the chart's picture (full
width, centred) and its rows as a Word table; changed rows come back as the new rows, and a chart sent back unchanged
or with its rows emptied keeps its data."""
import io
import json

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.utils import timezone
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Inches
from docx.table import Table
from docx.text.paragraph import Paragraph

from deals.models import Deal
from interviews.models import Question

from .testing import ApiTestBase

ROWS = [['2024', '$1.0M'], ['2025', '$1.2M']]


class ChartTestBase(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"

    def rows(self):
        return self.client.get(self.url).json()['deal']['interview']['questions']

    def save(self, questions, status=200, **extra):
        response = self.send('patch', f'{self.url}/interview', {'questions': questions, **extra})
        self.assertEqual(response.status_code, status, response.content)
        return response.json()

    def add_chart(self, chart_type='line', caption='Revenue by year', rows=ROWS, **fields):
        loaded = self.rows()
        block = {'tmpId': 'c', 'kind': 'chart', 'text': caption, 'answer': json.dumps(rows) if rows else '',
                 'section': loaded[1]['section'], 'columns': ['Year', 'Revenue'], **fields}
        if chart_type is not None:
            block['chartType'] = chart_type
        body = self.save(loaded[:2] + [block] + loaded[2:], removed=[])
        return next(q for q in body['deal']['interview']['questions'] if q['_id'] == body['createdIds']['c'])

    def docx(self):
        response = self.client.get(f'{self.url}/interview.docx')
        self.assertEqual(response.status_code, 200)
        return response.content

    def import_docx(self, data):
        upload = SimpleUploadedFile('back.docx', data)
        response = self.client.post(f'{self.url}/interview/import', {'file': upload}, **self.csrf())
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def chart_block(self, document, chart):
        """The chart's block in a workbook: its caption (which carries the chart's bookmark), its "Chart: <type>" line,
        the paragraph with its picture (None without one) and its data table."""
        tag = f"q_{chart['_id'].replace('-', '')}"
        content = list(document.iter_inner_content())
        start = next((i for i, item in enumerate(content) if isinstance(item, Paragraph)
                      and any(b.get(qn('w:name')) == tag for b in item._p.iter(qn('w:bookmarkStart')))), None)
        if start is None:
            raise AssertionError('chart block not found')
        end = next(i for i in range(start, len(content)) if isinstance(content[i], Table))
        figures = [p for p in content[start + 2:end] if p._p.find(f".//{qn('w:drawing')}") is not None]
        return {'caption': content[start], 'label': content[start + 1], 'figure': figures[0] if figures else None,
                'table': content[end]}

    def rows_of(self, table):
        return [[cell.text for cell in row.cells] for row in table.rows]


class ChartBlockTest(ChartTestBase):
    def test_a_chart_keeps_its_type_and_rows(self):
        chart = self.add_chart('line')
        self.assertEqual((chart['kind'], chart['chartType'], json.loads(chart['answer'])), ('chart', 'line', ROWS))
        self.assertEqual(Question.objects.get(id=chart['_id']).settings.get('chartType'), 'line')

    def test_a_new_chart_without_a_known_type_is_a_bar_chart(self):
        self.assertEqual(self.add_chart(None)['chartType'], 'bar')
        self.assertEqual(self.add_chart('radar')['chartType'], 'bar')

    def test_a_save_that_does_not_send_the_type_keeps_it(self):
        chart = self.add_chart('pie')
        rows = [{k: v for k, v in q.items() if k != 'chartType'} for q in self.rows()]
        self.save(rows, removed=[])
        self.assertEqual(Question.objects.get(id=chart['_id']).settings.get('chartType'), 'pie')

    def test_the_type_can_be_changed_and_a_table_has_none(self):
        chart = self.add_chart('bar')
        rows = self.rows()
        self.save([dict(q, chartType='line') if q['_id'] == chart['_id'] else q for q in rows], removed=[])
        self.assertEqual(Question.objects.get(id=chart['_id']).settings.get('chartType'), 'line')
        rows = self.rows()
        body = self.save([dict(q, kind='table') if q['_id'] == chart['_id'] else q for q in rows], removed=[])
        table = next(q for q in body['deal']['interview']['questions'] if q['_id'] == chart['_id'])
        self.assertEqual((table['kind'], table['chartType'], json.loads(table['answer'])), ('table', None, ROWS))
        self.assertNotIn('chartType', Question.objects.get(id=chart['_id']).settings)

    def test_the_broker_edits_a_table_grid(self):
        """The grid sends its columns and rows; both are kept."""
        loaded = self.rows()
        table = {'tmpId': 't', 'kind': 'table', 'text': 'Top suppliers', 'section': loaded[0]['section'],
                 'columns': ['Supplier', 'Share', 'Since'], 'answer': json.dumps([['Acme', '40%', '2019']])}
        body = self.save(loaded + [table], removed=[])
        saved = next(q for q in body['deal']['interview']['questions'] if q['_id'] == body['createdIds']['t'])
        self.assertEqual((saved['columns'], json.loads(saved['answer'])), (['Supplier', 'Share', 'Since'], [['Acme', '40%', '2019']]))

    def test_the_seller_page_has_the_chart_type(self):
        chart = self.add_chart('line')
        self.assertEqual(self.send('post', f'{self.url}/interview/approve').status_code, 200)
        token = self.send('post', f'{self.url}/interview/invite').json()['sellerUrl'].rsplit('/', 1)[-1]
        questions = Client().get(f'/api/seller/{token}').json()['interview']['questions']
        self.assertEqual(next(q for q in questions if q['id'] == chart['_id'])['chartType'], 'line')


class WordChartTest(ChartTestBase):
    def test_the_word_file_shows_the_chart_and_its_rows(self):
        from docx import Document

        chart = self.add_chart('line')
        document = Document(io.BytesIO(self.docx()))
        self.assertEqual(len(document.inline_shapes), 1)
        block = self.chart_block(document, chart)
        caption, label = block['caption'], block['label']
        self.assertEqual(caption.style.name, 'Workbook Caption')
        self.assertRegex(caption.text, r'^Chart \d+\.\d+ · Revenue by year$')
        self.assertEqual((label.style.name, label.text), ('Workbook Label', 'Chart: line'))
        figure = block['figure']
        self.assertEqual(figure.alignment or figure.style.paragraph_format.alignment, WD_ALIGN_PARAGRAPH.CENTER)
        shape = document.inline_shapes[0]
        self.assertEqual((shape.width, shape.height), (Inches(6.0), Inches(3.2)))  # the chart's full-width size
        self.assertEqual(self.rows_of(block['table']), [['Year', 'Revenue'], ['2024', '$1.0M'], ['2025', '$1.2M']])

    def test_a_chart_without_numbers_has_no_picture(self):
        from docx import Document

        chart = self.add_chart('bar', rows=[['2024', 'busy year']])
        document = Document(io.BytesIO(self.docx()))
        self.assertEqual(len(document.inline_shapes), 0)
        block = self.chart_block(document, chart)
        self.assertIsNone(block['figure'])
        self.assertEqual(self.rows_of(block['table']), [['Year', 'Revenue'], ['2024', 'busy year']])

    def test_a_round_trip_keeps_the_chart(self):
        chart = self.add_chart('pie')
        body = self.import_docx(self.docx())
        after = next(q for q in body['deal']['interview']['questions'] if q['_id'] == chart['_id'])
        self.assertEqual((after['kind'], after['chartType'], json.loads(after['answer'])), ('chart', 'pie', ROWS))
        self.assertNotIn('picture', body['notice'].lower())  # the chart's own picture is not "added in Word"
        stored = Question.objects.get(id=chart['_id'])
        self.assertEqual((stored.answer_state, stored.prefill_source), ('prefilled', 'Broker edit'))  # unchanged

    def edited(self, chart, rows):
        """The workbook with the chart table's rows below its header replaced by `rows` (its picture and Chart line
        kept); None empties their cells."""
        from docx import Document

        document = Document(io.BytesIO(self.docx()))
        table = self.chart_block(document, chart)['table']
        for row in table.rows[1:]:
            if rows is None:
                for cell in row.cells:
                    cell.text = ''
            else:
                row._tr.getparent().remove(row._tr)
        for values in rows or []:
            for cell, value in zip(table.add_row().cells, values):
                cell.text = value
        buffer = io.BytesIO()
        document.save(buffer)
        return buffer.getvalue()

    def test_rows_changed_in_word_become_the_chart_rows(self):
        chart = self.add_chart('bar')
        body = self.import_docx(self.edited(chart, [['2024', '$1.0M'], ['2025', '$1.3M'], ['2026', '$1.5M']]))
        after = next(q for q in body['deal']['interview']['questions'] if q['_id'] == chart['_id'])
        self.assertEqual(json.loads(after['answer']), [['2024', '$1.0M'], ['2025', '$1.3M'], ['2026', '$1.5M']])
        self.assertEqual(after['chartType'], 'bar')

    def test_a_chart_emptied_in_word_keeps_the_rows(self):
        chart = self.add_chart('bar')
        body = self.import_docx(self.edited(chart, None))
        after = next(q for q in body['deal']['interview']['questions'] if q['_id'] == chart['_id'])
        self.assertEqual(json.loads(after['answer']), ROWS)

    def test_a_chart_type_changed_in_word_is_kept(self):
        from docx import Document

        chart = self.add_chart('bar')
        document = Document(io.BytesIO(self.docx()))
        label = self.chart_block(document, chart)['label']
        for run in label.runs[1:]:
            run._r.getparent().remove(run._r)
        label.runs[0].text = 'Chart: line'
        buffer = io.BytesIO()
        document.save(buffer)
        body = self.import_docx(buffer.getvalue())
        after = next(q for q in body['deal']['interview']['questions'] if q['_id'] == chart['_id'])
        self.assertEqual((after['chartType'], json.loads(after['answer'])), ('line', ROWS))

    def test_the_seller_fills_chart_rows_in_word(self):
        chart = self.add_chart('bar', rows=[])
        self.assertEqual(self.send('post', f'{self.url}/interview/approve').status_code, 200)
        token = self.send('post', f'{self.url}/interview/invite').json()['sellerUrl'].rsplit('/', 1)[-1]
        seller = Client(enforce_csrf_checks=True)
        seller.get(f'/api/seller/{token}')
        document_bytes = seller.get(f'/api/seller/{token}/interview.docx').content
        from docx import Document

        document = Document(io.BytesIO(document_bytes))
        block = self.chart_block(document, chart)
        self.assertEqual(block['label'].text, 'Chart: bar')
        table = block['table']
        self.assertEqual(self.rows_of(table), [['Year', 'Revenue']] + [['', '']] * 3)  # empty rows to fill in
        for row, values in zip(table.rows[1:], (('2024', '900K'), ('2025', '1.1M'))):
            row.cells[0].text, row.cells[1].text = values
        buffer = io.BytesIO()
        document.save(buffer)
        response = seller.post(f'/api/seller/{token}/import', {'file': SimpleUploadedFile('filled.docx', buffer.getvalue()), 'confirm': '1'},
                               HTTP_X_CSRFTOKEN=seller.cookies['csrftoken'].value)
        self.assertEqual(response.status_code, 200, response.content)
        stored = Question.objects.get(id=chart['_id'])
        self.assertEqual(json.loads(stored.answer), [['2024', '900K'], ['2025', '1.1M']])


class ChartsInTheCimTest(ChartTestBase):
    def test_table_and_chart_answers_are_not_printed_as_text_in_the_draft(self):
        from collateral.composition import _answered

        chart = self.add_chart('bar', caption='Revenue mix by product line')
        Question.objects.filter(id=chart['_id']).update(answer_state='confirmed', confirmed_at=timezone.now())
        deal = Deal.objects.get(id=self.deal['_id'])
        prompts = [row['prompt'] for row in _answered(deal.interviews.order_by('-created_at').first())]
        self.assertNotIn('Revenue mix by product line', prompts)
