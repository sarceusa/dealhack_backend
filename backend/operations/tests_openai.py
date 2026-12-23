"""OpenAI as the AI provider: the cheapest model for routine work, the most capable one for writing the CIM, and the
providers tried in the order AI_PROVIDERS_ENABLED lists them. OpenAI is never called: urlopen is faked."""
import io
import json
import urllib.error
from unittest import mock

from django.test import TestCase, override_settings

from operations.ai import AiBlocked, ai_complete
from operations.models import AiCall

ECONOMY, MID, TOP = 'gpt-6-luna', 'gpt-6.2-sol', 'gpt-6.3-astra'
OPENAI = dict(AI_PROVIDERS_ENABLED=['openai'], OPENAI_API_KEY='test-openai-key', OPENAI_API_BASE='https://api.openai.test/v1')


class FakeOpenAI:
    def __init__(self, reply='{"ok": true}', fail=None):
        self.reply, self.fail, self.requests = reply, list(fail or []), []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        if self.fail:
            raise self.fail.pop(0)
        body = json.loads(request.data)
        return io.BytesIO(json.dumps({
            'model': body['model'], 'choices': [{'finish_reason': 'stop', 'message': {'content': self.reply}}],
            'usage': {'prompt_tokens': 1000, 'completion_tokens': 200}}).encode())

    def models(self):
        return [json.loads(r.data)['model'] for r in self.requests]


class OpenAiRoutingTest(TestCase):
    def call(self, task_type, fake=None, **kwargs):
        fake = fake or FakeOpenAI()
        with mock.patch('operations.ai.urllib.request.urlopen', fake), mock.patch('operations.ai.time.sleep'):
            text = ai_complete(task_type, 'Write it.', use_cache=False, **kwargs)
        return text, fake

    @override_settings(**OPENAI)
    def test_routine_work_uses_the_cheapest_model_with_a_json_reply(self):
        text, fake = self.call('interview_prefill')
        self.assertEqual(text, '{"ok": true}')
        request = fake.requests[0]
        self.assertEqual(request.full_url, 'https://api.openai.test/v1/chat/completions')
        self.assertEqual(request.get_header('Authorization'), 'Bearer test-openai-key')
        body = json.loads(request.data)
        self.assertEqual(body['model'], ECONOMY)
        self.assertEqual(body['response_format'], {'type': 'json_object'})
        self.assertIn('max_completion_tokens', body)
        self.assertNotIn('max_tokens', body)
        self.assertNotIn('temperature', body)  # reasoning models take their own sampling
        self.assertEqual(body['reasoning_effort'], 'low')
        call = AiCall.objects.get()
        self.assertEqual((call.model.name, call.input_tokens, call.output_tokens), (ECONOMY, 1000, 200))
        self.assertGreater(call.cost_usd, 0)

    @override_settings(**OPENAI)
    def test_the_cims_story_and_key_pages_use_the_most_capable_model_and_the_rest_the_mid_one(self):
        for task in ('cim_storyline', 'cim_write_key'):
            self.assertEqual(self.call(task)[1].models(), [TOP], task)
        self.assertEqual(self.call('cim_write')[1].models(), [MID])
        self.assertEqual(self.call('cim_editor_fix')[1].models(), [TOP])
        self.assertEqual(self.call('cim_editor_review')[1].models(), [MID])
        self.assertEqual(json.loads(self.call('cim_write')[1].requests[0].data)['reasoning_effort'], 'medium')

    @override_settings(AI_PROVIDERS_ENABLED=['groq', 'openai'], OPENAI_API_KEY='k', OPENAI_API_BASE='https://api.openai.test/v1')
    def test_only_openai_is_used_even_when_a_setting_still_names_groq(self):
        from operations.models import AiModel

        AiModel.objects.filter(provider='groq').update(is_active=True)
        for task in ('interview_prefill', 'cim_write', 'research_website'):
            _, fake = self.call(task)
            self.assertTrue(all(r.full_url.startswith('https://api.openai.test/') for r in fake.requests), task)
        self.assertEqual(set(AiCall.objects.values_list('model__provider', flat=True)), {'openai'})

    @override_settings(AI_PROVIDERS_ENABLED=['groq'], OPENAI_API_KEY='k')
    def test_groq_alone_is_not_a_provider(self):
        with self.assertRaisesMessage(AiBlocked, 'AI_PROVIDERS_ENABLED=openai'):
            self.call('interview_prefill')

    @override_settings(**OPENAI)
    def test_a_busy_openai_is_waited_out_in_the_background(self):
        busy = urllib.error.HTTPError('https://api.openai.test/v1/chat/completions', 429, 'busy', {'retry-after': '2'},
                                      io.BytesIO(b'{}'))
        text, fake = self.call('interview_prefill', FakeOpenAI(fail=[busy]))
        self.assertEqual(text, '{"ok": true}')
        self.assertEqual(len(fake.requests), 2)

    @override_settings(AI_PROVIDERS_ENABLED=['openai'], OPENAI_API_KEY='')
    def test_without_a_key_it_says_which_setting_is_missing(self):
        with self.assertRaisesMessage(AiBlocked, 'OPENAI_API_KEY'):
            self.call('interview_prefill')

    @override_settings(**OPENAI)
    def test_a_refused_key_is_a_plain_block_without_the_key(self):
        refused = urllib.error.HTTPError('https://api.openai.test/v1/chat/completions', 401, 'no', {}, io.BytesIO(b'{}'))
        with self.assertRaises(AiBlocked) as caught:
            self.call('interview_prefill', FakeOpenAI(fail=[refused]))
        self.assertIn('OPENAI_API_KEY', str(caught.exception))
        self.assertNotIn('test-openai-key', str(caught.exception))


