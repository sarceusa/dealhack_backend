"""Buyer Q&A: "Draft answers with AI" (QNA-01). The AI fills only the empty answers from the approved CIM and key
figures; drafted answers stay "needs fact check" and carry an "AI draft" label until the broker edits them."""
from unittest import mock

from collateral import qa
from deals.models import Deal
from operations.ai import AiBlocked
from operations.models import AiCall, AuditEvent

from .tests_listing_writer import replying
from .tests_listings import ListingTestBase

SOURCE = 'AI draft from: approved CIM'


class QaDraftTest(ListingTestBase):
    def save(self, items):
        response = self.send('patch', f'{self.url}/qa', {'items': items})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['qa']['items']

    def draft(self):
        return self.send('post', f'{self.url}/qa/draft', {})

    def items(self):
        return self.client.get(f'{self.url}/qa').json()['qa']['items']

    def test_fills_only_the_empty_answers(self):
        self.approve_cim()
        self.save([{'question': 'Why do customers come back?', 'answer': 'Broker answer.', 'status': 'verified'},
                   {'question': 'How fast has revenue grown?', 'answer': ''},
                   {'question': 'Is there a patent?', 'answer': ''}])
        reply = {'answers': [{'index': 2, 'answer': 'Revenue grew 20% to $1.2M in 2025.'}, {'index': 3, 'answer': ''}]}
        with replying(reply, task='qa_draft'):
            response = self.draft()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn('1 answer', response.json()['notice'])
        first, second, third = response.json()['qa']['items']
        self.assertEqual((first['answer'], first['status']), ('Broker answer.', 'verified'))
        self.assertNotIn('source', first)
        self.assertEqual(second['answer'], 'Revenue grew 20% to $1.2M in 2025.')
        self.assertEqual((second['status'], second['source']), ('needs_check', SOURCE))
        self.assertEqual((third['answer'], third.get('source')), ('', None))
        self.assertTrue(AuditEvent.objects.filter(action='qa.ai_drafted', deal_id=self.deal['_id']).exists())

    def test_a_drafted_answer_needs_a_fact_check_before_approval(self):
        self.approve_cim()
        self.save([{'question': 'How fast has revenue grown?', 'answer': ''}])
        with replying({'answers': [{'index': 1, 'answer': 'Revenue grew 20% to $1.2M in 2025.'}]}, task='qa_draft'):
            self.assertEqual(self.draft().status_code, 200)
        refused = self.send('post', f'{self.url}/qa/approve')
        self.assertEqual(refused.status_code, 409)
        self.assertIn('needs a fact check', refused.json()['error'])
        items = self.items()
        items[0]['status'] = 'verified'
        self.save(items)
        self.assertEqual(self.send('post', f'{self.url}/qa/approve').status_code, 200)

    def test_a_figure_not_in_the_material_is_refused(self):
        self.approve_cim()
        self.save([{'question': 'What is the profit?', 'answer': ''}])
        with replying({'answers': [{'index': 1, 'answer': 'Profit was $9.9M in 2025.'}]}, task='qa_draft'):
            response = self.draft()
        self.assertEqual(response.status_code, 409)
        self.assertIn('could not be used', response.json()['error'])
        self.assertEqual(self.items()[0]['answer'], '')

    def test_a_leaking_answer_is_refused(self):
        self.approve_cim()
        self.save([{'question': 'Who runs the business?', 'answer': ''}])
        with replying({'answers': [{'index': 1, 'answer': 'Ann Owner runs Acme Supplies.'}]}, task='qa_draft'):
            response = self.draft()
        self.assertEqual(response.status_code, 409)
        self.assertIn('not anonymous', response.json()['error'])
        self.assertEqual(self.items()[0]['answer'], '')

    def test_an_answer_for_a_question_not_asked_is_refused(self):
        self.approve_cim()
        self.save([{'question': 'How fast has revenue grown?', 'answer': ''}])
        with replying({'answers': [{'index': 7, 'answer': 'Recurring revenue and loyal customers.'}]}, task='qa_draft'):
            response = self.draft()
        self.assertEqual(response.status_code, 409)

    def test_needs_an_approved_cim(self):
        self.save([{'question': 'How fast has revenue grown?', 'answer': ''}])
        response = self.draft()
        self.assertEqual(response.status_code, 409)
        self.assertIn('Approve the CIM first', response.json()['error'])

    def test_nothing_to_draft(self):
        self.approve_cim()
        self.save([{'question': 'Why do customers come back?', 'answer': 'Broker answer.'}])
        response = self.draft()
        self.assertEqual(response.status_code, 409)
        self.assertIn('already has an answer', response.json()['error'])

    def test_a_blocked_ai_returns_503(self):
        self.approve_cim()
        self.save([{'question': 'How fast has revenue grown?', 'answer': ''}])
        with mock.patch('collateral.qa_writer.ai_complete', side_effect=AiBlocked('Deal AI budget would be exceeded')):
            response = self.draft()
        self.assertEqual(response.status_code, 503)
        self.assertIn('budget', response.json()['error'])

    def test_the_label_goes_when_the_broker_edits_the_answer(self):
        self.approve_cim()
        self.save([{'question': 'How fast has revenue grown?', 'answer': ''},
                   {'question': 'Why do customers come back?', 'answer': ''}])
        reply = {'answers': [{'index': 1, 'answer': 'Revenue grew 20% to $1.2M in 2025.'},
                             {'index': 2, 'answer': 'Recurring revenue and loyal customers.'}]}
        with replying(reply, task='qa_draft'):
            items = self.draft().json()['qa']['items']
        items[0]['answer'] = 'Revenue grew 20% in 2025.'
        items[1]['status'] = 'verified'
        first, second = self.save(items)
        self.assertNotIn('source', first)
        self.assertEqual((second['source'], second['status']), (SOURCE, 'verified'))
        forged = self.save([{**first, 'source': SOURCE}, second])[0]  # the label cannot be set from the page
        self.assertNotIn('source', forged)

    def test_questions_go_in_batches_and_the_mock_drafts_from_the_cim(self):
        self.approve_cim()
        questions = [{'question': f'Question {n} about revenue growth?', 'answer': ''} for n in range(1, 21)]
        self.save(questions)
        response = self.draft()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(AiCall.objects.filter(task_type='qa_draft', succeeded=True).count(), 2)
        answers = [item['answer'] for item in response.json()['qa']['items']]
        self.assertTrue(all(answers), answers)
        self.assertTrue(all(item['source'] == SOURCE for item in response.json()['qa']['items']))

    def test_an_answer_saved_while_the_ai_drafts_is_kept(self):
        # Another tab saves while the AI works: the broker answers Q2 and deletes Q3. Their text stays; the AI's
        # answers go only into questions that are still there and still empty.
        self.approve_cim()
        self.save([{'question': 'How fast has revenue grown?', 'answer': ''},
                   {'question': 'Why do customers come back?', 'answer': ''},
                   {'question': 'Is there a patent?', 'answer': ''}])
        from collateral import qa_writer
        real = qa_writer.ai_complete

        def meanwhile(*args, **kwargs):
            first, second, _ = self.items()
            qa.save(Deal.objects.get(id=self.deal['_id']), {'items': [first, {**second, 'answer': 'Broker answer.'}]})
            return real(*args, **kwargs)
        reply = {'answers': [{'index': 1, 'answer': 'Revenue grew 20% to $1.2M in 2025.'},
                             {'index': 2, 'answer': 'Recurring revenue and loyal customers.'},
                             {'index': 3, 'answer': 'No patent is mentioned.'}]}
        with replying(reply, task='qa_draft'), mock.patch('collateral.qa_writer.ai_complete', side_effect=meanwhile):
            response = self.draft()
        self.assertEqual(response.status_code, 200, response.content)
        first, second = self.items()
        self.assertEqual((first['answer'], first['source']), ('Revenue grew 20% to $1.2M in 2025.', SOURCE))
        self.assertEqual(second['answer'], 'Broker answer.')
        self.assertNotIn('source', second)
        self.assertIn('1 answer', response.json()['notice'])

    def test_a_figure_only_the_question_gives_is_refused(self):
        # "Nothing is invented": a figure must come from the material, not from the buyer's question.
        self.approve_cim()
        self.save([{'question': 'Was 2025 revenue $3.2M?', 'answer': ''}])
        with replying({'answers': [{'index': 1, 'answer': 'Yes, 2025 revenue was $3.2M.'}]}, task='qa_draft'):
            response = self.draft()
        self.assertEqual(response.status_code, 409)
        self.assertIn('3.2', response.json()['error'])

    def test_a_year_the_question_names_may_be_repeated(self):
        self.approve_cim()
        self.save([{'question': 'How has revenue changed since 2019?', 'answer': ''}])
        with replying({'answers': [{'index': 1, 'answer': 'Since 2019 revenue grew to $1.2M in 2025.'}]}, task='qa_draft'):
            response = self.draft()
        self.assertEqual(response.status_code, 200, response.content)
