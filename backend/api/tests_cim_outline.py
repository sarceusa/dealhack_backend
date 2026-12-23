"""CIM rebuild, outline and renderer (Track B3): the house structure (cover, Important Notice, contents, section dividers,
executive summary, company overview, financial overview, growth, closing summary with the code name, About Us, Seller
Interview appendix), pages only where the data supports them, native PowerPoint tables, charts and key-figure tiles,
the brand's logo and text from the owner console, and pictures placed by page key."""
import io
import json
from pathlib import Path

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from pptx import Presentation
from pptx.enum.chart import XL_CHART_TYPE

from accounts.models import Organization, User
from collateral.blocks import BlockError, block_lines, clean_block, clean_page
from collateral.composition import compose
from collateral.models import CimVersion
from deals.models import Deal, StoredFile
from deals.storage import file_path
from interviews.models import Interview, Question
from interviews.services import bump

from .testing import PASSWORD
from .tests_cim import CimTestBase, fake_renders
from .tests_interview_images import jpeg_bytes

SECTIONS = ['Executive Summary', 'Company Overview', 'Financial Overview', 'Growth & Transition', 'Appendix']


def deck_of(number):
    version = CimVersion.objects.get(number=number)
    return Presentation(io.BytesIO(file_path(version.pptx_file).read_bytes()))


def slide_text(slide):
    parts = []
    for shape in slide.shapes:
        if shape.has_text_frame and shape.text_frame.text.strip():
            parts.append(shape.text_frame.text)
        if getattr(shape, 'has_table', False) and shape.has_table:
            parts += [cell.text for row in shape.table.rows for cell in row.cells]
    return '\n'.join(parts)


class OutlineTestBase(CimTestBase):
    """A deal whose interview has a known set of answers, confirmed by the seller, and an approved financial review."""

    ANSWERS = [  # (section, prompt, answer, kind, columns)
        ('About the business', 'Describe the business and its history.', 'Founded in 2016 as an online store.', 'question', []),
        ('About the business', 'What products do you sell?', 'Outdoor gear and camping supplies. The range covers '
         'tents, stoves, packs and clothing from partner brands, picked for weekend hikers and families.', 'question', []),
        ('About the business', 'Who are your customers?', 'Campers and hikers across the US. Most buyers are '
         'families planning weekend trips, and many come back each spring to replace gear and add to their kit.', 'question', []),
        ('About the business', 'How many employees work in the business?', 'Two part-time staff. One packs and '
         'ships orders from the garage workshop, and the other answers customers and keeps the product pages up to date.', 'question', []),
        ('About the business', 'Thank you for your time.', '', 'note', []),
        ('Growth', 'What are the growth opportunities?', 'Wholesale accounts and Amazon Europe.', 'question', []),
        ('Growth', 'Why are you selling?', 'Retirement. The owner has run the store since it opened, wants to spend more time with '
         'family, and would like to hand it to a buyer who will keep the name, the staff and the supplier relationships. The owner is '
         'ready to stay on part time while the new owner learns the busy spring season.', 'question', []),
        ('Numbers', 'Sales by channel', json.dumps([['Amazon', '60%'], ['Shopify', '40%']]), 'table', ['Channel', 'Share']),
        ('Numbers', 'Revenue by year', json.dumps([['2024', '1,000,000'], ['2025', '1,200,000']]), 'chart', ['Year', 'Revenue']),
    ]

    def setUp(self):
        super().setUp()
        self.deal_row = Deal.objects.get(id=self.deal['_id'])

    def make_ready(self):
        interview = Interview.objects.get(id=self.deal['interview']['_id'])
        interview.questions.all().delete()
        sections = list(dict.fromkeys(s for s, *_ in self.ANSWERS))
        for position, (section, prompt, answer, kind, columns) in enumerate(self.ANSWERS):
            Question.objects.create(interview=interview, section_title=section, section_position=sections.index(section),
                                    position=position, prompt=prompt, answer=answer or None, kind=kind, columns=columns,
                                    answer_state='confirmed' if answer else 'open',
                                    confirmed_at=timezone.now() if answer else None,
                                    settings={'chartType': 'bar'} if kind == 'chart' else {})
        Question.objects.create(interview=interview, section_title='Numbers', section_position=2, position=99,
                                prompt='What licences do you hold?', answer='AI GUESS about licences', answer_state='prefilled',
                                prefill_source='AI draft from the website')
        bump(interview, status=Interview.Status.SUBMITTED, submitted_at=timezone.now())
        self.approve_financials()

    def draft(self):
        with fake_renders():
            response = self.send('post', f'{self.url}/cim/draft')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['deal']['cim']


