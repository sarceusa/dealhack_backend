from django.core.files.uploadedfile import SimpleUploadedFile

from interviews.models import Interview, InterviewSuggestion, InterviewVersion, Question, QuestionTemplate
from interviews.services import generate_initial

from .testing import ApiTestBase


class InterviewGenerationTest(ApiTestBase):
    def test_generated_on_create_with_prefill(self):
        self.sign_in()
        deal = self.create_deal(website='https://www.Acme.test/')
        self.assertEqual(deal['website'], 'acme.test')
        interview = deal['interview']
        self.assertEqual(interview['status'], 'generated')
        self.assertGreaterEqual(interview['version'], 1)
        self.assertTrue(any(q['section'] == 'Company-Specific Questions' for q in interview['questions']))
        prefilled = [q for q in interview['questions'] if q['answerState'] == 'prefilled']
        self.assertTrue(any(q['answer'] == 'acme.test' for q in prefilled))
        self.assertTrue(any(q['answer'] == 'Sells supplies online' for q in prefilled))
        self.assertFalse(any(q['answer'] == 'Ann Owner' for q in interview['questions']))  # never guessed
        self.assertEqual(interview['progress']['complete'], 0)  # prefilled is not confirmed

    def test_library_used_when_imported(self):
        QuestionTemplate.objects.create(industry_key='saas', section_title='KPI Data', prompt='What is your monthly churn rate?')
        self.sign_in()
        deal = self.create_deal(businessType='SaaS')
        texts = [q['text'] for q in deal['interview']['questions']]
        self.assertIn('What is your monthly churn rate?', texts)

    def test_past_seller_data_in_library_is_never_used(self):
        QuestionTemplate.objects.create(industry_key='saas', section_title='General', prompt='What is your monthly churn rate?')
        QuestionTemplate.objects.create(industry_key='saas', section_title='General', prompt='Oldseller.com', position=1)
        self.sign_in()
        texts = [q['text'] for q in self.create_deal(businessType='SaaS')['interview']['questions']]
        self.assertIn('What is your monthly churn rate?', texts)
        self.assertNotIn('Oldseller.com', texts)

    def test_only_main_questionnaire_used_with_fallback(self):
        # SaaS -> ['saas', 'subscription-based-apps']: the second file is used only when the first is empty.
        QuestionTemplate.objects.create(industry_key='subscription-based-apps', section_title='General', prompt='What is churn by plan?')
        self.sign_in()
        texts = [q['text'] for q in self.create_deal(businessType='SaaS')['interview']['questions']]
        self.assertIn('What is churn by plan?', texts)
        QuestionTemplate.objects.create(industry_key='saas', section_title='General', prompt='What is your monthly churn rate?')
        texts = [q['text'] for q in self.create_deal(businessType='SaaS', companyName='Second Co')['interview']['questions']]
        self.assertIn('What is your monthly churn rate?', texts)
        self.assertNotIn('What is churn by plan?', texts)

    def test_bad_website_rejected(self):
        self.sign_in()
        response = self.send('post', '/api/deals', {'companyName': 'X', 'website': 'not a site'})
        self.assertEqual(response.status_code, 400)


class InterviewEditorTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"

    def save(self, questions):
        return self.send('patch', f'{self.url}/interview', {'questions': questions})

    def test_save_reorder_remove_add(self):
        questions = self.deal['interview']['questions']
        first, second = questions[0], questions[1]
        response = self.save([
            {**second, 'answer': 'Changed'},
            {**first},
            {'text': 'Brand new question?', 'answer': '', 'section': 'Extra', 'required': False},
        ])
        self.assertEqual(response.status_code, 200, response.content)
        interview = response.json()['deal']['interview']
        self.assertEqual(interview['version'], self.deal['interview']['version'] + 1)
        self.assertEqual(interview['status'], 'edited')
        self.assertEqual([q['_id'] for q in interview['questions'][:2]], [second['_id'], first['_id']])
        self.assertEqual(len(interview['questions']), 3)
        self.assertEqual(interview['questions'][2]['required'], False)
        self.assertEqual(InterviewVersion.objects.filter(interview_id=interview['_id']).count(), interview['version'])

    def test_empty_list_rejected(self):
        self.assertEqual(self.save([{'text': '  '}]).status_code, 400)

    def test_approve(self):
        response = self.send('post', f'{self.url}/interview/approve')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['deal']['interview']['status'], 'approved')
        self.assertIn('notice', body)

    def test_other_broker_cannot_edit(self):
        self.sign_out()
        self.sign_in('other@example.com')
        self.assertEqual(self.save([{'text': 'Q?'}]).status_code, 404)

    def test_word_round_trip(self):
        response = self.client.get(f'{self.url}/interview.docx')
        self.assertEqual(response.status_code, 200)
        self.assertIn('wordprocessingml', response['Content-Type'])
        original = [(q['section'], q['text'], q['answer']) for q in self.deal['interview']['questions']]
        upload = SimpleUploadedFile('interview.docx', response.content)
        imported = self.client.post(f'{self.url}/interview/import', {'file': upload}, **self.csrf())
        self.assertEqual(imported.status_code, 200, imported.content)
        after = [(q['section'], q['text'], q['answer']) for q in imported.json()['deal']['interview']['questions']]
        self.assertEqual(after, original)

    def workbook_with(self, changes):
        """The downloaded workbook with some Seller Response cells replaced: {question keyword: new cell text}."""
        import io

        from docx import Document

        document = Document(io.BytesIO(self.client.get(f'{self.url}/interview.docx').content))
        for table in document.tables:
            for row in table.rows:
                for keyword, value in changes.items():
                    if keyword in row.cells[0].text.lower():
                        row.cells[1].text = value
        buffer = io.BytesIO()
        document.save(buffer)
        return SimpleUploadedFile('interview.docx', buffer.getvalue())

    def import_workbook(self, upload):
        response = self.client.post(f'{self.url}/interview/import', {'file': upload}, **self.csrf())
        self.assertEqual(response.status_code, 200, response.content)
        return {q.prompt: q for q in Interview.objects.get(id=self.deal['interview']['_id']).questions.all()}

    def test_word_import_keeps_each_questions_identity_and_state(self):
        interview = Interview.objects.get(id=self.deal['interview']['_id'])
        before = {q.prompt: q for q in interview.questions.all()}
        legal = next(q for p, q in before.items() if 'legal name' in p.lower())
        staff = next(q for p, q in before.items() if 'employees' in p.lower())
        Question.objects.filter(id=legal.id).update(answer='Acme LLC', answer_state='confirmed', prefill_source='Broker edit')
        Question.objects.filter(id=staff.id).update(answer_state='not_applicable', na_reason='No employees')
        after = self.import_workbook(self.workbook_with({}))
        self.assertEqual({q.id for q in after.values()}, {q.id for q in before.values()})  # not recreated
        self.assertEqual((after[legal.prompt].answer, after[legal.prompt].answer_state), ('Acme LLC', 'confirmed'))
        self.assertEqual((after[staff.prompt].answer_state, after[staff.prompt].na_reason), ('not_applicable', 'No employees'))
        domains = next(q for p, q in after.items() if 'domains' in p.lower())
        self.assertTrue(domains.prefill_source.startswith('From intake'))  # an unchanged answer keeps its source

    def test_word_import_records_changed_answers_and_new_na(self):
        after = self.import_workbook(self.workbook_with({'legal name': 'Acme Supplies LLC, 1 Main St',
                                                         'employees': 'N/A - The owner runs it alone'}))
        legal = next(q for p, q in after.items() if 'legal name' in p.lower())
        staff = next(q for p, q in after.items() if 'employees' in p.lower())
        self.assertEqual((legal.answer, legal.answer_state, legal.prefill_source),
                         ('Acme Supplies LLC, 1 Main St', 'prefilled', 'Broker edit'))
        self.assertEqual((staff.answer_state, staff.na_reason), ('not_applicable', 'The owner runs it alone'))

    def test_import_rejects_non_docx(self):
        upload = SimpleUploadedFile('x.docx', b'not a word file')
        self.assertEqual(self.client.post(f'{self.url}/interview/import', {'file': upload}, **self.csrf()).status_code, 400)

    def test_suggestion_review(self):
        interview = Interview.objects.get(id=self.deal['interview']['_id'])
        suggestion = InterviewSuggestion.objects.create(interview=interview, text='We also own a patent', answer='US 123')
        response = self.send('post', f'{self.url}/suggestions/{suggestion.id}/review', {'decision': 'approved'})
        self.assertEqual(response.status_code, 200, response.content)
        texts = [q['text'] for q in response.json()['deal']['interview']['questions']]
        self.assertIn('We also own a patent', texts)
        again = self.send('post', f'{self.url}/suggestions/{suggestion.id}/review', {'decision': 'declined'})
        self.assertEqual(again.status_code, 409)

    def test_file_download_scoped(self):
        upload = SimpleUploadedFile('pnl.csv', b'Year,Revenue\n2024,100\n', content_type='text/csv')
        created = self.client.post(f'{self.url}/files', {'file': upload, 'category': 'financial'}, **self.csrf())
        self.assertEqual(created.status_code, 201, created.content)
        file_id = created.json()['file']['_id']
        response = self.client.get(f'{self.url}/files/{file_id}')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b''.join(response.streaming_content), b'Year,Revenue\n2024,100\n')
        self.sign_out()
        self.sign_in('other@example.com')
        self.assertEqual(self.client.get(f'{self.url}/files/{file_id}').status_code, 404)


class GeneratorUnitTest(ApiTestBase):
    def test_default_questions_without_library(self):
        from deals.models import Deal

        deal = Deal.objects.create(organization=self.wc, broker=self.broker, code='WC-9', company_name='Z', owner_name='O',
                                   owner_email='o@z.test', industry='Other', description='Widgets')
        interview = generate_initial(deal)
        self.assertGreater(interview.questions.count(), 5)
        self.assertEqual(interview.versions.count(), 1)