class OpenAiCheckTest(TestCase):
    @override_settings(**OPENAI)
    def test_ai_check_lists_the_models_and_tests_each_one_the_key_can_use(self):
        from django.core.management import call_command

        fake = FakeOpenAI()

        def urlopen(request, timeout=None):
            if request.full_url.endswith('/models'):
                return io.BytesIO(json.dumps({'data': [{'id': ECONOMY}, {'id': MID}]}).encode())
            return fake(request, timeout)

        out = io.StringIO()
        with mock.patch('operations.ai.urllib.request.urlopen', urlopen):
            call_command('ai_check', stdout=out)
        text = out.getvalue()
        self.assertIn(f'{ECONOMY} (economy', text)
        self.assertIn(f'{TOP} (premium', text)
        self.assertIn('NOT available', text)  # the top model is not offered to this key: the admin is told
        self.assertEqual(fake.models(), [ECONOMY, MID])
        self.assertNotIn('test-openai-key', text)


class OpenAiFallbackTest(TestCase):
    call = OpenAiRoutingTest.call

    @override_settings(**OPENAI)
    def test_without_the_top_model_the_cim_is_written_by_the_best_one_left(self):
        from operations.models import AiModel

        AiModel.objects.filter(name=TOP).update(is_active=False)
        self.assertEqual(self.call('cim_write')[1].models(), [MID])


def searched(text, citations=(), sources=(), status='completed', usage=None):
    """A Responses API reply to a web-search request: the search call, then the message with its citations."""
    return io.BytesIO(json.dumps({
        'status': status, 'incomplete_details': {'reason': 'max_output_tokens'} if status == 'incomplete' else None,
        'output': [
            {'type': 'web_search_call', 'status': 'completed',
             'action': {'type': 'search', 'query': 'q', 'sources': [{'type': 'url', 'url': u} for u in sources]}},
            {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': text, 'annotations': [
                {'type': 'url_citation', 'url': u, 'title': 't', 'start_index': 0, 'end_index': 1} for u in citations]}]},
        ],
        'usage': usage or {'input_tokens': 20000, 'output_tokens': 800}}).encode())


class OpenAiWebResearchTest(TestCase):
    """Industry research searches the web through OpenAI's Responses API (web_search tool)."""

    def setUp(self):
        from operations.models import AiModel

        self.model = AiModel.objects.get(provider='openai', name=ECONOMY)

    def provider(self):
        from operations.ai import OpenAIProvider

        return OpenAIProvider()

    @override_settings(**OPENAI)
    def test_web_research_uses_the_responses_api_with_web_search_and_returns_the_cited_pages(self):
        seen = []

        def urlopen(request, timeout=None):
            seen.append(request)
            return searched('{"findings": []}', citations=['https://market.test/report?utm_source=openai'],
                            sources=['https://market.test/report', 'https://other.test/a'])

        with mock.patch('operations.ai.urllib.request.urlopen', urlopen):
            text, tokens_in, tokens_out = self.provider().complete(self.model, 'Research it.', 'TOPICS: x', 'research_industry')
        request = seen[0]
        self.assertEqual(request.full_url, 'https://api.openai.test/v1/responses')
        body = json.loads(request.data)
        self.assertEqual(body['tools'], [{'type': 'web_search'}])
        self.assertEqual((body['instructions'], body['input'], body['model']), ('Research it.', 'TOPICS: x', ECONOMY))
        self.assertIn('max_output_tokens', body)
        self.assertEqual(json.loads(text), {'reply': '{"findings": []}', 'pages': [
            {'url': 'https://market.test/report', 'text': ''}, {'url': 'https://other.test/a', 'text': ''}]})
        self.assertEqual((tokens_in, tokens_out), (20000, 800))

    @override_settings(**OPENAI)
    def test_a_search_cut_off_at_the_token_limit_is_a_truncated_reply(self):
        from operations.ai import TruncatedReply

        with mock.patch('operations.ai.urllib.request.urlopen', lambda r, timeout=None: searched('{"fin', status='incomplete')):
            with self.assertRaises(TruncatedReply):
                self.provider().complete(self.model, '', 'TOPICS: x', 'research_industry')

    @override_settings(**OPENAI)
    def test_other_tasks_never_search_the_web(self):
        fake = FakeOpenAI()
        with mock.patch('operations.ai.urllib.request.urlopen', fake):
            self.provider().complete(self.model, '', 'hi', 'research_website')
        self.assertTrue(fake.requests[0].full_url.endswith('/chat/completions'))
        self.assertNotIn('tools', json.loads(fake.requests[0].data))

    @override_settings(**OPENAI)
    def test_industry_research_is_routed_to_openai(self):
        def urlopen(request, timeout=None):
            return searched('{"findings": []}')

        with mock.patch('operations.ai.urllib.request.urlopen', urlopen):
            ai_complete('research_industry', 'TOPICS: x', confidential=False, use_cache=False)
        self.assertEqual(AiCall.objects.get().model.provider, 'openai')