class TypedPageFieldsTest(CimTestBase):
    def test_a_page_keeps_its_section(self):
        page = clean_page({'key': 'products', 'title': 'Products', 'body': 'Gear.', 'section': ' Company Overview '}, 1)
        self.assertEqual(page['section'], 'Company Overview')
        self.assertNotIn('section', clean_page({'title': 'Products', 'body': 'Gear.', 'section': ''}, 1))

    def test_a_question_and_answer_block(self):
        block = clean_block({'type': 'qa', 'source': 'interview', 'items': [
            {'question': 'Why are you selling?', 'answer': 'Retirement.'}]}, 'qa')
        self.assertEqual(block['items'], [{'question': 'Why are you selling?', 'answer': 'Retirement.'}])
        self.assertEqual(block_lines(block), ['Q: Why are you selling?', 'A: Retirement.'])
        for bad in ({'type': 'qa', 'items': []}, {'type': 'qa', 'items': [{'question': '', 'answer': 'x'}]}):
            with self.subTest(bad=bad), self.assertRaises(BlockError):
                clean_block(bad, 'qa')


class OutlineTest(OutlineTestBase):
    def test_the_outline_follows_the_house_structure(self):
        self.make_ready()
        Deal.objects.filter(id=self.deal['_id']).update(code_name='Project Maple')
        pages = compose(Deal.objects.get(id=self.deal['_id']))['pages']
        keys = [p['key'] for p in pages]
        # the introduction, why to own it (always, from the strongest facts), the numbers, then the financial summary
        self.assertEqual(keys[:3], ['executive-summary', 'investment-highlights', 'financial-summary'])
        self.assertNotIn('key-metrics', keys)  # this seller gave no operating figures to show
        for key in ('business-overview', 'products-services', 'customers-market', 'operations-team', 'profit-and-loss',
                    'revenue-and-margins', 'growth-opportunities', 'reason-for-sale-transition'):
            self.assertIn(key, keys)
        self.assertLess(keys.index('operations-team'), keys.index('profit-and-loss'))
        self.assertLess(keys.index('profit-and-loss'), keys.index('growth-opportunities'))
        self.assertNotIn('deal-summary', keys)  # the numbers page has the key figures; they are not repeated at the end
        # every page names its section, and the sections come in the house order
        sections = list(dict.fromkeys(p['section'] for p in pages))
        self.assertEqual(sections, SECTIONS)

    def test_pages_without_data_are_left_out_with_a_reason(self):
        self.make_ready()
        Question.objects.filter(interview__deal=self.deal_row, prompt__startswith='Who are').update(
            answer=None, answer_state='open', confirmed_at=None)
        plan = compose(self.deal_row)
        keys = [p['key'] for p in plan['pages']]
        self.assertNotIn('customers-market', keys)  # a required topic with no answer is left out, not a placeholder
        self.assertNotIn('legal-compliance', keys)  # only an unconfirmed AI suggestion covers it
        self.assertNotIn('suppliers-inventory', keys)
        excluded = {e['title']: e['reason'] for e in plan['excluded']}
        self.assertIn('Legal & Compliance', excluded)
        self.assertIn('no confirmed', excluded['Customers & Market'])
        self.assertNotIn('No Seller Interview answers', json.dumps(plan['pages']))  # no placeholder pages

    def test_each_answer_is_drafted_on_one_topic_page_only(self):
        self.make_ready()
        interview = Interview.objects.get(id=self.deal['interview']['_id'])
        Question.objects.create(interview=interview, section_title='Growth', section_position=1, position=50,
                                prompt='What transition support will you offer after the sale?',
                                answer='Ninety days of training.', answer_state='confirmed', confirmed_at=timezone.now())
        # (the Investment Highlights draw on the strongest facts of every topic)
        pages = [p for p in compose(self.deal_row)['pages'] if p['layout'] == 'text' and p['key'] != 'investment-highlights']
        where = {}
        for page in pages:
            for line in filter(None, page['body'].split('\n')):
                where.setdefault(line, []).append(page['key'])
        self.assertEqual({line: keys for line, keys in where.items() if len(keys) > 1}, {})
        # the question's own words count more than the name of its interview section ("Growth")
        for answer in ('Retirement.', 'Ninety days of training.'):
            self.assertEqual([p['key'] for p in pages if answer in p['body']], ['reason-for-sale-transition'], answer)

    def add_answers(self, *rows):
        interview = Interview.objects.get(id=self.deal['interview']['_id'])
        for position, (prompt, answer) in enumerate(rows, start=60):
            Question.objects.create(interview=interview, section_title='Other', section_position=3, position=position,
                                    prompt=prompt, answer=answer, answer_state='confirmed', confirmed_at=timezone.now())

    def test_thin_optional_topics_are_merged_into_one_page(self):
        self.make_ready()
        self.add_answers(('Who are your main suppliers?', 'Two domestic suppliers.'),
                         ('Which software platform runs the store?', 'Shopify.'),
                         ('Do you own any trademarks?', 'One registered trademark.'))
        pages = compose(self.deal_row)['pages']
        keys = [p['key'] for p in pages]
        for key in ('suppliers-inventory', 'technology-platforms', 'intellectual-property'):
            self.assertNotIn(key, keys)
        merged = next(p for p in pages if p['key'] == 'further-business-details')
        self.assertEqual((merged['title'], merged['section'], merged['layout']),
                         ('Suppliers & Technology', 'Company Overview', 'text'))  # named by its topics
        for answer in ('Two domestic suppliers.', 'Shopify.', 'One registered trademark.'):
            self.assertIn(answer, merged['body'])
        self.assertEqual(len(merged['answers']), 3)
        for title in ('Suppliers & Inventory', 'Technology & Intellectual Property'):
            self.assertIn(title, merged['reason'])
        self.assertLess(keys.index('operations-team'), keys.index('further-business-details'))
        self.assertLess(keys.index('further-business-details'), keys.index('profit-and-loss'))

    def test_operating_figures_get_a_metrics_page_and_each_figure_once(self):
        self.make_ready()
        self.add_answers(('What is your average order value?', '$58.00 before refunds.'), ('Average Order Value', 'AOV is $58.00.'),
                         ('What is your customer churn rate?', '5.0% a month.'), ('Customer acquisition cost', '$28 per first order.'),
                         ('Monthly traffic statistics', '1.2 million sessions a month.'))
        page = next(p for p in compose(self.deal_row)['pages'] if p['key'] == 'key-metrics')
        self.assertEqual(page['title'], 'Key Operating Metrics')
        self.assertEqual(len([a for a in page['answers'] if '58' in a['answer']]), 1)

    def test_one_line_on_the_sale_shares_the_growth_page(self):
        self.make_ready()
        Question.objects.filter(interview__deal=self.deal_row, prompt='Why are you selling?').update(answer='Retirement.')
        pages = {p['key']: p for p in compose(self.deal_row)['pages']}
        self.assertNotIn('reason-for-sale-transition', pages)
        self.assertEqual(pages['growth-opportunities']['title'], 'Growth & Transition')
        self.assertIn('Retirement.', pages['growth-opportunities']['body'])

    def test_required_topics_with_a_line_each_share_a_page_too(self):
        self.make_ready()
        for start, answer in (('What products', 'Outdoor gear.'), ('Who are your customers', 'Campers and hikers.'),
                              ('How many employees', 'Two staff.')):
            Question.objects.filter(interview__deal=self.deal_row, prompt__startswith=start).update(answer=answer)
        pages = {p['key']: p for p in compose(self.deal_row)['pages']}
        self.assertNotIn('products-services', pages)
        self.assertEqual(pages['further-business-details']['title'], 'Products, Customers & Operations')

    def test_a_topic_with_enough_to_say_keeps_its_own_page_and_one_thin_topic_joins_the_page_before_it(self):
        self.make_ready()
        long_answer = ' '.join(['Two domestic suppliers ship within five days under annual contracts.'] * 8)
        self.add_answers(('Who are your main suppliers?', long_answer), ('Do you own any trademarks?', 'One registered trademark.'))
        keys = [p['key'] for p in compose(self.deal_row)['pages']]
        self.assertIn('suppliers-inventory', keys)
        self.assertNotIn('intellectual-property', keys)
        page = next(p for p in compose(self.deal_row)['pages'] if p['key'] == 'suppliers-inventory')
        self.assertEqual(page['title'], 'Suppliers, Inventory & Intellectual Property')
        self.assertIn('One registered trademark.', page['body'])
        self.assertNotIn('further-business-details', keys)

    def test_drafted_sentences_read_cleanly(self):
        self.make_ready()
        pages = {p['key']: p for p in compose(self.deal_row)['pages']}
        # a drafted page shows the seller's answers only (the question is the page's topic, not text for buyers)
        self.assertTrue(pages['business-overview']['body'].startswith('• Founded in 2016 as an online store.'),
                        pages['business-overview']['body'])
        self.assertNotIn('Describe the business', pages['business-overview']['body'])
        self.assertTrue(pages['executive-summary']['body'].startswith(
            'Acme Supplies is an E-commerce business. Sells supplies online. Website: acme.test.'), pages['executive-summary']['body'])

    def test_an_unknown_business_type_and_a_pasted_call_summary_never_reach_the_summary(self):
        self.make_ready()
        Deal.objects.filter(id=self.deal_row.id).update(industry='Other', description=(
            'Meeting Purpose [To explore a sale of the shop.](https://fathom.video/share/x?timestamp=2.0) '
            'Key Takeaways - [Sells \\~40% online.](https://fathom.video/share/x?timestamp=9.0)'))
        self.deal_row.refresh_from_db()
        body = {p['key']: p for p in compose(self.deal_row)['pages']}['executive-summary']['body']
        self.assertTrue(body.startswith('To explore a sale of the shop. Sells ~40% online.'), body)
        for text in ('Other business', 'fathom.video', '](', 'Meeting Purpose', 'Key Takeaways'):
            self.assertNotIn(text, body)

    def test_the_appendix_has_every_buyer_ready_answer_by_section_and_tables_for_table_and_chart_answers(self):
        self.make_ready()
        pages = compose(self.deal_row)['pages']
        appendix = [p for p in pages if p['section'] == 'Appendix']
        self.assertEqual([p['title'] for p in appendix],
                         ['Seller Interview — About the business', 'Seller Interview — Growth', 'Seller Interview — Numbers'])
        self.assertTrue(all(p['layout'] == 'qa' for p in appendix))
        first = appendix[0]['blocks'][0]
        self.assertEqual((first['type'], first['source']), ('qa', 'interview'))
        self.assertEqual(first['items'][0], {'question': 'Describe the business and its history.',
                                             'answer': 'Founded in 2016 as an online store.'})
        self.assertNotIn('Thank you for your time.', json.dumps(first))  # notes are not answers
        tables = [b for b in appendix[2]['blocks'] if b['type'] == 'table']
        self.assertEqual([t['title'] for t in tables], ['Sales by channel', 'Revenue by year'])
        self.assertEqual(tables[0]['columns'], ['Channel', 'Share'])
        self.assertEqual(tables[0]['rows'], [['Amazon', '60%'], ['Shopify', '40%']])
        self.assertNotIn('AI GUESS', json.dumps(appendix))
        for page in pages:  # every drafted page is a valid stored page
            self.assertEqual(clean_page(page, 1)['title'], page['title'])


