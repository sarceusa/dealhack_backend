"""The CIM's financial exhibits (D88): revenue and margin trends, the earnings bridge as a native waterfall, forecasts kept
apart from results, takeaway lines and footnotes written by code, and zero or negative earnings."""
import io
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from django.test import SimpleTestCase
from pptx import Presentation
from pptx.enum.chart import XL_CHART_TYPE

from collateral import financial_pages as fp
from collateral.pptx_builder import build_pptx, layout_findings, theme_for
from deals.financials import compute_period

from .tests_cim_j1 import BRAND, deal, org

REVIEW = SimpleNamespace(currency='USD', fx_rate=None, fx_as_of=None)
YEAR = date.today().year


def row(year, **values):
    return {'year': year, **{k: Decimal(v) for k, v in values.items()}}


def build(rows, addbacks=()):
    """build_pages over plain rows (the same functions the approved review runs through)."""
    accepted = [a for a in addbacks if a['accepted']]
    known = [(r, compute_period(r, accepted)) for r in rows]
    original = fp._periods
    fp._periods = lambda review, forecasts=False: ([p for p in known if forecasts or not fp.is_forecast(p[0])], accepted)
    try:
        return {page['key']: page for page in fp.build_pages(REVIEW)}
    finally:
        fp._periods = original


def addback(year, amount, applies='sde', name='Owner vehicle', accepted=True):
    return {'period': year, 'amount': Decimal(amount), 'appliesTo': applies, 'description': name, 'accepted': accepted}


ROWS = [row(YEAR - 3, revenue=1000000, grossProfit=500000, sde=150000), row(YEAR - 2, revenue=1200000, grossProfit=624000, sde=204000),
        row(YEAR - 1, revenue=1500000, grossProfit=810000, sde=300000)]
RECAST = row(YEAR - 1, revenue=2000000, grossProfit=900000, netIncome=100000, interest=20000, taxes=30000, da=50000, ownerComp=120000)


class TrendsTest(SimpleTestCase):
    def test_what_moved_earnings_is_worked_out_and_adds_up(self):
        page = build(ROWS)[fp.TRENDS]
        bridge = next(b for b in page['blocks'] if b.get('chartType') == 'waterfall')
        values = bridge['series'][0]['values']
        self.assertAlmostEqual(sum(values[:-1]), values[-1], delta=2)
        self.assertEqual(len(bridge['categories']), 5)
        self.assertIn(f'SDE since {YEAR - 3}', page['lede'])

    def test_growth_and_margins_are_computed_when_earnings_cannot_be_split(self):
        page = build([{**r, 'sde': None} for r in ROWS])[fp.TRENDS]
        charts = [b for b in page['blocks'] if b['type'] == 'chart']
        self.assertEqual([c['chartType'] for c in charts], ['bar', 'line'])
        self.assertEqual(charts[1]['series'][0], {'name': 'Gross margin', 'values': [50.0, 52.0, 54.0]})
        tiles = {t['label']: t for t in page['blocks'][2]['items']}
        self.assertEqual(tiles['Revenue growth a year']['value'], '+22.5%')  # (1.5 / 1.0) ** (1/2) - 1
        self.assertEqual(page['lede'], f'Gross margin rose from 50.0% in {YEAR - 3} to 54.0% in {YEAR - 1}')

    def test_one_period_has_no_trend_page(self):
        self.assertNotIn(fp.TRENDS, build(ROWS[-1:]))


class BridgeTest(SimpleTestCase):
    def test_the_bridge_adds_up_to_the_approved_sde(self):
        addbacks = [addback(YEAR - 1, 40000), addback(YEAR - 1, 10000, 'ebitda', 'One-off legal fees')]
        pages = build([RECAST], addbacks)
        chart, table = pages[fp.BRIDGE]['blocks']
        self.assertEqual(chart['chartType'], 'waterfall')
        self.assertEqual(chart['series'][0]['values'][0], 100000)
        self.assertEqual(chart['series'][0]['values'][-1], 370000)  # 100 + 20 + 30 + 50 + 10 + 120 + 40
        self.assertEqual(table['rows'][-1], ['Adjusted SDE', '$370,000'])
        self.assertIn('$370K', pages[fp.BRIDGE]['lede'])

    def test_a_rejected_add_back_never_raises_earnings(self):
        pages = build([RECAST], [addback(YEAR - 1, 500000, accepted=False)])
        self.assertEqual(pages[fp.BRIDGE]['blocks'][0]['series'][0]['values'][-1], 320000)
        self.assertNotIn('add-back', pages[fp.BRIDGE]['footnote'])

    def test_no_bridge_without_anything_to_bridge(self):
        self.assertNotIn(fp.BRIDGE, build(ROWS))


