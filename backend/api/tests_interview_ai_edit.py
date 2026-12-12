"""The AI editing box of the broker's interview editor (Track A5).

The broker types an instruction ("add three questions on inventory"); the AI proposes changes to the outline (add,
update, remove, move, rename a section). It sees the outline only (short row ids, sections, kinds, question texts and
whether a row is answered), never an answer. The proposal comes back with the real row ids for the editor's preview;
nothing is saved: the broker applies what they keep and the editor's autosave saves it. A change that cannot be used
is left out with the reason; removing a row that has an answer is flagged, so the editor asks the broker to tick it."""
import json
from unittest import mock

from interviews.models import Interview, Question
from operations.ai import RATE_LIMITED, AiBlocked, MockProvider, OpenAICompatibleProvider

from .testing import ApiTestBase


def proposal(*operations, summary='Done.'):
    return json.dumps({'summary': summary, 'operations': list(operations)})


class AiEditTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal()
        self.url = f"/api/deals/{self.deal['_id']}"
        self.prompts = []
        # New interviews carry answers suggested from the intake; each test says which rows are answered.
        Question.objects.update(answer=None, answer_state='open')
        self.load()

    def load(self):
        self.rows = self.client.get(self.url).json()['deal']['interview']['questions']
        self.sections = list(dict.fromkeys(r['section'] for r in self.rows))

    def reply_with(self, text):
        """The AI's reply to the editing box (other AI tasks as usual); the prompts it gets are kept."""
        original = MockProvider.complete

        def complete(provider, model, system, prompt, task_type):
            if task_type == 'interview_edit':
                self.prompts.append(prompt)
                return text, 10, 10
            return original(provider, model, system, prompt, task_type)

        return mock.patch.object(MockProvider, 'complete', complete)

    def propose(self, instruction='Add a question about seasonality', status=200, **extra):
        response = self.send('post', f'{self.url}/interview/ai-edit', {'instruction': instruction, **extra})
        self.assertEqual(response.status_code, status, response.content)
        return response.json()

    def sent(self):
        return json.loads(self.prompts[-1].split('\n', 1)[1])

    def test_the_ai_sees_the_outline_but_never_an_answer(self):
        Question.objects.filter(id=self.rows[1]['_id']).update(answer='Revenue was 777,123 last year', answer_state='confirmed')
        with self.reply_with(proposal()):
            self.propose()
        payload = self.sent()
        self.assertEqual(payload['instruction'], 'Add a question about seasonality')
        self.assertEqual([s['name'] for s in payload['sections']], self.sections)
        rows = [r for s in payload['sections'] for r in s['rows']]
        self.assertEqual(len(rows), len(self.rows))
        self.assertEqual([r['id'] for r in rows[:3]], ['r1', 'r2', 'r3'])  # short ids, in document order
        self.assertEqual(rows[0]['text'], self.rows[0]['text'])
        self.assertEqual((rows[0]['answered'], rows[1]['answered']), (False, True))
        self.assertNotIn('777', self.prompts[-1])
        self.assertNotIn(self.rows[0]['_id'], self.prompts[-1])

    def test_the_proposal_comes_back_with_real_ids_and_nothing_is_saved(self):
        first, second, third = self.rows[0], self.rows[1], self.rows[2]
        Question.objects.filter(id=second['_id']).update(answer='Yes, two of them.')
        version = Interview.objects.get(deal_id=self.deal['_id']).version
        before = list(Question.objects.order_by('position').values_list('id', 'prompt', 'section_title'))
        reply = proposal(
            {'op': 'add', 'after': 'r1', 'section': first['section'], 'kind': 'question', 'text': 'How seasonal are your sales?'},
            {'op': 'update', 'id': 'r3', 'text': 'Who are your three largest suppliers?'},
            {'op': 'remove', 'id': 'r2'},
            {'op': 'move', 'id': 'r1', 'after': 'r3'},
            summary='Added a seasonality question and tidied the first section.')
        with self.reply_with(reply):
            body = self.propose()
        self.assertEqual(body['summary'], 'Added a seasonality question and tidied the first section.')
        self.assertEqual(body['operations'], [
            {'op': 'add', 'after': first['_id'], 'section': first['section'], 'kind': 'question',
             'text': 'How seasonal are your sales?'},
            {'op': 'update', 'id': third['_id'], 'text': 'Who are your three largest suppliers?', 'answered': False},
            {'op': 'remove', 'id': second['_id'], 'answered': True},
            {'op': 'move', 'id': first['_id'], 'after': third['_id'], 'section': third['section'], 'answered': False},
        ])
        self.assertEqual(body['dropped'], [])
        self.assertEqual(Interview.objects.get(deal_id=self.deal['_id']).version, version)
        self.assertEqual(list(Question.objects.order_by('position').values_list('id', 'prompt', 'section_title')), before)

    def test_changes_that_cannot_be_used_are_left_out_with_the_reason(self):
        reply = proposal(
            {'op': 'remove', 'id': 'r999'},
            {'op': 'rewrite', 'id': 'r1'},
            {'op': 'add', 'after': 'r1', 'kind': 'image', 'text': 'A photo of the warehouse'},
            {'op': 'update', 'id': 'r1', 'text': '  '},
            {'op': 'update', 'id': 'r2', 'text': 'What is your return rate?', 'answer': 'About 3%'},
            {'op': 'remove', 'id': 'r2'},
            {'op': 'add', 'after': 'r2', 'kind': 'table', 'text': 'List your suppliers.'})
        with self.reply_with(reply):
            body = self.propose()
        self.assertEqual([o['op'] for o in body['operations']], ['update', 'add'])
        self.assertNotIn('answer', body['operations'][0])  # the AI never writes answers
        self.assertEqual(body['operations'][1]['columns'], ['Item', 'Details'])  # a table gets columns to fill
        reasons = ' | '.join(body['dropped'])
        self.assertEqual(len(body['dropped']), 5, reasons)
        for words in ('not in the interview', 'rewrite', 'questions, notes and tables', 'no text', 'second change'):
            self.assertIn(words, reasons)

    def test_at_most_twenty_removals_at_a_time(self):
        last = Question.objects.order_by('-position').first()
        for n in range(1, 11):
            Question.objects.create(interview=last.interview, section_title=last.section_title, prompt=f'Extra question {n}?',
                                    section_position=last.section_position, position=last.position + n)
        self.load()
        self.assertGreater(len(self.rows), 25)
        with self.reply_with(proposal(*({'op': 'remove', 'id': f'r{n}'} for n in range(1, 26)))):
            body = self.propose('Remove the first 25 questions')
        self.assertEqual(len(body['operations']), 20)
        self.assertEqual(len(body['dropped']), 1)
        self.assertIn('5 more removals', body['dropped'][0])

    def test_a_chosen_section_limits_the_changes(self):
        chosen, other = self.sections[0], self.sections[1]
        inside = next(i for i, r in enumerate(self.rows) if r['section'] == chosen)
        outside = next(i for i, r in enumerate(self.rows) if r['section'] == other)
        reply = proposal(
            {'op': 'update', 'id': f'r{outside + 1}', 'text': 'Changed elsewhere?'},
            {'op': 'add', 'after': f'r{outside + 1}', 'kind': 'note', 'text': 'A note elsewhere.'},
            {'op': 'rename_section', 'from': other, 'to': 'Renamed elsewhere'},
            {'op': 'update', 'id': f'r{inside + 1}', 'text': 'Changed here?'},
            {'op': 'rename_section', 'from': chosen, 'to': 'About the business'})
        with self.reply_with(reply):
            body = self.propose('Tidy this section', section=chosen)
        self.assertEqual(self.sent()['focusSection'], chosen)
        self.assertEqual(body['operations'], [
            {'op': 'update', 'id': self.rows[inside]['_id'], 'text': 'Changed here?', 'answered': False},
            {'op': 'rename_section', 'from': chosen, 'to': 'About the business'}])
        self.assertEqual(len(body['dropped']), 3)
        self.assertTrue(all(chosen in reason for reason in body['dropped']), body['dropped'])

    def test_the_box_needs_an_instruction_a_known_section_and_an_open_interview(self):
        self.propose('   ', status=400)
        self.propose('Add a question', section='No such section', status=400)
        Interview.objects.filter(deal_id=self.deal['_id']).update(status=Interview.Status.SUBMITTED)
        self.propose(status=409)

    def test_the_broker_is_told_when_the_ai_cannot_run_or_its_reply_is_unusable(self):
        with mock.patch('interviews.ai_edit.ai_complete', side_effect=AiBlocked(RATE_LIMITED)):
            body = self.propose(status=503)
        self.assertIn('rate limit', body['error'])
        with self.reply_with('Sorry, I cannot help with that.'):
            body = self.propose(status=502)
        self.assertIn('could not be used', body['error'])

    def test_the_development_stand_in_adds_one_question_at_the_end_of_the_section(self):
        chosen = self.sections[1]
        last = [r for r in self.rows if r['section'] == chosen][-1]
        body = self.propose('ask about seasonality', section=chosen)
        self.assertEqual(body['operations'], [{'op': 'add', 'after': last['_id'], 'section': chosen, 'kind': 'question',
                                               'text': 'Ask about seasonality?'}])
        self.assertIn('interview_edit', OpenAICompatibleProvider.MAX_TOKENS)

    def test_new_questions_go_where_their_topic_belongs(self):
        # Seen with a real model: inventory questions added to "General Information" rather than "Operations".
        from interviews.ai_edit import SYSTEM

        self.assertIn('in the section its topic belongs to', SYSTEM)