class BrandTextTest(OutlineTestBase):
    def brand(self, **rules):
        org = Organization.objects.get(slug='website-closers')
        org.writing_rules = {**(org.writing_rules or {}), **rules}
        org.save()

    def test_the_notice_and_about_us_come_from_the_brand(self):
        self.brand(cimNotice='This memorandum is confidential and for evaluation only. ' + 'Buyers rely on their own advisers. ' * 5,
                   cimAbout='We are a business brokerage for online companies.')
        self.make_ready()
        self.draft()
        texts = [slide_text(s) for s in deck_of(1).slides]
        notice = next(i for i, t in enumerate(texts) if 'Important Notice' in t)
        self.assertEqual(notice, 1)  # right after the cover
        self.assertIn('This memorandum is confidential and for evaluation only.', texts[notice])
        about = next(i for i, t in enumerate(texts) if 'We are a business brokerage for online companies.' in t)
        appendix = next(i for i, t in enumerate(texts) if 'Seller Interview —' in t and 'APPENDIX' in t.upper())
        self.assertLess(about, appendix)  # About Us comes before the appendix
        self.assertFalse([f for f in self.client.get(self.url).json()['deal']['cim']['findings'] if 'The brand' in f['message']])

    def test_missing_brand_text_gets_the_standard_notice_and_a_major_finding_for_about_us(self):
        self.brand(cimNotice='', cimAbout='')
        self.make_ready()
        cim = self.draft()
        texts = '\n'.join(slide_text(s) for s in deck_of(1).slides)
        self.assertIn('Important Notice', texts)  # every CIM carries a confidentiality notice, in the brand's name (D88)
        self.assertIn('prepared by Website Closers', texts)
        found = {f['severity']: f for f in cim['findings'] if 'The brand' in f['message']}
        self.assertEqual(set(found), {'minor', 'major'}, cim['findings'])
        self.assertIn('About Us', found['major']['message'])
        self.assertEqual(self.send('post', f'{self.url}/cim/approve').status_code, 409)
        waived = self.send('post', f"{self.url}/cim/findings/{found['major']['_id']}/waive",
                           {'reason': 'The owner is writing the brand text this week.'})
        self.assertEqual(waived.status_code, 200, waived.content)