class CareTest(SimpleTestCase):
    def test_a_future_year_is_a_forecast_and_never_a_key_figure(self):
        pages = build(ROWS + [row(YEAR + 1, revenue=9000000, grossProfit=5000000, sde=3000000)])
        self.assertNotIn('9.0M', str(pages[fp.SUMMARY]))
        self.assertIn(f'{YEAR + 1} forecast', pages[fp.PROFIT_LOSS]['blocks'][0]['columns'])
        self.assertIn("management's own projections", pages[fp.PROFIT_LOSS]['footnote'])

    def test_falling_revenue_and_negative_earnings_are_said_plainly(self):
        pages = build([row(YEAR - 2, revenue=1000000, grossProfit=300000, sde=50000), row(YEAR - 1, revenue=800000, grossProfit=200000, sde=-60000)])
        self.assertEqual(pages[fp.SUMMARY]['lede'], f'Revenue declined 20.0% in {YEAR - 1}; SDE was negative in {YEAR - 1}')
        self.assertIn(['SDE', '$50,000', '($60,000)'], pages[fp.PROFIT_LOSS]['blocks'][0]['rows'])

    def test_zero_earnings_do_not_fail(self):
        pages = build([row(YEAR - 2, revenue=1000000, sde=0), row(YEAR - 1, revenue=1000000, sde=0)])
        self.assertIn('0.0% SDE margin', pages[fp.SUMMARY]['lede'])
        self.assertIn(f'level in {YEAR - 1}', pages[fp.SUMMARY]['lede'])

    def test_every_financial_page_says_currency_basis_and_definitions(self):
        for key, page in build(ROWS).items():
            self.assertIn('Figures in USD.', page['footnote'], key)
            self.assertIn('SDE:', page['footnote'], key)
            self.assertIn('not audited', page['footnote'], key)


class DrawingTest(SimpleTestCase):
    def test_the_exhibits_are_editable_powerpoint_charts_that_fit(self):
        pages = list(build(ROWS[:2] + [RECAST], [addback(YEAR - 1, 40000), addback(YEAR - 1, 9000, 'ebitda', 'Legal')]).values())
        data, plan = build_pptx(deal(), [{**p, 'section': 'Financial Overview'} for p in pages], theme=theme_for(org()), brand=BRAND)
        self.assertEqual(layout_findings(plan), [])
        types = [s.chart.chart_type for slide in Presentation(io.BytesIO(data)).slides for s in slide.shapes if s.has_chart]
        self.assertIn(XL_CHART_TYPE.COLUMN_STACKED, types)
        self.assertGreaterEqual(types.count(XL_CHART_TYPE.COLUMN_CLUSTERED), 2)

    def test_a_loss_draws(self):
        loss = row(YEAR - 1, revenue=900000, netIncome=-200000, interest=5000, taxes=0, da=20000, ownerComp=90000)
        pages = [{**p, 'section': 'Financial Overview'} for p in build([loss]).values()]
        _data, plan = build_pptx(deal(), pages, theme=theme_for(org()), brand=BRAND)
        self.assertEqual(layout_findings(plan), [])

    def test_a_loss_is_drawn_below_the_axis_in_the_pdf(self):
        """LibreOffice draws a negative column upwards unless its own point is formatted: a loss would look like a profit."""
        import pymupdf

        from collateral.render import RenderUnavailable, pptx_to_pdf

        loss = row(YEAR - 1, revenue=7000000, netIncome=-140000, interest=61000, taxes=0, da=175000, ownerComp=210000)
        page = {**build([loss])[fp.BRIDGE], 'section': 'Financial Overview'}
        data, plan = build_pptx(deal(), [page], theme=theme_for(org()), brand=BRAND)
        self.assertEqual(layout_findings(plan), [])
        try:
            pdf = pptx_to_pdf(data)
        except RenderUnavailable:
            self.skipTest('LibreOffice is not installed')
        index = next(i for i, s in enumerate(plan) if s.get('page') == 1)
        self.assertEqual(plan[index]['design'], 'bridge')
        axis = next(e for e in plan[index]['elements'] if e['name'] == 'bridge base')['y'] * 72
        navy = sorted((d['rect'] for d in pymupdf.open(stream=pdf, filetype='pdf')[index].get_drawings()
                       if d.get('fill') and tuple(round(c * 255) for c in d['fill']) == (20, 43, 76) and d['rect'].height > 15 and d['rect'].width > 20), key=lambda r: r.x0)
        self.assertAlmostEqual(navy[0].y0, axis, delta=3)  # the loss starts at the axis and hangs from it
        self.assertAlmostEqual(navy[-1].y1, axis, delta=3)  # the adjusted earnings stand on it
