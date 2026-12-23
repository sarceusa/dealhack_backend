"""AI suggestions for a new Seller Interview: tailoring + prefill job, its safety filters, Regenerate and retry.

The AI call is replaced by a fake that answers chosen questions, so the tests check what the code keeps and
drops, not what a model writes. Jobs run inline in tests (JOBS_INLINE, no background thread).
"""
import json
import re
from contextlib import ExitStack
from datetime import timedelta
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone

from interviews.models import Interview, Question
from operations.ai import AiBlocked, AiRejected
from operations.models import Job

from .testing import ApiTestBase

DESCRIPTION = ('Summit Performance Products sells 47 active SKUs of fitness gear through Amazon, Shopify and wholesale '
               'accounts. Products come from third-party suppliers in Asia. Profitable since 2019.')
SUMMIT = {'companyName': 'Summit Performance Products', 'description': DESCRIPTION,
          'firstCall': {'transcript': '', 'summary': '', 'link': '', 'notes': 'Owner works about 20 hours a week.'}}


def refs(prompt):
    """{'q1': 'question text', ...} from the prefill prompt."""
    return dict(re.findall(r'^(q\d+): (.*)$', prompt, re.M))


def answer_for(answers_by_keyword):
    """Fake ai_complete for 'interview_prefill': answers the questions whose text contains a keyword."""
    def fake(task_type, prompt, **kwargs):
        rows = []
        for ref, text in refs(prompt).items():
            for keyword, (answer, source) in answers_by_keyword.items():
                if keyword in text.lower():
                    rows.append({'id': ref, 'answer': answer, 'source': source})
        rows.append({'id': 'q999', 'answer': 'Not a question in this batch.', 'source': 'intake'})
        return json.dumps({'answers': rows})
    return fake


def items(prompt):
    """{'a1': (question, answer), ...} from the fit-check prompt."""
    return {ref: (question, answer)
            for ref, question, answer in re.findall(r'^(a\d+): QUESTION: (.*)\n\s+ANSWER: (.*)$', prompt, re.M)}


def keep_all(task_type, prompt, **kwargs):
    """Fake fit check: every suggestion answers its question."""
    return json.dumps({'verdicts': {ref: True for ref in items(prompt)}})


def with_check(fake, check=keep_all):
    """Fake ai_complete: the fit check ('interview_check') goes to `check`, every other call to `fake`."""
    def route(task_type, prompt, **kwargs):
        return (check if task_type == 'interview_check' else fake)(task_type, prompt, **kwargs)
    return route


GOOD = {
    'suppliers': ('Products come from third-party suppliers in Asia.', 'description'),
    'hours per week': ('About 20 hours a week.', 'first_call'),
    'marketing channels': ('Amazon, Shopify and wholesale accounts drive sales.', 'description'),
    'founded': ('Founded in 2015 by the current owner.', 'description'),  # 2015 is not in the material: dropped
    'top customers': (DESCRIPTION, 'description'),  # the same text the products question already holds: dropped
}

# Research at deal creation (deals.auto_research), with a fake website and fake AI replies.
SITE = {'pages': [{'url': 'https://acme.test/', 'title': 'Summit Performance Products',
                   'text': 'Every order ships from our Denver warehouse within 2 days.'}], 'error': ''}
WAREHOUSE = 'Orders ship from the Denver warehouse within 2 days.'
GYMS = 'Home gym equipment sales rose 12% in 2024.'
RESEARCH_REPLIES = {
    'research_website': {'findings': [{'topic': 'model', 'statement': WAREHOUSE, 'url': 'https://acme.test/',
                                       'quote': 'Every order ships from our Denver warehouse within 2 days.'}],
                         'topics': ['home fitness equipment']},
    'research_industry': {'reply': json.dumps({'findings': [{'topic': 'market', 'statement': GYMS,
                                                             'quote': 'Home gym equipment sales rose 12% in 2024',
                                                             'url': 'https://market.test/gyms'}]}),
                          'pages': [{'url': 'https://market.test/gyms',
                                     'text': 'Home gym equipment sales rose 12% in 2024 as more people trained at home.'}]},
}


