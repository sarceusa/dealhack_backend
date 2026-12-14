"""INT-05: the Editor Agent's review of a Seller Interview (interviews/editorial.py).

Code checks (repeated questions, formatting, figures not in the material) and the AI pass (task
interview_editor_review) store advisory findings on the interview's questions. The broker marks each one Fixed or
dismisses it; none of them stops approving or sending the interview. Jobs run inline in tests and the AI is the
MockProvider unless a test replaces its reply.
"""
import json
import re
import uuid
from unittest import mock

from django.db import IntegrityError, transaction
from django.test import SimpleTestCase

from collateral.models import ReviewItem
from interviews import editorial
from interviews.library import normalize_prompt
from interviews.models import Interview, Question
from interviews.services import TAILORED_SECTION, _library_rows
from operations.ai import AiBlocked, MockProvider
from operations.models import AiCall, Job

from .testing import ApiTestBase
from .tests_interview_ai import SUMMIT

AI_DRAFT = 'AI draft from: business description'


def editor_replies(findings_for):
    """MockProvider answering the editor's task with {"findings": findings_for(ids)}, ids being the question ids the
    prompt lists ([q1] ...); every other task is answered as usual."""
    original = MockProvider.complete

    def complete(self, model, system, prompt, task_type, *args, **kwargs):
        if task_type == editorial.TASK:
            return json.dumps({'findings': findings_for(re.findall(r'^\[(q\d+)\]', prompt, re.M))}), 10, 10
        return original(self, model, system, prompt, task_type, *args, **kwargs)
    return mock.patch.object(MockProvider, 'complete', complete)


class InterviewEditorialTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        deal = self.create_deal(**SUMMIT)
        self.url = f"/api/deals/{deal['_id']}"
        self.interview = Interview.objects.get(deal_id=deal['_id'])
        self.added = 0

    def add(self, prompt, **fields):
        """A question in an extra AI section at the end of the interview."""
        self.added += 1
        return Question.objects.create(interview=self.interview, section_title=TAILORED_SECTION, section_position=99,
                                       position=self.added, prompt=prompt, **fields)

    def run_review(self, status=200):
        response = self.send('post', f'{self.url}/interview/review')
        self.assertEqual(response.status_code, status, response.content)
        return response.json()

    def editorial(self):
        return self.client.get(self.url).json()['deal']['interview']['editorial']

    def findings(self, question=None):
        rows = ReviewItem.objects.filter(interview=self.interview, kind='finding')
        return rows.filter(question=question) if question is not None else rows

    def checks(self, question):
        return sorted((f.severity, f.check_type) for f in self.findings(question))

    def mark(self, finding, status):
        return self.send('patch', f'{self.url}/interview/review/{finding.id}', {'status': status})

    # ---- when it runs ------------------------------------------------------------------------

    def test_drafting_the_ai_suggestions_runs_the_review_of_the_new_version(self):
        job = Job.objects.get(kind=editorial.KIND)
        self.assertEqual(job.status, 'succeeded')
        self.assertEqual(job.checkpoint['interview_id'], str(self.interview.id))
        self.assertTrue(AiCall.objects.filter(task_type=editorial.TASK, agent=editorial.AGENT).exists())
        state = self.editorial()
        self.assertEqual(state['state'], 'done')
        self.assertTrue(state['canRun'])

    def test_the_review_runs_only_while_the_interview_can_be_edited(self):
        self.assertEqual(self.send('post', f'{self.url}/interview/approve').status_code, 200)
        self.assertIn('before the interview is approved', self.run_review(409)['error'])
        self.assertFalse(self.editorial()['canRun'])

    def test_the_review_waits_for_the_ai_suggestions_to_finish(self):
        with mock.patch('interviews.prefill.busy', return_value=True):
            self.assertIn('AI suggestions', self.run_review(409)['error'])

    # ---- code checks -------------------------------------------------------------------------

    def test_a_question_that_repeats_another_is_reported_on_the_later_copy(self):
        library = self.interview.questions.filter(kind='question', section_position__lt=99).order_by(
            'section_position', 'position').first()
        copy = self.add(library.prompt)
        near = self.add('Which suppliers provide the products the company sells?')
        nearer = self.add('Which suppliers provide the products that the company sells?')
        self.run_review()
        repeats = [f for f in self.findings(copy) if 'repeats' in f.message.lower()]
        self.assertEqual([(f.severity, f.check_type) for f in repeats], [('major', 'editorial')])
        self.assertFalse(self.findings(library).exists())
        self.assertEqual(self.checks(near), [])
        self.assertEqual(self.checks(nearer), [('minor', 'editorial')])

    def test_formatting_is_checked_on_questions_the_library_did_not_supply(self):
        placeholder = self.add('What was the revenue of [Company Name] in 2024?')
        two = self.add('Who are your main suppliers? How long have you worked with them?')
        joined = self.add('What do you sell and how do you price it?')
        long_ = self.add('What ' + 'very ' * 70 + 'long question is this?')
        lower = self.add('how many people work in the warehouse')
        fine = self.add('Which channels bring in most of your sales?')
        self.run_review()
        self.assertEqual(self.checks(placeholder), [('major', 'format')])
        self.assertEqual(self.checks(two), [('minor', 'format')])
        self.assertEqual(self.checks(joined), [('minor', 'format')])
        self.assertEqual(self.checks(long_), [('minor', 'format')])
        self.assertEqual(self.checks(lower), [('minor', 'format')])
        self.assertEqual(self.checks(fine), [])

    def test_library_questions_keep_the_clients_wording(self):
        added = self.add('Which channels bring in most of your sales?')
        with mock.patch.object(editorial, 'LONG_QUESTION', 10):  # every question is now "too long"
            self.run_review()
        flagged = set(self.findings().filter(check_type='format').values_list('question_id', flat=True))
        library = {normalize_prompt(p) for _section, p, _source in _library_rows(self.interview.deal.industry)}
        self.assertIn(added.id, flagged)
        self.assertFalse([q.prompt for q in Question.objects.filter(id__in=flagged) if normalize_prompt(q.prompt) in library])

    def test_an_ai_drafted_answer_with_a_figure_not_in_the_material_is_reported(self):
        unsupported = self.add('What was revenue last year?', answer='Revenue was $9,876,543 last year.',
                               answer_state='prefilled', prefill_source=AI_DRAFT)
        supported = self.add('How many SKUs are active?', answer='47 active SKUs.', answer_state='prefilled',
                             prefill_source=AI_DRAFT)
        confirmed = self.add('How many staff do you have?', answer='12 staff.', answer_state='confirmed',
                             prefill_source=AI_DRAFT)
        self.run_review()
        [finding] = self.findings(unsupported)
        self.assertEqual((finding.severity, finding.check_type), ('major', 'editorial'))
        self.assertIn('9,876,543', finding.message)
        self.assertEqual(self.checks(supported), [])
        self.assertEqual(self.checks(confirmed), [])  # the seller's or broker's confirmed answer is theirs

    # ---- the AI pass -------------------------------------------------------------------------

    def test_ai_findings_are_stored_on_their_questions(self):
        reply = {'severity': 'minor', 'problem': 'The section never asks about returns.',
                 'fix': 'Add: What is your return rate?'}
        before = AiCall.objects.filter(task_type=editorial.TASK, succeeded=True).count()
        with editor_replies(lambda ids: [{'question': ids[0], **reply}]):
            self.run_review()
        first = self.interview.questions.filter(kind='question').order_by('section_position', 'position').first()
        [finding] = self.findings(first).filter(category=editorial.CATEGORY)
        self.assertEqual((finding.severity, finding.check_type), ('minor', 'editorial'))
        shown = next(f for f in self.editorial()['findings'] if f['_id'] == str(finding.id))
        self.assertEqual((shown['message'], shown['fix'], shown['source'], shown['questionId']),
                         (reply['problem'], reply['fix'], 'editor', str(first.id)))
        calls = AiCall.objects.filter(task_type=editorial.TASK, succeeded=True).count() - before
        self.assertGreater(calls, 1)  # two sections per call
        self.assertEqual(self.findings().filter(category=editorial.CATEGORY).count(), calls)  # one per batch

    def test_an_unusable_editor_reply_is_rejected_and_the_code_findings_are_kept(self):
        bad = self.add('how many people work in the warehouse')
        with editor_replies(lambda ids: [{'question': 'q9999', 'severity': 'major', 'problem': 'x', 'fix': 'y'}]):
            self.run_review()
        self.assertFalse(self.findings().filter(category=editorial.CATEGORY).exists())
        self.assertTrue(self.findings(bad).exists())
        self.assertIn('could not be reviewed', self.editorial()['message'])

    def test_a_blocked_ai_keeps_the_code_findings_and_says_the_ai_review_did_not_run(self):
        bad = self.add('how many people work in the warehouse')
        with mock.patch('interviews.editorial.ai_complete', side_effect=AiBlocked('No approved AI provider is set up.')):
            self.run_review()
        state = self.editorial()
        self.assertEqual(state['state'], 'done')
        self.assertIn('No approved AI provider is set up', state['message'])
        self.assertTrue(self.findings(bad).exists())

    # ---- the broker's decisions --------------------------------------------------------------

    def test_the_broker_marks_findings_fixed_or_dismisses_them(self):
        a = self.add('how many people work in the warehouse')
        b = self.add('Who are your main suppliers? How long have you worked with them?')
        self.run_review()
        fa, fb = self.findings(a).get(), self.findings(b).get()
        self.assertEqual(self.mark(fa, 'fixed').status_code, 200)
        self.assertEqual(self.mark(fb, 'dismissed').status_code, 200)
        fa.refresh_from_db()
        fb.refresh_from_db()
        self.assertEqual((fa.status, fb.status, fb.waived_by), ('fixed', 'waived', self.broker))
        shown = {f['_id']: f['status'] for f in self.editorial()['findings']}
        self.assertEqual((shown[str(fa.id)], shown[str(fb.id)]), ('fixed', 'dismissed'))
        self.assertEqual(self.mark(fb, 'open').status_code, 200)
        fb.refresh_from_db()
        self.assertEqual((fb.status, fb.waived_by), ('open', None))
        self.assertEqual(self.mark(fa, 'waived').status_code, 400)

    def test_a_finding_of_another_deal_cannot_be_changed(self):
        mine = self.add('how many people work in the warehouse')
        self.run_review()
        finding = self.findings(mine).get()
        other = self.create_deal(**{**SUMMIT, 'companyName': 'Other Fitness Co'})
        response = self.send('patch', f"/api/deals/{other['_id']}/interview/review/{finding.id}", {'status': 'fixed'})
        self.assertEqual(response.status_code, 404)

    def test_running_again_replaces_the_open_findings_and_keeps_dismissed_ones_quiet(self):
        a = self.add('how many people work in the warehouse')
        b = self.add('Who are your main suppliers? How long have you worked with them?')
        self.run_review()
        self.mark(self.findings(b).get(), 'dismissed')
        self.run_review()
        self.assertEqual(self.findings(a).count(), 1)
        self.assertEqual(list(self.findings(b).values_list('status', flat=True)), ['waived'])
        Question.objects.filter(id=a.id).update(prompt='How many people work in the warehouse?')
        self.run_review()
        self.assertFalse(self.findings(a).exists())

    def test_a_finding_whose_question_was_removed_is_not_listed(self):
        a = self.add('how many people work in the warehouse')
        self.run_review()
        finding = self.findings(a).get()
        a.delete()
        self.assertNotIn(str(finding.id), [f['_id'] for f in self.editorial()['findings']])

    def test_open_findings_never_block_approval_or_sending(self):
        placeholder = self.add('What was the revenue of [Company Name] in 2024?')
        self.run_review()
        self.assertTrue(self.findings(placeholder).filter(severity='major', status='open').exists())
        self.assertEqual(self.send('post', f'{self.url}/interview/approve').status_code, 200)
        response = self.send('post', f'{self.url}/interview/invite')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()['sellerUrl'])

    def test_a_finding_belongs_to_one_document_and_a_question_to_its_interview(self):
        question = self.add('Which channels bring in most of your sales?')
        base = {'deal_id': self.interview.deal_id, 'kind': 'finding', 'check_type': 'format', 'severity': 'minor',
                'message': 'x'}
        with self.assertRaises(IntegrityError), transaction.atomic():
            ReviewItem.objects.create(**base, interview=self.interview, cim_id=uuid.uuid4())
        with self.assertRaises(IntegrityError), transaction.atomic():
            ReviewItem.objects.create(**base, question=question)


class ReplyCheckTest(SimpleTestCase):
    def test_the_editors_reply_must_name_its_questions_and_say_what_to_fix(self):
        ids = {'q1', 'q2'}
        good = {'findings': [{'question': 'q1', 'severity': 'major', 'problem': 'Repeats 1.2.', 'fix': 'Remove it.'}]}
        self.assertIsNone(editorial.reply_problem(json.dumps(good), ids))
        self.assertIsNone(editorial.reply_problem('{"findings": []}', ids))
        wrong = [
            ('not json', 'not valid JSON'),
            ('{"notes": []}', 'expected {"findings"'),
            (json.dumps({'findings': [{**good['findings'][0], 'question': 'q7'}]}), 'q7'),
            (json.dumps({'findings': [{**good['findings'][0], 'severity': 'critical'}]}), 'severity'),
            (json.dumps({'findings': [{**good['findings'][0], 'fix': ' '}]}), '"fix"'),
            (json.dumps({'findings': [good['findings'][0]] * (editorial.MAX_FINDINGS_PER_CALL + 1)}), 'at most'),
        ]
        for reply, expected in wrong:
            with self.subTest(reply=reply):
                self.assertIn(expected, editorial.reply_problem(reply, ids))