class SlidesTest(OutlineTestBase):
    def test_cover_contents_and_each_page_on_its_own_slide(self):
        self.make_ready()
        cim = self.draft()
        deck = deck_of(1)
        texts = [slide_text(s) for s in deck.slides]
        self.assertIn('Acme Supplies', texts[0])  # the real company name on the cover
        self.assertIn('CONFIDENTIAL INFORMATION MEMORANDUM', texts[0])
        contents = next(i for i, t in enumerate(texts) if t.strip().startswith('CONTENTS'))
        for section in SECTIONS:
            self.assertIn(section, texts[contents])
        # every page's slide shows its topic, and no slide is spent on a divider
        for page in cim['pages']:  # the appendix runs on across its slides under one title, a heading per interview section
            self.assertIn(page['title'].removeprefix('Seller Interview — ').lower(), texts[page['slide']].lower())
        stored = CimVersion.objects.get(number=1).pages
        self.assertTrue(all(p['render_file_id'] for p in stored))

    def test_tables_charts_and_key_figures_are_native(self):
        self.make_ready()
        cim = self.draft()
        deck = deck_of(1)
        page = {p['key']: p for p in cim['pages']}
        summary = deck.slides[page['financial-summary']['slide']]
        charts = [s for s in summary.shapes if s.has_chart]
        self.assertEqual([c.chart.chart_type for c in charts], [XL_CHART_TYPE.COLUMN_CLUSTERED, XL_CHART_TYPE.COLUMN_STACKED])  # revenue; what each dollar went to
        self.assertEqual(list(charts[0].chart.plots[0].categories), ['2024', '2025'])
        self.assertEqual(charts[0].chart.plots[0].series[0].values[-1], 1200000)
        self.assertIn('$350K', slide_text(summary))  # SDE, in the strip under the columns
        pnl = deck.slides[page['profit-and-loss']['slide']]
        tables = [s for s in pnl.shapes if s.has_table]
        self.assertEqual(len(tables), 1)
        self.assertEqual(tables[0].table.cell(0, 1).text, '2024')
        self.assertIn('$1,200,000', slide_text(pnl))

    def test_a_long_table_continues_on_a_second_slide_with_its_header(self):
        self.make_ready()
        rows = [[f'Item {n}', f'${n},000'] for n in range(1, 25)]
        pages = [{'key': 'inventory', 'title': 'Inventory', 'layout': 'table', 'body': 'Stock on hand.',
                  'blocks': [{'type': 'table', 'columns': ['Item', 'Value'], 'rows': rows}]},
                 {'key': 'next', 'title': 'Next page', 'body': 'After the table.'}]
        cim = self.save_pages(pages).json()['deal']['cim']
        deck = deck_of(1)
        first, second = deck.slides[cim['pages'][0]['slide']], deck.slides[cim['pages'][0]['slide'] + 1]
        self.assertEqual(cim['pages'][1]['slide'], cim['pages'][0]['slide'] + 2)
        shown = []
        for slide in (first, second):
            table = next(s for s in slide.shapes if s.has_table).table
            self.assertEqual(table.cell(0, 0).text, 'Item')  # the header repeats
            shown += [table.cell(r, 0).text for r in range(1, len(table.rows))]
        self.assertEqual(shown, [r[0] for r in rows])
        self.assertIn('continued', slide_text(second))

    def test_the_appendix_shows_questions_answers_and_table_answers(self):
        self.make_ready()
        cim = self.draft()
        deck = deck_of(1)
        page = next(p for p in cim['pages'] if p['title'] == 'Seller Interview — About the business')
        text = slide_text(deck.slides[page['slide']])
        self.assertIn('What products do you sell?', text)
        self.assertIn('Outdoor gear and camping supplies.', text)
        numbers = next(p for p in cim['pages'] if p['title'] == 'Seller Interview — Numbers')
        tables = [s for slide in list(deck.slides)[numbers['slide']:] for s in slide.shapes if s.has_table][:2]
        self.assertEqual(tables[0].table.cell(1, 0).text, 'Amazon')

    def test_small_appendix_tables_share_a_slide_with_the_answers(self):
        self.make_ready()
        interview = Interview.objects.get(id=self.deal['interview']['_id'])
        Question.objects.create(interview=interview, section_title='Numbers', section_position=2, position=60,
                                prompt='Any seasonality?', answer='Sales peak in spring.', answer_state='confirmed',
                                confirmed_at=timezone.now())
        cim = self.draft()
        deck = deck_of(1)
        numbers = next(p for p in cim['pages'] if p['title'] == 'Seller Interview — Numbers')
        slide = deck.slides[numbers['slide']]
        self.assertEqual(len([s for s in slide.shapes if s.has_table]), 2)  # both small tables on the section's slide
        self.assertIn('Sales peak in spring.', slide_text(slide))  # and the answer after them
        self.assertEqual(len(deck.slides), numbers['slide'] + 1)  # no continuation slides

    def test_a_long_appendix_table_still_continues_with_its_header(self):
        self.make_ready()
        rows = [[f'Item {n}', f'{n}'] for n in range(1, 41)]
        pages = [{'key': 'qa-stock', 'title': 'Seller Interview — Stock', 'layout': 'qa', 'section': 'Appendix', 'body': '',
                  'blocks': [{'type': 'qa', 'items': [{'question': 'Where is stock kept?', 'answer': 'In Ohio.'}]},
                             {'type': 'table', 'title': 'Stock list', 'columns': ['Item', 'Units'], 'rows': rows}]}]
        response = self.save_pages(pages)
        self.assertEqual(response.status_code, 200, response.content)
        start = response.json()['deal']['cim']['pages'][0]['slide']
        shown = []
        for slide in list(deck_of(1).slides)[start:]:
            for shape in slide.shapes:
                if shape.has_table:
                    self.assertEqual(shape.table.cell(0, 0).text, 'Item')  # the header repeats
                    shown += [shape.table.cell(r, 0).text for r in range(1, len(shape.table.rows))]
        self.assertEqual(shown, [r[0] for r in rows])

    def test_headings_and_text_use_the_brand_font(self):
        self.make_ready()
        cim = self.draft()
        slide = deck_of(1).slides[cim['pages'][2]['slide']]
        fonts = {run.font.name for shape in slide.shapes if shape.has_text_frame
                 for paragraph in shape.text_frame.paragraphs for run in paragraph.runs}
        self.assertEqual(fonts, {'Calibri'})

    def test_the_server_has_metric_compatible_fonts(self):
        dockerfile = (Path(settings.BASE_DIR).parent / 'Dockerfile').read_text(encoding='utf-8')
        self.assertIn('fonts-crosextra-carlito', dockerfile)
        self.assertIn('fonts-crosextra-caladea', dockerfile)
        self.assertIn('fonts-liberation', dockerfile)


