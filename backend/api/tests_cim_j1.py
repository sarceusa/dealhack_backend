"""Renderer j1 (D90): the drawing primitives, the exhibits, and whole decks made by the generator from page text and exhibits, for
fictional companies of several kinds. Everything on a page is native and editable, a page is laid out for what it says, and
nothing is lost or shrunk below a readable size."""
import io
from types import SimpleNamespace

from django.test import SimpleTestCase, override_settings
from PIL import Image
from pptx import Presentation
from pptx.oxml.ns import qn
from pptx.util import Inches

from collateral import compositions, datasets, deck, exhibits, measure, planner
from collateral.branding import palette_from_logo, standard_notice
from collateral.drawing import FOOTER, NOTE, draw, height_of, para, picture_box, picture_dpi, run, shade, tokens
from collateral.modules import to_text
from collateral.pptx_builder import DEFAULT_THEME, build_pptx, contrast, finish_theme, layout_findings, slide_map, theme_for
from collateral.writer import LIMITS, MAX_TABLE_ROWS, PAGE_TABLES, WORDS_PER_CARD, WORDS_PER_CELL

THEME = tokens(finish_theme(DEFAULT_THEME))


def drawn(elements):
    """The slide's shapes after a round trip through a file."""
    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(13.333), Inches(7.5)
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    for element in elements:
        draw(slide, element, THEME)
    out = io.BytesIO()
    deck.save(out)
    return list(Presentation(io.BytesIO(out.getvalue())).slides[0].shapes)


class PrimitiveTest(SimpleTestCase):
    def test_lighter_steps_of_the_brand_colour_stay_a_colour(self):
        light = shade('142B4C', 0.44)
        red, _green, blue = (int(light[i:i + 2], 16) for i in (0, 2, 4))
        self.assertGreater(blue - red, 60)  # mixing with white alone gave a grey
        self.assertGreaterEqual(contrast(THEME['p1'], THEME['paper']), 7)

    def test_a_two_line_title_is_balanced(self):
        title = 'A $96M breakfast brand that earns two-thirds of its gross profit from customers it sells to directly'
        width, lines = compositions.title_box(title)
        self.assertEqual(lines, 2)
        self.assertLess(width, compositions.WIDE * 0.75)
        self.assertEqual(measure.line_count(title, width, compositions.TITLE_SIZE, True), 2)

    def test_a_balanced_title_keeps_room_to_spare(self):
        # D103: balanced to the exact limit, a renderer a little wider than the measure pushed a word onto a third line.
        for title in ('Oats Overnight encourages subscriptions with first-order perks and subscriber discounts',
                      'Oats Overnight offers a convenient, high-protein breakfast in a range of flavors',
                      'A $96M breakfast brand that earns two-thirds of its gross profit from customers it sells to directly'):
            with self.subTest(title=title):
                width, lines = compositions.title_box(title, logo=True)
                self.assertEqual(lines, 2)
                self.assertEqual(measure.line_count(title, (width - 0.12) * 0.96, compositions.TITLE_SIZE, True), 2)

    def test_three_short_columns_take_larger_type(self):
        # D103: three one-line points no longer sit in 15 pt type at the top of an empty page.
        page = {'topic': 'Business overview', 'title': 'Oats Overnight reaches breakfast shoppers online and in retail',
                'points': [{'title': 'High-Protein Breakfast', 'text': 'Convenient overnight oatmeal in varied flavors.'},
                           {'title': 'Brand Recognition', 'text': 'Established breakfast brand.'},
                           {'title': 'Recurring Revenue', 'text': 'Direct subscriptions and repeat purchases.'}]}
        cells = [e for e in compositions.columns(page) if e['role'] == 'words' and e['name'].startswith('column ')]
        self.assertEqual(len(cells), 3)
        self.assertTrue(all(c['paras'][-1]['runs'][0]['size'] > 15 for c in cells), [c['paras'][-1]['runs'][0]['size'] for c in cells])

    def test_a_few_short_rows_spread_over_the_page(self):
        items = [{'title': 'Overnight Oatmeal Range', 'text': 'The product range centers on overnight oatmeal.'},
                 {'title': 'Online and Retail', 'text': 'Sold online, on Amazon and in retail.'}]
        found = [e for e in compositions._flow_rows('point', items, 0.55, 1.62, 12.2, 5.0, title_w=3.6) if e['name'] in ('point 1', 'point 2')]
        self.assertGreater(max(e['y'] + e['h'] for e in found) - 1.62, 2.5)

    def test_a_one_line_title_gives_its_room_to_the_page(self):
        self.assertLess(compositions.top_of({'title': 'Revenue reached $96.0M'}), compositions.TOP)

    def test_text_height_counts_wrapped_lines(self):
        text = [para(run('one two three four five six seven eight nine ten', 11))]
        self.assertGreater(height_of(text, 1.2), height_of(text, 6) * 2.5)


