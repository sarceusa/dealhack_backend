"""Charts in the Seller Interview (Track A3): a chart block is a table drawn as a bar, line or pie chart.

The table's first column names the categories (years, products); each other column with numbers is a series. The
same cells give the same numbers on the page (lib/chartData.js) and in the Word file (a PNG drawn here)."""
import io
import json
from pathlib import Path

from django.test import SimpleTestCase
from PIL import Image

from interviews.charts import CHART_HEIGHT, CHART_WIDTH, chart_model, chart_png, parse_number
from interviews.models import Question

CASES = json.loads((Path(__file__).resolve().parent / 'number_cases.json').read_text(encoding='utf-8'))['cases']
FIRST_SERIES = (0x25, 0x7d, 0xe0)  # the palette's first colour (#257de0)


def chart(chart_type='bar', columns=('Year', 'Revenue', 'Profit'), rows=(('2024', '$1.0M', '200K'), ('2025', '$1.2M', '250K'))):
    return Question(kind='chart', prompt='Revenue by year', columns=list(columns), answer=json.dumps([list(r) for r in rows]),
                    settings={'chartType': chart_type})


def has_colour(image, colour, tolerance=12):
    return any(all(abs(a - b) <= tolerance for a, b in zip(pixel[:3], colour)) for pixel in image.convert('RGB').getdata())


class NumberParsingTest(SimpleTestCase):
    def test_cells_become_the_same_numbers_as_on_the_page(self):
        for text, expected in CASES:
            with self.subTest(text=text):
                value = parse_number(text)
                if expected is None:
                    self.assertIsNone(value)
                else:
                    self.assertAlmostEqual(value, expected, places=6)


class ChartModelTest(SimpleTestCase):
    def test_the_first_column_names_the_categories_and_columns_without_numbers_are_left_out(self):
        model = chart_model(['Year', 'Revenue', 'Comment'], [['2024', '$1.0M', 'good year'], ['2025', '1.2M', '']], 'bar')
        self.assertEqual(model['type'], 'bar')
        self.assertEqual(model['categories'], ['2024', '2025'])
        self.assertEqual([s['name'] for s in model['series']], ['Revenue'])
        self.assertEqual(model['series'][0]['values'], [1000000, 1200000])

    def test_a_missing_cell_is_a_gap_not_a_zero(self):
        model = chart_model(['Year', 'Revenue'], [['2024', '100'], ['2025', ''], ['2026', '140']], 'line')
        self.assertEqual(model['series'][0]['values'], [100, None, 140])

    def test_a_pie_shows_the_positive_shares_of_the_first_series(self):
        model = chart_model(['Channel', 'Share', 'Other'], [['Web', '60%', '1'], ['Retail', '40%', '2'], ['Refunds', '-5%', '3']], 'pie')
        self.assertEqual(model['type'], 'pie')
        self.assertEqual([(s['label'], s['value']) for s in model['slices']], [('Web', 60), ('Retail', 40)])

    def test_a_pie_with_more_than_eight_slices_folds_the_smallest_into_other(self):
        rows = [[f'P{n}', str(100 - n)] for n in range(10)]
        slices = chart_model(['Product', 'Sales'], rows, 'pie')['slices']
        self.assertEqual(len(slices), 8)
        self.assertEqual(slices[-1], {'label': 'Other', 'value': (100 - 7) + (100 - 8) + (100 - 9)})

    def test_nothing_to_draw_without_numbers(self):
        self.assertIsNone(chart_model(['Year', 'Note'], [['2024', 'busy']], 'bar'))
        self.assertIsNone(chart_model(['Year', 'Revenue'], [], 'bar'))
        self.assertIsNone(chart_model(['Channel', 'Share'], [['Refunds', '-5']], 'pie'))


class ChartPictureTest(SimpleTestCase):
    def test_each_chart_type_is_drawn_in_the_palette_at_the_word_size(self):
        for chart_type in ('bar', 'line', 'pie'):
            with self.subTest(chart_type=chart_type):
                data = chart_png(chart(chart_type))
                image = Image.open(io.BytesIO(data))
                self.assertEqual(image.format, 'PNG')
                self.assertAlmostEqual(image.width / image.height, CHART_WIDTH / CHART_HEIGHT, places=2)
                self.assertTrue(has_colour(image, FIRST_SERIES))

    def test_negative_values_are_drawn(self):
        data = chart_png(chart('bar', rows=(('2024', '-50'), ('2025', '120')), columns=('Year', 'Profit')))
        self.assertTrue(has_colour(Image.open(io.BytesIO(data)), FIRST_SERIES))

    def test_no_picture_without_numbers_or_for_another_block(self):
        self.assertIsNone(chart_png(chart(rows=(('2024', 'busy', ''),))))
        self.assertIsNone(chart_png(Question(kind='table', columns=['A', 'B'], answer='[["x", "1"]]')))
        self.assertIsNone(chart_png(Question(kind='chart', columns=['A', 'B'], answer='not json')))