class PicturePlacementTest(OutlineTestBase):
    def upload_image(self, name, size):
        upload = SimpleUploadedFile(name, jpeg_bytes(size), content_type='image/jpeg')
        response = self.client.post(f'{self.url}/files', {'file': upload, 'category': 'image'}, **self.csrf())
        self.assertEqual(response.status_code, 201, response.content)
        return next(f for f in response.json()['deal']['files'] if f['name'] == name)

    def place(self, image, use):
        return self.send('patch', f"{self.url}/files/{image['_id']}/image", {'use': use, 'source': 'company_supplied'})

    def test_a_picture_follows_its_page_when_pages_move(self):
        self.make_ready()
        cim = self.draft()
        keys = [p['key'] for p in cim['pages']]
        number = keys.index('products-services') + 1
        photo = self.upload_image('team.jpg', (1200, 1400))
        placed = self.place(photo, f'page:{number}')
        self.assertEqual(placed.status_code, 200, placed.content)
        self.assertEqual(StoredFile.objects.get(id=photo['_id']).cim_use, 'key:products-services')
        moved = [p for p in cim['pages'] if p['key'] != 'business-overview']  # a page before it is removed
        with fake_renders():
            again = self.send('patch', f'{self.url}/cim', {'pages': moved}).json()['deal']['cim']
        slide = next(p['slide'] for p in again['pages'] if p['key'] == 'products-services')
        version = CimVersion.objects.get(number=again['number'])
        deck = Presentation(io.BytesIO(file_path(version.pptx_file).read_bytes()))
        self.assertEqual(len([s for s in deck.slides[slide].shapes if s.shape_type == 13]), 1)

    def test_pictures_go_on_text_pages_only(self):
        self.make_ready()
        cim = self.draft()
        number = [p['key'] for p in cim['pages']].index('profit-and-loss') + 1
        photo = self.upload_image('team.jpg', (1200, 1400))
        refused = self.place(photo, f'page:{number}')
        self.assertEqual(refused.status_code, 400)
        self.assertIn('text page', refused.json()['error'])


