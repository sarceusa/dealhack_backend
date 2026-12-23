"""What a correction, a revision or the writer may not do to a page (D91): empty a table cell or the growth page's "When", or leave
a line that is only a label ("Management estimates:"). Seen on a real deck: the Principal Editor's correction did both."""
import json

from django.test import SimpleTestCase

from collateral import editor, writer

from .tests_cim_financial_pages import FinancialPagesTestBase
from .tests_cim_outline import deck_of

GROWTH = {'key': 'growth-opportunities', 'template': 'compare', 'body': (
    '## Table\n| Initiative | Why it pays | Effect on operations | Depends on | When |\n'
    '| Improve retention | Subscriptions are 55% of DTC revenue | Churn is 5.0% a month | Nothing first | Now |\n'
    '| Expand grocery | Retail is 40% of revenue | More grocery and club stores | Production capacity | Next |')}
HIGHLIGHTS = {'key': 'investment-highlights', 'template': 'highlights', 'body': (
    '## Cards\n' + '\n'.join(f'• Reason {n}: A fact about the business number {n}.' for n in 'abcde') + '\n\n## Figures\n• 47% | Repeat orders | DTC')}


class CorrectionTest(SimpleTestCase):
    def test_an_emptied_cell_or_when_is_refused(self):
        emptied = GROWTH['body'].replace('| Now |', '|  |')
        self.assertIn('When', editor._damaged(GROWTH, emptied))
        gone = GROWTH['body'].replace('Production capacity', '')
        self.assertIn('empty', editor._damaged(GROWTH, gone))
        self.assertIsNone(editor._damaged(GROWTH, GROWTH['body'].replace('Nothing first', 'No earlier step')))

    def test_a_line_that_is_only_a_label_is_refused(self):
        labelled = HIGHLIGHTS['body'].replace('\n\n## Figures', '\n\nManagement estimates:\n## Figures')
        self.assertIn('Management estimates', editor._damaged(HIGHLIGHTS, labelled))
        self.assertIsNone(editor._damaged(HIGHLIGHTS, HIGHLIGHTS['body'].replace('Reason a:', 'First reason:')))

    def test_the_reviewer_is_told_to_keep_the_timing_and_to_attribute_inside_a_sentence(self):
        self.assertIn('When', editor.REVIEW_SYSTEM)
        self.assertIn('inside the sentence', editor.REVIEW_SYSTEM)


class WriterTest(SimpleTestCase):
    MATERIAL = 'Subscriptions are 55% of DTC revenue. Churn is 5.0% a month. Retail is 40% of revenue. 47% of DTC orders repeat.'

    def reply(self, **data):
        base = {'template': 'grid', 'headline': '', 'lede': 'Subscriptions carry direct sales', 'paragraphs': [], 'stats': [], 'steps': [], 'timeline': [],
                'chart': None, 'table': None, 'takeaway': None,
                'cards': [{'title': t, 'text': 'Subscriptions are 55% of DTC revenue.'} for t in ('Subscriptions', 'Retention', 'Direct sales')]}
        return json.dumps({**base, **data})

    def test_a_paragraph_that_is_only_a_label_is_refused(self):
        self.assertIsNone(writer.reply_problem(self.reply(), self.MATERIAL))
        self.assertIn('label', writer.reply_problem(self.reply(paragraphs=['Management estimates:']), self.MATERIAL))

    def test_every_cell_of_a_set_table_is_filled(self):
        columns = list(writer.PAGE_TABLES['growth-opportunities'])
        row = lambda when: ['Improve retention', 'Subscriptions are 55% of DTC revenue', 'Churn is 5.0% a month', '', when]  # noqa: E731
        reply = self.reply(template='compare', cards=[], table={'columns': columns, 'rows': [row('Now'), row('Next'), row('Later')]})
        self.assertIn('empty', writer.reply_problem(reply, self.MATERIAL, templates=('compare',), table=tuple(columns)))


class EverySlideTest(FinancialPagesTestBase):
    """The CIM page shows every slide, not only the first slide of each page (D91)."""

    def test_every_slide_is_stored_with_its_picture_kind_and_page(self):
        self.make_ready()
        self.draft()
        cim = self.client.get(self.url).json()['deal']['cim']
        count = len(deck_of(cim['number']).slides)
        self.assertEqual(len(cim['slides']), count)
        self.assertEqual((cim['slides'][0]['kind'], cim['slides'][0]['page'], cim['slides'][0]['label']), ('cover', None, 'Cover'))
        self.assertTrue(all(s['fileId'] for s in cim['slides']))
        for number, page in enumerate(cim['pages'], start=1):  # each page's first slide is where the page says it starts
            if page['section'] != 'Appendix':  # (the appendix runs several interview sections over each slide)
                self.assertEqual(cim['slides'][page['slide']]['page'], number)
        labels = [s['label'] for s in cim['slides']]
        self.assertIn('Contents', labels)
        self.assertTrue(any(label.startswith('Appendix') for label in labels))
        picture = self.client.get(f"{self.url}/files/{cim['slides'][0]['fileId']}")
        self.assertEqual(picture.status_code, 200)