class ExhibitTest(SimpleTestCase):
    def test_columns_are_a_native_chart_and_their_strip_lines_up(self):
        elements = exhibits.columns_with_strip('record', 1, 1, 7, 4, ['FY2024', 'FY2025'], [54.0, 72.0], '"$"0.0"M"',
                                               [('SDE margin', ['10%', '13%'], True)], marker=(0, 1, '+33.3%'))
        shapes = drawn(elements)
        chart = next(s for s in shapes if s.has_chart).chart
        self.assertEqual(list(chart.plots[0].series[0].values), [54.0, 72.0])
        period = next(e for e in elements if e['name'] == 'record period 1')
        figure = next(e for e in elements if e['name'] == 'record strip 1.1')
        self.assertEqual((period['x'], period['w']), (figure['x'], figure['w']))
        self.assertFalse(any(s.shape_type == 13 for s in shapes))  # no pictures of charts

    def test_figures_on_a_chart_come_from_its_data_and_never_wrap(self):
        shapes = drawn(exhibits.ranked_bars('mix', 1, 1, 4, 2, [('A', 16, 'p1'), ('B', 9, 'p2')]))
        chart = next(s for s in shapes if s.has_chart).chart
        labels = list(chart._chartSpace.iter(qn('c:dLbl')))
        self.assertEqual(len(labels), 2)
        self.assertFalse([1 for label in labels if label.find(qn('c:tx')) is not None])  # a typed-over label would not follow an edit
        self.assertTrue(all(body.get('wrap') == 'none' for label in labels for body in label.iter(qn('a:bodyPr'))))

    def test_a_range_starts_at_its_low_value(self):
        shapes = drawn(exhibits.range_bars('cycle', 1, 1, 5, 2, [('Lead time', 28, 56, 'p3', '28–56')], 'days', 90))
        plot = next(s for s in shapes if s.has_chart).chart.plots[0]
        self.assertEqual([list(s.values) for s in plot.series], [[28.0], [28.0]])

    def test_sites_are_drawn_to_one_scale(self):
        sites = [e for e in exhibits.footprint('sites', 0, 0, 6, 1, [(300, '300', 'One', 'p1'), (100, '100', 'Two', 'p2')]) if e['role'] == 'shape']
        self.assertAlmostEqual(sites[0]['w'] / sites[1]['w'], 3, places=1)

    def test_a_table_takes_the_largest_type_that_fits_and_says_when_none_does(self):
        columns, rows = [{'label': 'A', 'w': 1}, {'label': 'B', 'w': 3}], [['Name', 'words ' * 12]] * 4
        self.assertEqual(exhibits.table('t', 0, 0, 8, 4, columns, rows)['over'], 0)
        self.assertGreater(exhibits.table('t', 0, 0, 3, 0.8, columns, rows)['over'], 0)

    def test_a_total_has_a_rule_above_it(self):
        grid = exhibits.table('t', 0.5, 0.5, 6, 2, [{'label': 'A', 'w': 1}], [['One'], ['Total']], strong=[1])
        table = next(s for s in drawn([grid]) if s.has_table).table
        line = table.cell(1, 0)._tc.tcPr.find(qn('a:lnB'))
        self.assertEqual(line.find('.//' + qn('a:srgbClr')).get('val'), THEME['p1'])


class WaterfallTest(SimpleTestCase):
    def test_a_bridge_from_a_loss_to_a_profit_crosses_zero_correctly(self):
        steps = [{'label': 'Net income', 'value': -50, 'total': True}, {'label': 'Taxes', 'value': 80}, {'label': 'Refund', 'value': -20}, {'label': 'SDE', 'value': 10, 'total': True}]
        parts = [p[:3] for p in exhibits.waterfall_parts(steps)]
        self.assertEqual(parts, [(0.0, 0, -50), (0.0, 30, -50), (10.0, 20, 0), (0.0, 10, 0)])
        elements = exhibits.waterfall('bridge', 1, 1, 8, 4, steps, '"$"0', ['–$50', '+$80', '–$20', '$10'])
        chart = next(s for s in drawn(elements) if s.has_chart).chart
        self.assertLess(chart.value_axis.minimum_scale, -50)
        zero = next(e for e in elements if e['name'] == 'bridge base')['y']
        self.assertGreater(next(e for e in elements if e['name'] == 'bridge value 1')['y'], zero)  # a loss has its figure under it

    def test_powerpoint_never_draws_a_loss_as_an_empty_box(self):
        elements = exhibits.waterfall('bridge', 1, 1, 8, 4, [{'label': 'Net income', 'value': -50, 'total': True}, {'label': 'SDE', 'value': 10, 'total': True}], '"$"0', ['–$50', '$10'])
        chart = next(s for s in drawn(elements) if s.has_chart).chart
        points = [p for s in chart.plots[0].series for p in s._element.findall(qn('c:dPt')) if p.find(qn('c:spPr')) is not None]
        self.assertTrue(points)
        for point in points:
            self.assertEqual(point.find(qn('c:invertIfNegative')).get('val'), '0')
            self.assertEqual([c.tag for c in point][:2], [qn('c:idx'), qn('c:invertIfNegative')])  # the schema's order


# ---- whole decks -----------------------------------------------------------------------------------------------------------

def org(rules=None, name='Example Brokers', logo_key=''):
    return SimpleNamespace(name=name, listing_rules={}, writing_rules=rules or {}, logo_key=logo_key)


def deal(rules=None, **changes):
    known = {'company_name': 'Maple Hollow Candle Co.', 'organization': org(rules), 'code': 'EX-0001', 'is_synthetic': False, 'industry': 'E-commerce', 'website': 'maplehollow.example'}
    return SimpleNamespace(**{**known, **changes})


def picture(width=1600, height=1200, alpha=False, colour=(120, 80, 40)):
    buffer = io.BytesIO()
    Image.new('RGBA' if alpha else 'RGB', (width, height), (*colour, 255) if alpha else colour).save(buffer, 'PNG')
    return {'data': buffer.getvalue(), 'size': (width, height), 'alpha': alpha, 'focus': None, 'caption': ''}


BRAND = {'name': 'Example Brokers', 'notice': standard_notice('Example Brokers'), 'about': 'Example Brokers advises owners on the sale of their companies.',
         'logo': picture(400, 120)['data'], 'logoSize': (400, 120),
         'contact': {'name': 'Ann Lee', 'title': 'Managing Broker', 'email': 'ann@example.test', 'phone': '555-0100'}}