class BrandConsoleTest(CimTestBase):
    def as_owner(self):
        User.objects.create_user('owner@example.com', password=PASSWORD, full_name='Olive Owner', is_owner=True)
        self.sign_out()
        self.sign_in('owner@example.com')

    def logo(self, data=None, name='logo.png'):
        if data is None:
            from PIL import Image

            buffer = io.BytesIO()
            Image.new('RGBA', (600, 200), (20, 40, 80, 255)).save(buffer, 'PNG')
            data = buffer.getvalue()
        return self.client.post(f'/api/admin/brands/{self.wc.id}/logo', {'file': SimpleUploadedFile(name, data)},
                                **self.csrf())

    def test_the_owner_sets_the_notice_and_about_us_text(self):
        self.as_owner()
        response = self.send('patch', f'/api/admin/brands/{self.wc.id}',
                             {'cimNotice': '  Confidential.\n\nFor evaluation only.  ', 'cimAbout': 'A brokerage.'})
        self.assertEqual(response.status_code, 200, response.content)
        brand = response.json()['brand']
        self.assertEqual((brand['cimNotice'], brand['cimAbout']), ('Confidential.\n\nFor evaluation only.', 'A brokerage.'))
        self.wc.refresh_from_db()
        self.assertEqual(self.wc.writing_rules['cimAbout'], 'A brokerage.')

    def test_an_administrators_brand_text_waits_for_the_owner(self):
        self.sign_out()
        self.sign_in('admin@example.com')
        response = self.send('patch', f'/api/admin/brands/{self.wc.id}', {'cimNotice': 'Changed by an admin.'})
        self.assertEqual(response.status_code, 200, response.content)
        self.wc.refresh_from_db()
        self.assertNotEqual(self.wc.writing_rules.get('cimNotice'), 'Changed by an admin.')
        self.assertIn('cimNotice', response.json()['brand']['pendingChanges']['changes'])

    def test_the_owner_uploads_a_logo_and_it_reaches_the_cover(self):
        self.as_owner()
        response = self.logo()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()['brand']['hasLogo'])
        self.wc.refresh_from_db()
        self.assertTrue(self.wc.logo_key.startswith(f'brands/{self.wc.id}/logo'))
        shown = self.client.get(f'/api/admin/brands/{self.wc.id}/logo')
        self.assertEqual((shown.status_code, shown['Content-Type'], shown['X-Content-Type-Options']), (200, 'image/png', 'nosniff'))
        self.assertEqual(self.logo(b'not a picture', 'logo.png').status_code, 400)
        # the broker's next CIM shows it on the cover
        self.sign_out()
        self.sign_in()
        self.make_ready()
        self.save_pages()
        cover = deck_of(1).slides[0]
        self.assertEqual(len([s for s in cover.shapes if s.shape_type == 13]), 1)
        self.sign_out()
        self.sign_in('owner@example.com')
        removed = self.client.delete(f'/api/admin/brands/{self.wc.id}/logo', **self.csrf())
        self.assertEqual(removed.status_code, 200, removed.content)
        self.assertFalse(removed.json()['brand']['hasLogo'])

    def test_only_the_owner_changes_the_logo(self):
        self.sign_out()
        self.sign_in('admin@example.com')
        self.assertEqual(self.logo().status_code, 403)