def recorded(calls, fake):
    """`fake`, with each call's task and prompt added to `calls` (to check what ran, in which order, with what)."""
    def route(task_type, prompt, **kwargs):
        calls.append((task_type, prompt))
        return fake(task_type, prompt, **kwargs)
    return route


def replies(answers):
    """Fake ai_complete returning answers[task_type] as JSON."""
    return lambda task_type, prompt, **kwargs: json.dumps(answers[task_type])


class InterviewAiTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()

    def create(self, fake=None, check=keep_all, **changes):
        with mock.patch('interviews.prefill.ai_complete', side_effect=with_check(fake or answer_for({}), check)):
            deal = self.create_deal(**{**SUMMIT, **changes})
        self.url = f"/api/deals/{deal['_id']}"
        self.interview = Interview.objects.get(deal_id=deal['_id'])
        return deal

    def question(self, keyword):
        return next(q for q in self.interview.questions.all() if keyword in q.prompt.lower())

    def job(self):
        return Job.objects.filter(kind='interview_ai').order_by('-created_at').first()

    def test_rule_prefill_uses_intake_facts_once_and_never_guesses_the_owner(self):
        self.create()
        answers = [q.answer for q in self.interview.questions.all() if q.answer]
        self.assertEqual(self.question('domains').answer, 'acme.test')
        self.assertTrue(self.question('domains').prefill_source.startswith('From intake'))
        self.assertEqual(answers.count(DESCRIPTION), 1)
        self.assertNotIn('Ann Owner', answers)

    def test_ai_suggestions_fill_open_questions_and_unsupported_ones_are_dropped(self):
        self.create(answer_for(GOOD))
        suppliers = self.question('suppliers')
        self.assertEqual((suppliers.answer, suppliers.answer_state), ('Products come from third-party suppliers in Asia.', 'prefilled'))
        self.assertTrue(suppliers.prefill_source.startswith('AI draft from:'))
        self.assertIn('business description', suppliers.prefill_source)
        self.assertIn('first-call notes', self.question('hours per week').prefill_source)
        self.assertTrue(self.question('marketing channels').answer)
        self.assertIsNone(self.question('founded').answer)
        self.assertIsNone(self.question('top customers').answer)
        job = self.job()
        self.assertEqual(job.status, 'succeeded')
        # dropped: 'founded', 'top customers' and the fake's unknown id q999 once per batch
        self.assertEqual((job.checkpoint['prefilled'], job.checkpoint['dropped']), (3, 2 + job.checkpoint['total']))

    def test_answers_entered_while_the_ai_runs_are_never_overwritten(self):
        def broker_types_first(task_type, prompt, **kwargs):
            Question.objects.filter(interview__deal__company_name='Summit Performance Products',
                                    prompt__icontains='suppliers').update(answer='Typed by the broker', prefill_source='Broker edit',
                                                                         answer_state='prefilled')
            return answer_for(GOOD)(task_type, prompt)

        self.create(broker_types_first)
        self.assertEqual(self.question('suppliers').answer, 'Typed by the broker')

    def test_blocked_ai_blocks_the_job_and_keeps_the_intake_prefills(self):
        self.create(mock.Mock(side_effect=AiBlocked("OpenAI's rate limit was reached.")))
        job = self.job()
        self.assertEqual(job.status, 'blocked')
        self.assertIn('rate limit', job.error)
        self.assertEqual(self.question('domains').answer, 'acme.test')

    def test_the_broker_is_told_once_when_the_suggestions_are_ready(self):
        from operations.models import Notification

        self.create(answer_for(GOOD))
        ready = Notification.objects.filter(user=self.broker, event__action='interview.ai_ready')
        self.assertEqual(ready.count(), 1)
        self.assertEqual(ready.get().title, 'The seller interview is ready to review')
        self.assertNotIn('by the seller', ready.get().detail)
        self.assertTrue(ready.get().link.endswith('?step=2'))

    def test_the_broker_is_told_when_the_suggestions_stop(self):
        from operations.models import Notification

        self.create(mock.Mock(side_effect=AiBlocked("OpenAI's rate limit was reached.")))
        stopped = Notification.objects.filter(user=self.broker, event__action='interview.ai_stopped')
        self.assertEqual(stopped.count(), 1)
        self.assertFalse(Notification.objects.filter(event__action='interview.ai_ready').exists())

    def test_tailoring_failure_does_not_stop_the_suggestions(self):
        with mock.patch('interviews.tailoring.ai_complete', side_effect=AiBlocked('tailoring unavailable')):
            self.create(answer_for(GOOD))
        job = self.job()
        self.assertEqual(job.status, 'succeeded')
        self.assertIn('tailoring unavailable', job.checkpoint['message'])
        self.assertTrue(self.question('suppliers').answer)

    def researching(self, calls, tailored=None):
        """Research switched on (as with a real AI provider), with a fake website and fake research replies;
        `tailored` is the tailoring reply ({"company": [...], "industry": [...]}). Calls are recorded in `calls`."""
        stack = ExitStack()
        stack.enter_context(mock.patch('deals.auto_research.enabled', return_value=True))
        self.read = stack.enter_context(mock.patch('deals.auto_research.read_site', return_value=SITE))
        stack.enter_context(mock.patch('deals.auto_research.ai_complete',
                                       side_effect=recorded(calls, replies(RESEARCH_REPLIES))))
        if tailored is not None:
            stack.enter_context(mock.patch('interviews.tailoring.ai_complete', side_effect=recorded(
                calls, replies({'interview_tailoring': tailored}))))
        return stack

    def test_research_runs_first_and_its_company_facts_feed_the_suggested_answers(self):
        calls = []
        own_warehouse = ('We ship every order from our own warehouse in Denver.', 'research')
        with self.researching(calls):
            self.create(recorded(calls, answer_for({'daily operations': own_warehouse})))
        self.assertEqual([task for task, _ in calls][:2], ['research_website', 'research_industry'])
        prefill_prompt = next(prompt for task, prompt in calls if task == 'interview_prefill')
        self.assertIn('[research]', prefill_prompt)
        self.assertIn(WAREHOUSE, prefill_prompt)
        self.assertNotIn(GYMS, prefill_prompt)  # facts about the industry are not answers about the company
        warehouse = self.question('daily operations')
        self.assertEqual((warehouse.answer, warehouse.answer_state, warehouse.prefill_source),
                         (own_warehouse[0], 'prefilled', 'AI draft from: company website'))
        job = self.job()
        self.assertEqual((job.status, job.checkpoint['research']['website'], job.checkpoint['research']['industry']),
                         ('succeeded', 1, 1))
        self.assertTrue(job.checkpoint['message'].startswith(
            'Research found 1 fact on the company website and 1 on the industry and market'), job.checkpoint['message'])

    def test_industry_specific_questions_are_added_from_the_research(self):
        calls = []
        tailored = {'company': ['Which retailers carry your products today?'],
                    'industry': ['How has demand for home gym equipment changed for you?',
                                 'Which competitors do you meet most often?']}
        with self.researching(calls, tailored):
            self.create()
        prompt = next(prompt for task, prompt in calls if task == 'interview_tailoring')
        self.assertIn(GYMS, prompt)
        self.assertIn(WAREHOUSE, prompt)
        self.assertIn('industry-specific', prompt)
        company = list(self.interview.questions.filter(section_title='Company-Specific Questions'))
        industry = list(self.interview.questions.filter(section_title='Industry-Specific Questions'))
        self.assertEqual([q.prompt for q in company], tailored['company'])
        self.assertEqual([q.prompt for q in industry], tailored['industry'])
        last_library_section = self.interview.questions.exclude(
            section_title__in=['Company-Specific Questions', 'Industry-Specific Questions']).last().section_position
        self.assertEqual((company[0].section_position, industry[0].section_position),
                         (last_library_section + 1, last_library_section + 2))
        self.assertFalse(any(q.is_required for q in company + industry))
        self.assertIn('Added 1 company-specific question and 2 industry-specific questions.',
                      self.job().checkpoint['message'])

    def test_regenerate_keeps_answered_industry_questions_and_never_researches_twice(self):
        calls = []
        tailored = {'company': ['Which retailers carry your products today?'],
                    'industry': ['Which competitors do you meet most often?']}
        with self.researching(calls, tailored):
            self.create()
            Question.objects.filter(interview=self.interview, section_title='Industry-Specific Questions').update(
                answer='Mostly two national brands.', prefill_source='Broker edit', answer_state='prefilled')
            with mock.patch('interviews.prefill.ai_complete', side_effect=with_check(answer_for({}))):
                self.assertEqual(self.send('post', f'{self.url}/interview/regenerate').status_code, 200)
        self.assertEqual(self.read.call_count, 1)
        self.assertEqual([task for task, _ in calls].count('research_industry'), 3)  # the facts, then the sales and the surveys to compare: once each
        industry = list(self.interview.questions.filter(section_title='Industry-Specific Questions'))
        self.assertEqual([(q.prompt, q.answer) for q in industry],
                         [('Which competitors do you meet most often?', 'Mostly two national brands.')])
        company = list(self.interview.questions.filter(section_title='Company-Specific Questions'))
        self.assertEqual([q.prompt for q in company], tailored['company'])
        self.assertLess(company[0].section_position, industry[0].section_position)

    def test_a_research_failure_never_stops_the_suggestions(self):
        with mock.patch('deals.auto_research.enabled', return_value=True), \
                mock.patch('deals.auto_research.read_site', side_effect=RuntimeError('parser crashed')), \
                self.assertLogs('interviews.prefill', 'ERROR'):
            self.create(answer_for(GOOD))
        job = self.job()
        self.assertEqual(job.status, 'succeeded')
        self.assertTrue(self.question('suppliers').answer)
        self.assertIn('Research could not be completed', job.checkpoint['message'])

    def test_no_research_on_the_development_stand_in(self):
        with mock.patch('deals.auto_research.read_site') as read:
            self.create(answer_for(GOOD))
        read.assert_not_called()
        self.assertNotIn('research', self.job().checkpoint)
        self.assertFalse(self.interview.deal.research_items.exists())
        research = self.client.get(f'{self.url}/research').json()['research']
        self.assertFalse(research['auto']['enabled'])
        self.assertTrue(all(t['status'].startswith('Pending: no research service') for t in research['topics']
                            if t['key'] in ('market', 'growth')))

    def test_research_findings_show_in_research_and_context_with_their_quotes(self):
        with self.researching([]):
            self.create()
            research = self.client.get(f'{self.url}/research').json()['research']
        topics = {t['key']: t for t in research['topics']}
        finding = topics['model']['findings'][0]
        self.assertEqual((finding['finding'], finding['quote'], finding['source'], finding['by'], finding['verified']),
                         (WAREHOUSE, 'Every order ships from our Denver warehouse within 2 days.', 'https://acme.test/',
                          'AI research', False))
        self.assertEqual(topics['model']['status'], 'Sourced, awaiting verification')
        self.assertEqual(topics['market']['findings'][0]['finding'], GYMS)
        self.assertEqual(topics['growth']['status'], 'Pending: research found nothing on this; add findings by hand')
        auto = research['auto']
        self.assertTrue(auto['enabled'])
        self.assertEqual((auto['website']['site'], auto['website']['found']), ('acme.test', 1))
        self.assertEqual((auto['industry']['topics'], auto['industry']['found']), (['home fitness equipment'], 1))

    def test_regenerate_drops_automatic_answers_keeps_human_ones_and_queues_ai_again(self):
        self.create(answer_for(GOOD))
        hours = self.question('hours per week')
        hours.answer_state = 'confirmed'
        hours.save()
        Question.objects.filter(id=self.question('legal name').id).update(answer='Summit LLC', prefill_source='Broker edit',
                                                                           answer_state='prefilled')
        with mock.patch('interviews.prefill.ai_complete', side_effect=with_check(answer_for({}))):
            r = self.send('post', f'{self.url}/interview/regenerate')
        self.assertEqual(r.status_code, 200, r.content)
        self.interview.refresh_from_db()
        self.assertIsNone(self.question('suppliers').answer)  # AI draft dropped, the new run suggested nothing
        self.assertEqual(self.question('hours per week').answer, 'About 20 hours a week.')  # confirmed: kept
        self.assertEqual(self.question('legal name').answer, 'Summit LLC')  # typed by the broker: kept
        self.assertEqual(self.question('domains').answer, 'acme.test')  # intake fact re-applied
        self.assertEqual(Job.objects.filter(kind='interview_ai').count(), 2)

    def test_regenerate_keeps_answered_company_specific_questions(self):
        self.create()
        tailored = list(self.interview.questions.filter(section_title='Company-Specific Questions'))
        Question.objects.filter(id=tailored[0].id).update(answer='Our own brand', prefill_source='Broker edit',
                                                          answer_state='prefilled')
        with mock.patch('interviews.prefill.ai_complete', side_effect=with_check(answer_for({}))):
            self.assertEqual(self.send('post', f'{self.url}/interview/regenerate').status_code, 200)
        section = self.interview.questions.filter(section_title='Company-Specific Questions')
        self.assertEqual(section.filter(answer='Our own brand').count(), 1)
        self.assertEqual(sorted(q.prompt for q in section), sorted(q.prompt for q in tailored))  # each one once
        self.assertEqual(len({q.section_position for q in section}), 1)

    def test_try_again_queues_a_new_job_after_a_block(self):
        self.create(mock.Mock(side_effect=AiBlocked('rate limit')))
        with mock.patch('interviews.prefill.ai_complete', side_effect=with_check(answer_for(GOOD))):
            r = self.send('post', f'{self.url}/interview/ai')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.job().status, 'succeeded')
        self.assertTrue(self.question('suppliers').answer)

    def test_editor_sees_ai_progress_and_where_each_answer_came_from(self):
        self.create(answer_for(GOOD))
        interview = self.client.get(self.url).json()['deal']['interview']
        ai = interview['ai']
        self.assertEqual((ai['state'], ai['added'], ai['prefilled']), ('done', 4, 3))
        self.assertIn('3 suggested answers', ai['message'])
        self.assertTrue(ai['canRetry'])
        by_text = {q['text']: q for q in interview['questions']}
        suppliers = next(q for t, q in by_text.items() if 'suppliers' in t.lower())
        self.assertTrue(suppliers['prefillSource'].startswith('AI draft from:'))
        self.assertTrue(next(q for t, q in by_text.items() if 'domains' in t.lower())['prefillSource'].startswith('From intake'))

    def test_editor_sees_why_the_ai_stopped(self):
        self.create(mock.Mock(side_effect=AiBlocked("OpenAI's rate limit was reached.")))
        ai = self.client.get(self.url).json()['deal']['interview']['ai']
        self.assertEqual(ai['state'], 'blocked')
        self.assertIn('rate limit', ai['message'])
        self.assertTrue(ai['canRetry'])

    def test_running_job_cannot_be_started_twice(self):
        self.create()
        Job.objects.filter(kind='interview_ai').update(status='running', started_at=timezone.now())
        ai = self.client.get(self.url).json()['deal']['interview']['ai']
        self.assertEqual((ai['state'], ai['canRetry']), ('running', False))
        self.assertEqual(self.send('post', f'{self.url}/interview/ai').status_code, 409)

    def running(self, minutes_ago=0):
        moment = timezone.now() - timedelta(minutes=minutes_ago)
        Job.objects.filter(kind='interview_ai').update(status='running', started_at=moment, updated_at=moment)

    def test_the_interview_cannot_be_changed_while_the_ai_is_adding_to_it(self):
        self.create()
        self.running()
        questions = self.client.get(self.url).json()['deal']['interview']['questions']
        workbook = SimpleUploadedFile('interview.docx', self.client.get(f'{self.url}/interview.docx').content)
        refused = [self.send('patch', f'{self.url}/interview', {'questions': questions}),
                   self.send('post', f'{self.url}/interview/approve'),
                   self.send('post', f'{self.url}/interview/regenerate'),
                   self.send('post', f'{self.url}/interview/versions/1/restore'),
                   self.client.post(f'{self.url}/interview/import', {'file': workbook}, **self.csrf())]
        self.assertEqual([r.status_code for r in refused], [409] * 5)
        self.assertTrue(all('AI suggestions' in r.json()['error'] for r in refused))

    def test_a_run_with_no_sign_of_life_for_minutes_no_longer_locks_the_editor(self):
        self.create()
        self.running(minutes_ago=5)
        ai = self.client.get(self.url).json()['deal']['interview']['ai']
        self.assertEqual((ai['state'], ai['canRetry']), ('failed', True))
        self.assertEqual(self.send('post', f'{self.url}/interview/approve').status_code, 200)

    def test_a_run_that_stops_on_an_error_still_makes_a_version_with_what_it_saved(self):
        calls = []

        def fails_after_the_first_batch(task_type, prompt, **kwargs):
            calls.append(prompt)
            if len(calls) > 1:
                raise RuntimeError('connection lost')
            return json.dumps({'answers': [{'id': 'q1', 'answer': 'Sold through Amazon and Shopify.',
                                            'source': 'description'}]})

        self.create(fails_after_the_first_batch)
        self.assertEqual(len(calls), 2)
        latest = self.interview.versions.order_by('-number').first()
        self.assertEqual(latest.number, Interview.objects.get(id=self.interview.id).version)
        self.assertEqual(latest.note, 'AI suggestions added')
        self.assertIn('Sold through Amazon and Shopify.', [q.get('answer') for q in latest.snapshot['questions']])

    def test_a_save_on_an_out_of_date_copy_never_reuses_a_version_number(self):
        from interviews import services

        self.create()
        stale = Interview.objects.get(id=self.interview.id)
        fresh = Interview.objects.get(id=self.interview.id)
        services.approve(fresh)  # another writer made a version meanwhile
        services.replace_questions(stale, [{'id': None, 'text': 'Only question', 'answer': '', 'section': 'S',
                                            'required': True}])
        self.assertEqual(Interview.objects.get(id=self.interview.id).version, fresh.version + 1)
        self.assertEqual(self.interview.versions.get(number=fresh.version).snapshot['status'], 'approved')

    def test_try_again_refused_once_sent(self):
        self.create()
        Interview.objects.filter(id=self.interview.id).update(status='sent')
        self.assertEqual(self.send('post', f'{self.url}/interview/ai').status_code, 409)

    def test_filler_answers_are_never_saved_as_suggestions(self):
        fillers = {
            'suppliers': ('N/A', 'description'),
            'hours per week': ('Unknown.', 'first_call'),
            'legal name': ('The material does not say what the legal name is.', 'intake'),
            'top customers': ('No information about customers in the notes.', 'description'),
            'founded': ('Not mentioned in the material.', 'description'),
        }
        real = 'Not available on Amazon Prime; sold through Shopify and wholesale accounts.'
        self.create(answer_for({**fillers, 'marketing channels': (real, 'description')}))
        saved = set(self.interview.questions.exclude(answer=None).values_list('answer', flat=True))
        self.assertFalse(saved & {answer for answer, _ in fillers.values()})
        self.assertIn(real, saved)  # starts like a filler phrase but answers the question: kept

    def test_a_batch_with_unusable_replies_is_tried_in_halves_and_the_run_goes_on(self):
        sizes = []

        def cut_off_when_large(task_type, prompt, **kwargs):
            sizes.append(len(refs(prompt)))
            if len(refs(prompt)) > 8:
                raise AiRejected('No acceptable result for "interview_prefill" after 2 attempt(s): reply cut off')
            return answer_for(GOOD)(task_type, prompt)

        self.create(cut_off_when_large)
        self.assertEqual(self.job().status, 'succeeded')
        self.assertTrue(self.question('suppliers').answer)
        self.assertTrue(any(size <= 8 for size in sizes))

    def test_questions_whose_replies_stay_unusable_are_skipped_and_the_run_goes_on(self):
        def reject_the_legal_name_batch(task_type, prompt, **kwargs):
            if any('legal name' in text.lower() for text in refs(prompt).values()):
                raise AiRejected('No acceptable result for "interview_prefill" after 2 attempt(s): not valid JSON')
            return answer_for({**GOOD, 'legal name': ('Summit LLC', 'intake')})(task_type, prompt)

        self.create(reject_the_legal_name_batch)
        job = self.job()
        self.assertEqual(job.status, 'succeeded')
        self.assertIsNone(self.question('legal name').answer)
        self.assertIn('left without a suggestion', job.checkpoint['message'])

    def test_replies_that_stay_unusable_stop_the_run_with_a_reason(self):
        calls = []

        def always_unusable(task_type, prompt, **kwargs):
            calls.append(prompt)
            raise AiRejected('No acceptable result for "interview_prefill" after 2 attempt(s): not valid JSON')

        self.create(always_unusable)
        job = self.job()
        self.assertEqual(job.status, 'blocked')
        self.assertIn('could not be used', job.error)
        self.assertLessEqual(len(calls), 3)

    def ai_status(self):
        return self.client.get('/api/auth/me').json()['user']['integrations']['ai']

    def test_account_shows_whether_a_real_ai_provider_is_connected(self):
        self.assertEqual(self.ai_status(), {'configured': False, 'provider': 'mock', 'model': ''})
        with override_settings(AI_PROVIDERS_ENABLED=['openai'], OPENAI_API_KEY='key'):
            self.assertEqual(self.ai_status(), {'configured': True, 'provider': 'openai',
                                                'model': 'gpt-6-luna; CIM: gpt-6.3-astra'})
        with override_settings(AI_PROVIDERS_ENABLED=['groq', 'openai'], OPENAI_API_KEY=''):
            self.assertFalse(self.ai_status()['configured'])  # enabled but no key: not connected

    def test_the_ai_is_told_to_state_only_what_the_material_says(self):
        systems = []

        def capture(task_type, prompt, system='', **kwargs):
            systems.append(system)
            return json.dumps({'answers': []})

        self.create(capture)
        self.assertIn('State only what the material says', systems[0])
        self.assertIn('answer only that part', systems[0])
        self.assertIn('related topic is not an answer', systems[0])

    def test_a_suggestion_that_does_not_answer_its_question_is_not_saved(self):
        judged = {}

        def hours_answer_does_not_fit(task_type, prompt, **kwargs):
            judged.update(items(prompt).values())
            return json.dumps({'verdicts': {ref: 'hours per week' not in question.lower()
                                            for ref, (question, _) in items(prompt).items()}})

        self.create(answer_for(GOOD), check=hours_answer_does_not_fit)
        hours = self.question('hours per week')
        self.assertEqual(judged[' '.join(hours.prompt.split())], 'About 20 hours a week.')  # the check sees each answer with its question
        self.assertEqual((hours.answer, hours.answer_state), (None, 'open'))
        self.assertTrue(self.question('suppliers').answer)
        job = self.job()
        self.assertEqual((job.checkpoint['prefilled'], job.checkpoint['dropped']), (2, 3 + job.checkpoint['total']))

    def test_suggestions_are_not_saved_when_the_fit_check_reply_cannot_be_used(self):
        def unusable(task_type, prompt, **kwargs):
            raise AiRejected('No acceptable result for "interview_check" after 2 attempt(s): not valid JSON')

        self.create(answer_for({'suppliers': GOOD['suppliers']}), check=unusable)
        job = self.job()
        self.assertEqual(job.status, 'succeeded')
        self.assertIsNone(self.question('suppliers').answer)
        self.assertIn('1 question was left without a suggestion', job.checkpoint['message'])

    def test_no_fit_check_call_for_a_batch_without_suggestions(self):
        checks = []

        def record(task_type, prompt, **kwargs):
            checks.append(prompt)
            return keep_all(task_type, prompt)

        self.create(answer_for({}), check=record)
        self.assertEqual(checks, [])

    def test_material_sent_to_the_ai_excludes_price_and_contact_details(self):
        seen = []

        def capture(task_type, prompt, **kwargs):
            seen.append(prompt)
            return json.dumps({'answers': []})

        self.create(capture)
        material = seen[0]
        self.assertIn('47 active SKUs', material)
        self.assertIn('20 hours a week', material)
        self.assertNotIn('1500000', material)
        self.assertNotIn('ann@acme.test', material)
