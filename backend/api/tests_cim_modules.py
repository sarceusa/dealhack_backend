"""A composed CIM page's text (D85): its paragraphs, cards, figures, steps, table and takeaway live in the page's body as
structured text, so the writer, the Principal Editor, the broker's text editor and every figure check read and change
one text, and the slide builder draws the modules parsed from it."""
from django.test import SimpleTestCase

from collateral.modules import from_text, readable, to_text

MODULES = {
    'paragraphs': ['Harbor Lane Candles makes soy candles.', 'It sells online and to 40 boutiques.'],
    'cards': [{'title': 'Repeat buyers', 'text': '41% of 2025 orders came from returning customers.'},
              {'title': 'Own workshop', 'text': 'Every candle is poured in a leased Portland workshop.'}],
    'stats': [{'value': '$1.9M', 'label': 'Revenue', 'note': '2025'}, {'value': '27.4%', 'label': 'SDE margin', 'note': ''}],
    'steps': [{'title': 'Discovery', 'text': 'Paid social and search.'}, {'title': 'First order', 'text': 'Average $48.'},
              {'title': 'Repeat', 'text': 'Email reminders each season.'}],
    'table': {'columns': ['Dimension', 'Harbor Lane', 'Typical alternative'],
              'rows': [['Production', 'In-house', 'Outsourced'], ['Channel', 'Own store', 'Marketplaces']]},
    'takeaway': {'label': 'What a buyer inherits', 'text': 'A profitable brand with its own production.'},
}


class ModuleTextTest(SimpleTestCase):
    def test_every_module_survives_the_round_trip_through_the_page_text(self):
        text = to_text(MODULES)
        self.assertIn('## Cards', text)
        self.assertIn('• Repeat buyers: 41% of 2025 orders came from returning customers.', text)
        self.assertIn('• $1.9M | Revenue | 2025', text)
        self.assertEqual(from_text(text), {**MODULES, 'timeline': [], 'chart': None})

    def test_paragraphs_alone_are_plain_text(self):
        text = to_text({'paragraphs': ['One.', 'Two.']})
        self.assertEqual(text, 'One.\n\nTwo.')
        self.assertEqual(from_text(text), {'paragraphs': ['One.', 'Two.'], 'cards': [], 'stats': [], 'steps': [],
                                           'table': None, 'takeaway': None, 'timeline': [], 'chart': None})

    def test_a_broker_edit_with_other_bullet_marks_still_parses(self):
        found = from_text('## Cards\n- Strong margins: SDE was $521K.\n* Loyal buyers: 41% repeat.\n\n## Takeaway\nWhy it matters: steady.')
        self.assertEqual([c['title'] for c in found['cards']], ['Strong margins', 'Loyal buyers'])
        self.assertEqual(found['takeaway'], {'label': 'Why it matters', 'text': 'steady.'})

    def test_limits_are_kept(self):
        many = {'cards': [{'title': f'Card {n}', 'text': 'x'} for n in range(12)],
                'stats': [{'value': '1', 'label': f'L{n}', 'note': ''} for n in range(12)]}
        found = from_text(to_text(many))
        self.assertEqual((len(found['cards']), len(found['stats'])), (8, 8))

    def test_the_readable_text_has_no_markup_for_other_writers(self):
        text = readable(to_text(MODULES))
        self.assertNotIn('##', text)
        self.assertIn('Repeat buyers: 41% of 2025 orders came from returning customers.', text)
        self.assertIn('$1.9M Revenue (2025)', text)
        self.assertIn('Production: In-house; Outsourced', text)


TIMELINE = [{'title': '2016', 'text': 'Founded in a home kitchen'}, {'title': '2018', 'text': 'Opened the online store'},
            {'title': '2021', 'text': 'Moved into a leased workshop'}, {'title': '2024', 'text': 'Launched refill packs'}]
CHART = {'title': 'Revenue by channel (2025)', 'items': [{'label': 'Own website', 'value': 52.0},
                                                          {'label': 'Retail', 'value': 40.0},
                                                          {'label': 'Marketplaces', 'value': 8.0}], 'unit': '%'}
TAKEAWAY = {'label': 'What a buyer inherits', 'text': 'A profitable brand with its own production and loyal customers.'}


class TimelineAndChartTextTest(SimpleTestCase):
    def test_timeline_and_chart_modules_round_trip(self):
        modules = from_text(to_text({'timeline': TIMELINE, 'chart': CHART, 'takeaway': TAKEAWAY}))
        self.assertEqual([m['title'] for m in modules['timeline']], ['2016', '2018', '2021', '2024'])
        self.assertEqual(modules['chart']['title'], 'Revenue by channel (2025)')
        self.assertEqual([(i['label'], i['value']) for i in modules['chart']['items']],
                         [('Own website', 52.0), ('Retail', 40.0), ('Marketplaces', 8.0)])
        self.assertEqual(modules['chart']['unit'], '%')

    def test_readable_text_lists_milestones_and_chart_values(self):
        text = readable(to_text({'timeline': TIMELINE, 'chart': CHART}))
        self.assertIn('2018: Opened the online store', text)
        self.assertIn('Own website: 52%', text)

    def test_a_chart_line_without_a_number_is_left_out(self):
        modules = from_text('## Chart\nTitle: Mix\n• Own website | 52%\n• Retail | most')
        self.assertEqual([i['label'] for i in modules['chart']['items']], ['Own website'])