def page(key, title, lede, modules, *blocks, section='Company Overview', **extra):
    return {'key': key, 'title': title, 'section': section, 'layout': 'text', 'template': 'grid', 'headline': '', 'lede': lede, 'body': to_text(modules), 'blocks': list(blocks), **extra}


def cards(*pairs):
    return [{'title': a, 'text': b} for a, b in pairs]


PERIODS = ['2024', '2025']


def money_chart(*series, title='Revenue and profit'):
    return {'type': 'chart', 'source': 'financials', 'chartType': 'column', 'format': 'money', 'currency': 'USD', 'title': title, 'categories': PERIODS,
            'series': [{'name': n, 'values': list(v)} for n, v in series]}


SUMMARY = {'key': 'financial-summary', 'title': 'Financial Summary', 'section': 'Financial Overview', 'layout': 'kpis', 'lede': 'Revenue grew 25.0% in 2025', 'body': '',
           'footnote': "Figures in USD. Source: the company's financial statements; not audited.",
           'blocks': [{'type': 'kpis', 'source': 'financials', 'items': [{'label': 'Revenue', 'value': '$1.0M', 'note': '2025'}, {'label': 'SDE', 'value': '$240K', 'note': '2025'}]},
                      money_chart(('Revenue', (800000, 1000000)), ('Gross profit', (400000, 520000)), ('SDE', (160000, 240000)))]}
RECORD = {'periods': PERIODS, 'currency': 'USD', 'revenue': [800000, 1000000], 'grossProfit': [400000, 520000], 'sde': [160000, 240000], 'ebitda': [None, None],
          'sdeLabel': 'SDE', 'ebitdaLabel': 'EBITDA'}
CHANNELS = datasets.block('channels', 'Revenue and gross profit by channel', {'period': '2025', 'rows': [
    {'name': 'Own store', 'share': 60, 'margin': 60, 'revenue': 600000, 'profit': 360000, 'profitShare': 69.2},
    {'name': 'Gift shops', 'share': 40, 'margin': 40, 'revenue': 400000, 'profit': 160000, 'profitShare': 30.8}]})
MIX = datasets.block('mix', 'Share of sales by product', {'unit': '% of sales', 'items': [{'label': 'Cedar', 'value': 18}, {'label': 'Lavender', 'value': 14}, {'label': 'Other scents', 'value': 68}]})
SITES = datasets.block('sites', 'Sites', {'items': [{'place': 'Burlington, Vermont', 'area': 6000, 'state': 'VT'}, {'place': 'Reno, Nevada', 'area': 2000, 'state': 'NV'}]})
CAPACITY = datasets.block('capacity', 'Production capacity', {'used': 55})
SUPPLIER = datasets.block('supplier', 'Largest supplier', {'share': 30})
CYCLE = datasets.block('cycle', 'Time in the supply chain', {'items': [{'label': 'Wax lead time', 'low': 10, 'high': 20}, {'label': 'Supplier payment terms', 'low': 0, 'high': 30},
                                                                       {'label': 'Stock on hand', 'low': 0, 'high': 60}]})
MARKET = datasets.block('market', 'Candle sales by brand', {'basis': 'Example Research, year to June 2030, US retail', 'rows': [
    {'name': 'Category', 'sales': 900e6, 'share': 100, 'change': -3}, {'name': 'Big Wick', 'sales': 400e6, 'share': 44, 'change': -8}, {'name': 'Glow', 'sales': 60e6, 'share': 7, 'change': 6}]},
    'Example Research.')
ROADMAP = {'columns': list(PAGE_TABLES['growth-opportunities']), 'rows': [
    ['Add a second shift', 'Orders exceed one shift in the fourth quarter', 'Two more pourers', 'Hiring in the summer', 'Now to next'],
    ['Win more gift shops', 'Forty shops have asked for stock', 'Weekly pallet deliveries', 'The second shift', 'Next'],
    ['Grow store subscriptions', 'Repeat buyers place 54% of orders', 'A refill box to pack', '', 'Now']]}
