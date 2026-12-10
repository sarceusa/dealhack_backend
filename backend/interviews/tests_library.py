"""Legacy questionnaire parsing: questions kept, past-seller answers dropped (synthetic Word files only)."""
import importlib
import shutil
import tempfile
from pathlib import Path

import docx
from django.apps import apps
from docx.shared import Pt
from django.test import SimpleTestCase, TestCase

from interviews.library import looks_like_answer, parse_legacy_docx
from interviews.models import QuestionTemplate

HEAD = 'Do you utilize third contractors for any of your work (i.e., SEO, PPC management,'
TAIL = 'Content Development, fulfillment, inventory management, etc.)'


class StoredSplitQuestionTest(TestCase):
    """Libraries imported before the parser joined a bracket closed on the next line (data migration 0005)."""

    def library(self, *prompts, key='ecommerce'):
        for position, prompt in enumerate(prompts):
            QuestionTemplate.objects.create(industry_key=key, section_title='Operations', position=position, prompt=prompt)

    def join(self):
        importlib.import_module('interviews.migrations.0005_join_split_templates').join_split_templates(apps, None)
        return list(QuestionTemplate.objects.filter(industry_key='ecommerce').values_list('prompt', flat=True))

    def test_a_question_stored_in_two_parts_becomes_one(self):
        self.library('Describe your supply chain.', HEAD, TAIL, 'How many employees (full and part time) do you have?')
        self.assertEqual(self.join(), ['Describe your supply chain.', f'{HEAD} {TAIL}',
                                       'How many employees (full and part time) do you have?'])

    def test_parts_of_a_question_the_library_already_holds_whole_are_removed(self):
        self.library(f'{HEAD} {TAIL}', HEAD, TAIL)
        self.assertEqual(self.join(), [f'{HEAD} {TAIL}'])


class LegacyParserTest(SimpleTestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def build(self, lines):
        """lines: (kind, text) with kind in heading|bold|plain|bullet|numbered."""
        document = docx.Document()
        for kind, text in lines:
            if kind == 'bullet':
                document.add_paragraph(text, style='List Bullet')
                continue
            if kind == 'numbered':
                document.add_paragraph(text, style='List Number')
                continue
            run = document.add_paragraph().add_run(text)
            if kind == 'heading':
                run.bold, run.font.size = True, Pt(22)
            elif kind == 'bold':
                run.bold = True
        path = self.dir / f'file{len(list(self.dir.iterdir()))}.docx'
        document.save(path)
        return path

    def prompts(self, lines):
        skipped = []
        rows = parse_legacy_docx(self.build(lines), skipped)
        return [prompt for _, prompt in rows], skipped

    def test_completed_interview_answers_are_dropped(self):
        prompts, skipped = self.prompts([
            ('heading', 'General Information'),
            ('bold', 'List all Domains and Accounts that are offered for sale'),
            ('plain', 'Examplebrand.com'),
            ('plain', 'etsy.com/market/examplebrand'),
            ('bold', 'Name and Address of Business that owns the assets'),
            ('plain', 'Examplebrand LLC'),
            ('plain', 'Springfield, IL'),
            ('bold', 'Why are you selling the business?'),
            ('plain', 'After many years this became a side business for the owner.'),
        ])
        self.assertEqual(prompts, ['List all Domains and Accounts that are offered for sale',
                                   'Name and Address of Business that owns the assets', 'Why are you selling the business?'])
        self.assertIn('Examplebrand LLC', skipped)
        self.assertIn('Springfield, IL', skipped)

    def test_all_plain_file_keeps_every_line(self):
        lines = ['List all Domains that will be offered for sale', 'Legal Name and Address of the entity',
                 'Seasonality in hiring demand (if any)']
        prompts, skipped = self.prompts([('heading', 'GENERAL INFORMATION')] + [('plain', t) for t in lines])
        self.assertEqual(prompts, lines)
        self.assertEqual(skipped, [])

    def test_list_items_under_bold_lead_in_are_kept(self):
        prompts, _ = self.prompts([
            ('bold', 'Business Structure & Ownership:'),
            ('numbered', 'What is the legal structure (LLC, S-Corp, etc.)?'),
            ('numbered', 'Who are the owners/shareholders'),
            ('bold', 'Corporate overview'),
            ('bullet', 'Registered business address and principal office location.'),
        ])
        self.assertIn('Who are the owners/shareholders', prompts)
        self.assertIn('Registered business address and principal office location.', prompts)

    def test_plain_question_and_form_field_after_bold_are_kept(self):
        prompts, _ = self.prompts([
            ('bold', 'What is your average contract size?'),
            ('plain', 'Is there any level of seasonality to your business?'),
            ('bold', 'If you lease your buildings, please give us:'),
            ('plain', 'Monthly Lease Amount:'),
            ('plain', 'Length of Lease:'),
        ])
        self.assertIn('Is there any level of seasonality to your business?', prompts)
        self.assertIn('Monthly Lease Amount:', prompts)
        self.assertIn('Length of Lease:', prompts)

    def test_question_split_over_two_paragraphs_is_joined(self):
        prompts, _ = self.prompts([
            ('bold', 'Description of the markets in which the company operates (trends, sales drivers,'),
            ('bold', 'history)'),
            ('bold', 'Describe the typical customer by demographics, spending patterns, life-'),
            ('bold', 'time value'),
        ])
        self.assertEqual(prompts, ['Description of the markets in which the company operates (trends, sales drivers, history)',
                                   'Describe the typical customer by demographics, spending patterns, life-time value'])

    def test_split_without_trailing_punctuation_is_joined(self):
        prompts, _ = self.prompts([
            ('bold', 'Any IT vendor agreements related to {a} shopping cart, {b} website hosting or {c} any'),
            ('bold', 'other outside vendor written agreements'),
            ('bold', 'Age of Business?'),
            ('bold', 'eCommerce platform used'),
        ])
        self.assertEqual(prompts, ['Any IT vendor agreements related to {a} shopping cart, {b} website hosting or {c} any '
                                   'other outside vendor written agreements', 'Age of Business?', 'eCommerce platform used'])

    def test_bracket_closed_on_the_next_paragraph_is_joined(self):
        prompts, _ = self.prompts([
            ('bold', 'Do you utilize third contractors for any of your work (i.e., SEO, PPC management,'),
            ('bold', 'Content Development, fulfillment, inventory management, etc.)'),
            ('bold', 'Do you have any proprietary products (formulas, designs)?'),
            ('bold', 'Describe your supply chain.'),
        ])
        self.assertEqual(prompts, ['Do you utilize third contractors for any of your work (i.e., SEO, PPC management, '
                                   'Content Development, fulfillment, inventory management, etc.)',
                                   'Do you have any proprietary products (formulas, designs)?', 'Describe your supply chain.'])

    def test_competitor_name_left_in_template_is_dropped(self):
        prompts, skipped = self.prompts([
            ('bold', "Please list your opinion of the company's top competitors."),
            ('bold', 'The ExampleBox:'),
            ('bold', 'Will you have any issues signing a post-acquisition Non-Compete?'),
        ])
        self.assertNotIn('The ExampleBox:', prompts)
        self.assertEqual(skipped, ['The ExampleBox:'])

    def test_looks_like_answer(self):
        self.assertTrue(looks_like_answer('Examplebrand.com'))
        self.assertTrue(looks_like_answer('amazon.com/s?i=merchant-items&me=ABC'))
        self.assertFalse(looks_like_answer('List all Domains, Amazon Accounts and Social Media accounts'))
        self.assertFalse(looks_like_answer('Do you sell on Amazon.com or Etsy.com?'))