CANDLES = [
    page('executive-summary', 'Executive Summary', 'A candle maker whose repeat buyers bring in over half of its orders', {'cards': cards(
        ('Buyers come back', 'Repeat buyers place 54% of orders, most within four months of the last one.'),
        ('It pours its own candles', 'One workshop makes the whole range, so new scents reach the store in three weeks.'),
        ('There is room to grow', 'The workshop runs one shift, and 40 gift shops have asked for stock.'))}, section='Executive Summary'),
    page('investment-highlights', 'Investment Highlights', 'Its own store earns most of the profit', {'cards': cards(
        ('Its own channel leads', 'The website brings 60% of sales at a higher gross margin than gift shops.'),
        ('Earnings grew faster than sales', 'SDE rose by half in a year while revenue grew by a quarter.'),
        ('Open production capacity', 'The workshop runs one shift and uses 55% of capacity.'), ('Loyal buyers', 'Repeat buyers place 54% of orders.'),
        ('Own recipes', 'Thirty scents were developed in the workshop.'))}, section='Executive Summary'),
    SUMMARY,
    page('business-overview', 'Business Overview', 'Maple Hollow pours, packs and sells its own range', {'cards': cards(
        ('Made in-house', 'The company designs, pours and packs every candle in its own workshop.'), ('Two channels', 'It sells through its own store and to gift shops.'),
        ('A small team', 'Six people run the workshop and the store.'))}, CHANNELS),
    page('products-services', 'Products & Services', 'No single scent carries the range', {'cards': cards(
        ('Thirty scents', 'Soy candles in four sizes with a burn time of 45 hours.'), ('Rated 4.8 out of 5', 'Across 2,100 reviews on the company store.'))}, MIX),
    page('industry-market', 'Industry & Market', 'Small makers are gaining on the large ones', {'cards': cards(('Why it matters', 'Smaller brands gained sales while the category shrank.'))}, MARKET),
    page('operations-team', 'Operations & Team', 'Two sites with nearly half of capacity open', {'cards': cards(
        ('The workshop', 'Pouring, curing and packing happen in Burlington.'), ('The western store room', 'Reno ships orders for the west coast.'))}, SITES, CAPACITY),
    page('suppliers-inventory', 'Suppliers & Inventory', 'Wax arrives long before stock runs out', {}, SUPPLIER, CYCLE),
    page('growth-opportunities', 'Growth Opportunities', 'Fill a second shift, then add shops',
         {'table': ROADMAP, 'takeaway': {'label': 'Order', 'text': 'Subscriptions need no new equipment, so they can start first.'}}, section='Growth & Transition'),
    page('reason-for-sale-transition', 'Reason for Sale & Transition', 'The founder will stay for a year',
         {'cards': cards(('Reason', 'The founder is moving abroad.'), ('Transition', 'She will train a new owner for twelve months.'))}, section='Growth & Transition'),
    {'key': 'qa-1', 'title': 'Seller Interview — General', 'section': 'Appendix', 'layout': 'qa', 'body': '', 'blocks': [{'type': 'qa', 'source': 'interview', 'items': [
        {'question': 'Why are you selling?', 'answer': 'I am moving abroad.'}]}]}]


def built(pages=None, pictures=None, rules=None, brand=BRAND, **changes):
    company = deal(rules, **changes)
    return build_pptx(company, pages or CANDLES, {'deck': pictures or {}}, theme_for(company.organization), brand)


def number_of(key):
    return next(i for i, p in enumerate(CANDLES, start=1) if p.get('key') == key)


def design_of(plan, key):
    return [s['design'] for s in plan if s.get('page') == number_of(key)]


def said(slide):
    return ' '.join(e['text'] for e in slide['elements'] if e.get('text'))


class GeneratorTest(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.data, cls.plan = built()
        cls.slides = list(Presentation(io.BytesIO(cls.data)).slides)

    def test_each_page_gets_the_design_its_content_calls_for(self):
        self.assertEqual([s['kind'] for s in self.plan[:3]], ['cover', 'notice', 'contents'])
        self.assertEqual(design_of(self.plan, 'executive-summary'), ['executive'])
        self.assertEqual(design_of(self.plan, 'investment-highlights'), ['highlights'])
        self.assertEqual(design_of(self.plan, 'financial-summary'), ['performance'])
        self.assertIn('model', design_of(self.plan, 'business-overview'))
        self.assertEqual(design_of(self.plan, 'products-services'), ['portfolio'])
        self.assertIn('market', design_of(self.plan, 'industry-market'))
        self.assertIn('operations', design_of(self.plan, 'operations-team'))
        self.assertEqual(design_of(self.plan, 'growth-opportunities'), ['roadmap'])

    def test_nothing_overflows_overlaps_or_repeats(self):
        self.assertEqual(layout_findings(self.plan), [])
        self.assertEqual(deck.deck_findings(self.plan), [])

    def test_everything_is_native_and_no_picture_stands_for_a_chart(self):
        shapes = [s for slide in self.slides for s in slide.shapes]
        self.assertGreaterEqual(sum(1 for s in shapes if s.has_chart), 6)
        self.assertGreaterEqual(sum(1 for s in shapes if s.has_table), 3)
        self.assertTrue(all('mark' in s.name for s in shapes if s.shape_type == 13), {s.name for s in shapes if s.shape_type == 13})  # only the brokerage's logo
        for shape in shapes:
            if shape.has_chart:
                self.assertTrue(shape.chart.part.chart_workbook.xlsx_part.blob)  # PowerPoint's "Edit data" opens

    def test_text_stays_readable(self):
        for slide in self.plan:
            for e in slide['elements']:
                for line in e.get('paras') or []:
                    for r in line['runs']:
                        if r['text'].strip():
                            least = FOOTER if e['name'].startswith('footer') or e['name'] == 'page number' or slide['kind'] == 'cover' else NOTE
                            self.assertGreaterEqual(r['size'], least, (slide['design'], e['name'], r['text'][:40]))

    def test_the_takeaway_line_is_the_title_and_the_topic_stands_over_it(self):
        slide = next(s for s in self.plan if s['design'] == 'portfolio')
        self.assertEqual(slide['title'], 'No single scent carries the range')
        self.assertIn('PRODUCTS & SERVICES', said(slide).upper())

    def test_the_contents_the_footer_and_the_page_map_agree(self):
        self.assertEqual(sorted(slide_map(self.plan)), list(range(1, len(CANDLES) + 1)))
        text = said(self.plan[2])
        for section in ('Executive Summary', 'Company Overview', 'Growth & Transition', 'Appendix'):
            self.assertIn(section, text)
        for number, slide in enumerate(self.plan[1:], start=2):
            self.assertTrue(any(e['name'] == 'page number' and e['text'] == str(number) for e in slide['elements']), slide['design'])

    def test_sde_is_never_shown_as_operating_profit(self):
        text = said(next(s for s in self.plan if s['design'] == 'performance'))
        self.assertIn('Other costs, net*', text)
        self.assertIn('not reported operating costs or operating profit', text)

    def test_a_growth_step_is_worth_what_the_channels_and_the_record_say(self):
        text = said(next(s for s in self.plan if s['design'] == 'roadmap'))
        self.assertIn('+$16K', text)  # 10% more gift-shop sales at their margin: 160,000 x 10%
        self.assertIn('+$36K', text)  # the same for the store
        self.assertIn('an illustration, not a forecast', text)

    def test_a_market_table_names_one_basis_for_its_rows(self):
        self.assertIn('Example Research, year to June 2030, US retail', said(next(s for s in self.plan if s['design'] == 'market')))


class AdaptTest(SimpleTestCase):
    """The same generator for other companies, brands, pictures and amounts of information."""

    def test_pictures_lead_the_cover_and_the_products_and_the_logo_heads_the_pages(self):
        products = number_of('products-services')
        data, plan = built(pictures={'cover': picture(1400, 620, alpha=True), 'logo': picture(1000, 1000), 'pages': {products: [picture(2000, 1335)]}})
        self.assertEqual(layout_findings(plan), [])

        def placed(slide):
            return {e['picture'] for e in slide['elements'] if e['role'] == 'photo'}
        self.assertIn('cover', placed(plan[0]))
        self.assertIn(f'page-{products}-1', placed(next(s for s in plan if s['design'] == 'portfolio')))
        self.assertTrue(all('logo' in placed(s) for s in plan if s['design'] in ('market', 'performance')))
        for slide in Presentation(io.BytesIO(data)).slides:  # never stretched
            for shape in slide.shapes:
                if shape.shape_type == 13:
                    shown = (shape.image.size[0] * (1 - shape.crop_left - shape.crop_right), shape.image.size[1] * (1 - shape.crop_top - shape.crop_bottom))
                    self.assertAlmostEqual((shape.width / shape.height) / (shown[0] / shown[1]), 1, delta=0.03)

    def test_a_small_picture_is_reported_and_never_blown_up_quietly(self):
        products = number_of('products-services')
        _data, plan = built(pictures={'pages': {products: [picture(300, 200)]}})
        self.assertTrue(any('too small to print sharply' in message for number, message in layout_findings(plan) if number == products))

    def test_each_brokerage_has_its_own_colours_and_names_no_other(self):
        brands = {'North Brokers': ('142B4C', 'C8A24A'), 'Harbor Deals': ('015076', '5A9CBC'), 'Oak Advisors': ('272622', 'D6602E')}
        for name, (primary, accent) in brands.items():
            theme = {'cimTheme': {'primary': f'#{primary}', 'accent': f'#{accent}'}}
            company = deal(organization=org(theme, name))
            data, plan = build_pptx(company, CANDLES, {}, theme_for(company.organization), {**BRAND, 'name': name, 'notice': standard_notice(name), 'about': f'{name} advises owners.'})
            self.assertEqual(layout_findings(plan), [], name)
            xml = ' '.join(shape._element.xml for slide in Presentation(io.BytesIO(data)).slides for shape in slide.shapes)
            self.assertIn(primary, xml)
            text = ' '.join(said(s) for s in plan)
            for other, (its_primary, its_accent) in brands.items():
                if other != name:
                    self.assertNotIn(its_primary, xml)
                    self.assertNotIn(its_accent, xml)
                    self.assertNotIn(other, text)

    def test_accents_used_as_text_read_on_the_page(self):
        for accent in ('#C8A24A', '#5A9CBC', '#D6602E', '#FFE200'):
            t = tokens(theme_for(org({'cimTheme': {'primary': '#1B2A41', 'accent': accent}})))
            self.assertGreaterEqual(contrast(t['accentText'], t['paper']), 4.5, accent)

    def test_a_company_with_almost_no_information_still_gets_clean_pages(self):
        pages = [page('executive-summary', 'Executive Summary', 'A plumbing company in Ohio', {'paragraphs': ['Two brothers have run the company since 1998.']}, section='Executive Summary'),
                 page('business-overview', 'Business Overview', '', {'paragraphs': ['The company serves homes and small offices.']})]
        _data, plan = built(pages, company_name='Reed Plumbing', website='', industry='')
        self.assertEqual(layout_findings(plan), [])
        self.assertFalse([e for s in plan for e in s['elements'] if e['role'] in ('graph', 'grid') and s['kind'] == 'content'])  # nothing is made up to fill a page

    def test_a_loss_is_said_and_drawn(self):
        loss = {**SUMMARY, 'lede': 'Revenue declined 10.0% in 2025; SDE was negative in 2025',
                'blocks': [money_chart(('Revenue', (500000, 450000)), ('Gross profit', (200000, 150000)), ('SDE', (40000, -30000)))]}
        _data, plan = built([CANDLES[0], loss])
        self.assertEqual(layout_findings(plan), [])
        self.assertNotIn('of the revenue added', ' '.join(said(s) for s in plan))  # a ratio of a loss means nothing

    def test_a_long_page_runs_on_and_loses_no_words(self):
        text = ' '.join(f'Order number {n} was filled on time by the workshop in Burlington for a returning customer.' for n in range(80))
        _data, plan = built([{'title': 'History', 'body': text}])
        slides = [s for s in plan if s.get('page') == 1]
        self.assertGreater(len(slides), 1)
        shown = ' '.join(e['text'] for s in slides for e in s['elements'] if e['name'].startswith('column') and e.get('text'))
        self.assertEqual([w for w in shown.split() if w.isdigit()], [str(n) for n in range(80)])
        self.assertTrue(slides[1]['title'].endswith('(continued)'))
        self.assertEqual(layout_findings(plan), [])

    def test_a_long_table_runs_on_with_its_header(self):
        block = {'type': 'table', 'title': 'Orders', 'columns': ['Order', 'Value'], 'rows': [[f'Order {n}', f'${n}'] for n in range(45)]}
        _data, plan = built([{'title': 'Orders', 'body': '', 'blocks': [block]}])
        grids = [e for s in plan if s.get('page') == 1 for e in s['elements'] if e['role'] == 'grid']
        self.assertGreater(len(grids), 1)
        self.assertEqual(sum(len(g['rows']) for g in grids), 45)

    def test_an_older_growth_table_stays_a_table(self):
        old = {'columns': ['Initiative', 'Why it matters', 'What the business has today'], 'rows': [['Retail', 'Reach', 'Two chains'], ['Refills', 'Repeat', 'A mailing list']]}
        _data, plan = built([page('growth-opportunities', 'Growth', 'More shops', {'table': old})])
        self.assertEqual([s['design'] for s in plan if s.get('page') == 1], ['ledger'])

    def test_a_synthetic_deal_says_so_on_every_slide_and_a_long_name_fits(self):
        _data, plan = built(is_synthetic=True, company_name='Cedar Row Physical Therapy and Sports Rehabilitation Group of Central Ohio and Northern Kentucky')
        self.assertEqual(layout_findings(plan), [])
        for slide in plan:
            self.assertIn('synthetic demonstration', said(slide).lower(), slide['design'])

    def test_a_cover_without_a_picture_shows_the_record_and_a_plain_cover_never_a_picture(self):
        _data, plan = built()
        self.assertTrue(any(e['role'] == 'graph' for e in plan[0]['elements']))
        _data, plan = built(rules={'cimCoverStyle': 'solid'}, pictures={'cover': picture(1600, 1000)})
        self.assertFalse(any(e.get('picture') == 'cover' for e in plan[0]['elements']))

    def test_no_list_of_websites_stands_on_a_page(self):  # an exhibit names its own source (D91); the page note keeps the list
        _data, plan = built([{**CANDLES[4], 'sources_note': 'Sources: census.example'}])
        self.assertFalse(any('census.example' in said(s) for s in plan))


class BrandColourTest(SimpleTestCase):
    def logo(self, *bands):
        image = Image.new('RGB', (200, 200), 'white')
        for index, colour in enumerate(bands):
            image.paste(colour, (20, 20 + index * 50, 180, 60 + index * 50))
        buffer = io.BytesIO()
        image.save(buffer, 'PNG')
        return buffer.getvalue()

    def test_colours_come_from_the_logo_and_carry_white_text(self):
        self.assertEqual(palette_from_logo(self.logo((20, 20, 20), (214, 96, 46))), {'primary': '141414', 'accent': 'D6602E'})
        blue = palette_from_logo(self.logo((40, 150, 220)))
        self.assertGreaterEqual(contrast(blue['primary'], 'FFFFFF'), 7)
        self.assertNotEqual(blue['primary'], blue['accent'])
        self.assertEqual(palette_from_logo(self.logo((128, 128, 128))), {})
        self.assertEqual(palette_from_logo(b'not a picture'), {})

    def test_a_brand_with_its_own_colours_keeps_them(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder, override_settings(PRIVATE_MEDIA_ROOT=folder):
            (Path(folder) / 'logo.png').write_bytes(self.logo((20, 20, 20), (214, 96, 46)))
            self.assertEqual(theme_for(org(logo_key='logo.png'))['accent'], 'D6602E')
            self.assertEqual(theme_for(org({'cimTheme': {'accent': '#112233'}}, logo_key='logo.png'))['accent'], '112233')

    def test_a_dark_brand_gets_light_text(self):
        theme = theme_for(org({'cimTheme': {'background': '#141414', 'accent': '#C9A24A', 'text': '#1D2433'}}))
        self.assertTrue(theme['dark'])
        self.assertGreaterEqual(contrast(theme['text'], theme['background']), 7)


class ExhibitUpkeepTest(SimpleTestCase):
    def test_a_corrected_share_changes_what_is_worked_out_from_it(self):
        first, second = CHANNELS['data']['rows']
        edited = {**CHANNELS, 'data': {**CHANNELS['data'], 'rows': [{**first, 'share': 58}, {**second, 'share': 42}]}}
        found, problem = datasets.refresh(edited, RECORD)
        self.assertIsNone(problem)
        self.assertEqual((found['data']['rows'][0]['revenue'], found['data']['rows'][0]['profit']), (580000, 348000))

    def test_margins_that_no_longer_agree_with_the_accounts_are_shown_without_dollars_and_said(self):
        found, problem = datasets.refresh(CHANNELS, {**RECORD, 'grossProfit': [400000, 700000]})
        self.assertNotIn('profit', found['data']['rows'][0])
        self.assertEqual(found['data']['rows'][0]['margin'], 60)  # kept, so it can be corrected
        self.assertIn('do not add up to the approved gross profit for 2025', problem)

    def test_shares_must_add_up_and_a_ratio_follows_its_figures(self):
        self.assertIn('add up to 100%', datasets.check('mix', {'items': [{'label': 'A', 'value': 60}, {'label': 'B', 'value': 60}]}))
        worth = datasets.block('worth', 'Worth', {'items': [{'label': 'Lifetime value', 'value': 200}, {'label': 'Cost to acquire', 'value': 50}], 'ratio': 9})
        self.assertEqual(datasets.refresh(worth, None)[0]['data']['ratio'], 4.0)

    def test_a_deck_that_repeats_itself_is_reported(self):
        same = {'type': 'chart', 'chartType': 'column', 'title': 'Orders', 'categories': ['2024', '2025'], 'series': [{'name': 'Orders', 'values': [10, 20]}]}
        _data, plan = built([{'title': 'A', 'body': '', 'blocks': [same]}, {'title': 'B', 'body': '', 'blocks': [same]}])
        messages = ' '.join(m for _p, m in deck.deck_findings(plan))
        self.assertIn('same layout', messages)
        self.assertIn('same chart as page 1', messages)
        self.assertIn('where its figures come from', messages)


class WriterFitTest(SimpleTestCase):
    def test_the_most_the_writer_may_send_fits_every_family(self):
        """The word and item limits given to the AI are ones a design holds at a readable size."""
        def text(words):
            return ' '.join(['buyers'] * words)  # a word of average length

        chart = {'title': 'Revenue by channel (2025)', 'items': [{'label': 'Own website', 'value': 52.0}, {'label': 'Retail', 'value': 48.0}], 'unit': '%'}
        for family, limits in LIMITS.items():
            most, words = {k: v[1] for k, v in limits.items()}, WORDS_PER_CARD.get(family) or 20
            item = [{'title': 'Repeat customers across every channel', 'text': text(words)}]
            modules = {'cards': item * most.get('cards', 0), 'steps': item * most.get('steps', 0), 'timeline': [{'title': '2020', 'text': text(words)}] * most.get('timeline', 0),
                       'stats': [{'value': '$1.9M', 'label': 'Revenue', 'note': '2025'}] * most.get('stats', 0),
                       'takeaway': {'label': 'For a buyer', 'text': text(18)} if family != 'highlights' else None,
                       'chart': chart if family == 'chart' else None, 'paragraphs': [text(45)] * most.get('paragraphs', 0),
                       'table': {'columns': ['A', 'B', 'C'], 'rows': [['One', text(WORDS_PER_CELL), text(WORDS_PER_CELL)]] * MAX_TABLE_ROWS} if family == 'compare' else None}
            key = {'highlights': 'investment-highlights', 'feature': 'executive-summary'}.get(family, 'business-model')
            with self.subTest(family=family):
                self.assertIsNone(deck.fit_problem(page(key, 'Business Model', 'Repeat customers drive most of the revenue', modules), family == 'photo-cards'))

    def test_a_full_growth_table_fits(self):
        words = ' '.join(['buyers'] * WORDS_PER_CELL)
        table = {'columns': list(PAGE_TABLES['growth-opportunities']), 'rows': [['Expand grocery distribution', words, 'More pallets and fewer parcels', words, 'Now to next']] * 5}
        self.assertIsNone(deck.fit_problem(page('growth-opportunities', 'Growth', 'More shops', {'table': table, 'takeaway': {'label': 'Order', 'text': words}})))

    def test_five_initiatives_stay_in_their_lanes(self):
        rows = [[f'Introduce new range number {n}', 'Subscribers help develop new products across the range', 'Increase output from the existing production lines', 'In-house formulation', w]
                for n, w in enumerate(('Next', 'Now', 'Now to next', 'Now', 'Later'))]
        lanes = planner.roadmap_lanes({'columns': list(PAGE_TABLES['growth-opportunities']), 'rows': rows})
        elements = compositions.roadmap({'topic': 'Growth', 'title': 'Two lines of title that say what the page is about and why it matters to a buyer of the company', 'lanes': lanes, 'source': 'Management.',
                                         'takeaway': {'label': 'Order', 'text': 'Start with what needs no new equipment.'}})
        self.assertEqual(compositions.problems(elements), [])
        tops = sorted(e['y'] for e in elements if e['name'].endswith('rule') and e['name'].startswith('lane '))
        for number in range(1, 5):  # nothing of a lane reaches the next one
            bottom = max(e['y'] + e['h'] for e in elements if e['name'].startswith(f'lane {number} ') and e['role'] == 'shape')
            self.assertLessEqual(bottom, tops[number - 1] + 0.02)

    def test_too_much_text_is_named(self):
        self.assertIn('too long for the slide', deck.fit_problem(page('business-model', 'Business Model', 'A line', {'paragraphs': ['buyers ' * 900]})))


class AppendixTest(SimpleTestCase):
    def answers(self, number, section, count, length=30):
        return {'key': f'qa-{number}', 'title': f'Seller Interview — {section}', 'section': 'Appendix', 'layout': 'qa', 'body': '', 'blocks': [{'type': 'qa', 'source': 'interview', 'items': [
            {'question': f'{section} question {n}: how does this part of the business work today?', 'answer': ' '.join(['A clear answer about the business.'] * (length // 6))} for n in range(count)]}]}

    def test_a_hundred_answers_take_ten_slides_or_fewer(self):  # 11 pt answers (D91): readable before compact
        counts = [29, 17, 6, 12, 25, 1, 7, 6]
        _data, plan = built([CANDLES[0]] + [self.answers(n, f'Section {n}', c) for n, c in enumerate(counts)])
        appendix = [s for s in plan if s['design'] == 'appendix']
        self.assertLessEqual(len(appendix), 10)
        self.assertEqual(layout_findings(plan), [])
        text = ' '.join(said(s) for s in appendix)
        for n, count in enumerate(counts):
            self.assertIn(f'Section {n} question {count - 1}', text)

    def test_a_long_answer_continues_without_losing_a_word(self):
        _data, plan = built([self.answers(1, 'General', 2), self.answers(2, 'Operations', 1, length=1500), self.answers(3, 'Marketing', 2)])
        self.assertEqual(sorted(slide_map(plan)), [1, 2, 3])
        text = '\n'.join(e['text'] for s in plan for e in s['elements'] if e['role'] == 'qa')
        self.assertIn('(continued)', text)
        self.assertEqual(text.count('clear'), 4 * 5 + 250)

    def plan_of(self, *sections, length=30):
        _data, plan = built([CANDLES[0]] + [self.answers(n, name, count, length) for n, (name, count) in enumerate(sections, start=1)])
        return [s for s in plan if s['design'] == 'appendix']

    def test_each_slide_is_titled_by_its_sections_and_numbered(self):
        slides = self.plan_of(('General Information', 9), ('KPI Data', 9), ('Workload', 9), ('Marketing', 9))
        self.assertGreater(len(slides), 2)
        titles = [s['title'] for s in slides]
        self.assertTrue(all(t.startswith('Seller Interview — ') for t in titles), titles)
        self.assertIn('General Information', titles[0])
        self.assertTrue(any('KPI Data' in t for t in titles))
        self.assertNotIn('continued', ' '.join(titles))
        tops = [next(e['text'] for e in s['elements'] if e['name'] == 'topic') for s in slides]
        self.assertEqual(tops, [f'APPENDIX  ·  {n} OF {len(slides)}' for n in range(1, len(slides) + 1)])

    def test_the_importers_tags_are_not_shown(self):
        page = self.answers(1, 'General', 2)
        page['blocks'][0]['items'][0]['answer'] = 'DEMO DATA | Founded in 2016.'
        page['blocks'][0]['items'][1]['answer'] = 'PUBLIC PROFILE  |  The brand sells online.'
        _data, plan = built([CANDLES[0], page])
        text = ' '.join(e['text'] for s in plan for e in s['elements'] if e['role'] == 'qa')
        self.assertNotIn('DEMO DATA', text)
        self.assertNotIn('PUBLIC PROFILE', text)
        self.assertIn('Founded in 2016.', text)

    def test_both_columns_of_every_slide_end_level(self):
        for length in (30, 80):
            for slide in self.plan_of(('General Information', 13), ('KPI Data', 7), ('Workload', 11), length=length):
                ends = {}
                for e in slide['elements']:
                    if e['role'] == 'qa':
                        side = e['name'].split('answers ')[1].split('.')[0]
                        ends[side] = max(ends.get(side, 0), e['y'] + e['h'])
                if len(ends) == 2:
                    self.assertLess(abs(ends['1'] - ends['2']), 0.35, (length, slide['title'], ends))

    def test_answers_are_set_at_eleven_points(self):
        slide = self.plan_of(('General', 4))[0]
        self.assertEqual({tuple(e['sizes']) for e in slide['elements'] if e['role'] == 'qa'}, {(11.5, 11)})

    def test_the_brokerage_page_has_its_text_and_contacts(self):
        _data, plan = built()
        about = said(next(s for s in plan if s['kind'] == 'about')) + str([e.get('rows') for s in plan if s['kind'] == 'about' for e in s['elements']])
        for text in ('Example Brokers advises owners', 'Ann Lee, Managing Broker', 'ann@example.test', 'EX-0001'):
            self.assertIn(text, about)


class AppendixSplitTest(SimpleTestCase):
    def test_an_answer_split_over_two_columns_leaves_no_few_words_alone(self):
        from collateral.pptx_builder import _qa_columns, _qa_entry_height

        entry = ('pair', 'A question about the business?', ' '.join(f'word{n}' for n in range(70)))
        full = _qa_entry_height(entry)
        for cut in [full * share for share in (0.5, 0.8, 0.9, 0.95, 0.98)]:
            parts = [e for _k, column in _qa_columns([(1, entry)], 5, first=cut) for _n, e, _h in column]
            words = [len(e[2].split()) for e in parts]
            self.assertEqual(sum(words), 70)
            self.assertTrue(all(w >= 12 for w in words), words)


class AppendixTitleTest(SimpleTestCase):
    def test_long_section_names_are_shortened_not_counted(self):
        title = deck.appendix_title(['Inventory, Packaging and Warehousing', 'Marketing, Site Ops and Sales Channels'])
        self.assertEqual(title, 'Seller Interview — Inventory  ·  Marketing')
        self.assertEqual(deck.appendix_title(['General Information', 'KPI Data']), 'Seller Interview — General Information  ·  KPI Data')


class CimWordingTest(SimpleTestCase):
    """What the deck says about the company in its own words (D103)."""

    def test_a_website_is_stored_without_tracking_parameters(self):
        from api.views import normalize_website
        self.assertEqual(normalize_website('oatsovernight.com/?utm_source=chatgpt.com'), 'oatsovernight.com')
        self.assertEqual(normalize_website('https://www.acme.test/shop?utm_medium=x&page=2#top'), 'acme.test/shop?page=2')

    def test_the_opening_facts_show_a_clean_website_and_one_business_row(self):
        deal = SimpleNamespace(industry='E-commerce', website='oatsovernight.com/?utm_source=chatgpt.com')
        pages = [{'key': 'executive-summary', 'snapshot': [['Business type', 'E-commerce']]}]
        self.assertEqual(deck.facts_for(deal, pages), [('Business type', 'E-commerce'), ('Website', 'oatsovernight.com')])

    def test_the_trailing_twelve_months_are_not_preceded_by_a_second_the(self):
        page = {'lede': 'Oats Overnight generated $12.1M in revenue for the TTM (ending Nov 2026).'}
        self.assertEqual(planner.base_of(4, page, {'logo': None})['title'],
                         'Oats Overnight generated $12.1M in revenue for the twelve months to Nov 2026')
        self.assertEqual(planner.base_of(4, {'lede': 'Revenue of $12.1M in TTM (ending Nov 2026)'}, {'logo': None})['title'],
                         'Revenue of $12.1M in the twelve months to Nov 2026')
