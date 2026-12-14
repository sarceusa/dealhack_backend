"""Groq (OpenAI-compatible) adapter, JSON extraction and real-before-mock routing. No network: urlopen is patched."""
import io
import json
import urllib.error
from datetime import timedelta
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from dealhack.services.jobs import create_job
from operations.ai import AiBlocked, AiRejected, OpenAICompatibleProvider, ai_complete, extract_json, quick_calls
from operations.models import AiCall, AiModel, Job

GROQ = dict(GROQ_API_KEY='test-key', GROQ_API_BASE='https://api.groq.test/openai/v1', GROQ_MODEL='')


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def completion(content, prompt_tokens=11, completion_tokens=5):
    return FakeResponse({'choices': [{'message': {'content': content}}],
                         'usage': {'prompt_tokens': prompt_tokens, 'completion_tokens': completion_tokens}})


def http_error(code, headers=None, body=b'{}'):
    return urllib.error.HTTPError('https://api.groq.test', code, 'error', headers or {}, io.BytesIO(body))


@override_settings(**GROQ)
class GroqAdapterTest(TestCase):
    def setUp(self):
        self.model = AiModel.objects.get(provider='groq')

    def test_seeded_model_is_free_and_approved_for_deal_data(self):
        self.assertEqual((self.model.name, self.model.tier, self.model.allows_confidential),
                         ('openai/gpt-oss-120b', 'free', True))
        self.assertIn('*', self.model.benchmarks)

    def test_request_shape_json_mode_and_token_usage(self):
        seen = []

        def fake_urlopen(request, timeout):
            seen.append(request)
            return completion('{"ok": true}')

        with mock.patch('operations.ai.urllib.request.urlopen', fake_urlopen):
            text, tokens_in, tokens_out = OpenAICompatibleProvider().complete(self.model, 'be brief', 'hello', 'interview_prefill')
        self.assertEqual((text, tokens_in, tokens_out), ('{"ok": true}', 11, 5))
        request = seen[0]
        self.assertEqual(request.full_url, 'https://api.groq.test/openai/v1/chat/completions')
        self.assertEqual(request.get_header('Authorization'), 'Bearer test-key')
        # Groq's firewall refuses Python's default user agent (Cloudflare 403, "error code: 1010").
        self.assertTrue(request.get_header('User-agent', '').startswith('DealHack/'))
        body = json.loads(request.data)
        self.assertEqual((body['model'], body['reasoning_effort']), ('openai/gpt-oss-120b', 'low'))
        self.assertEqual(body['messages'], [{'role': 'system', 'content': 'be brief'}, {'role': 'user', 'content': 'hello'}])
        self.assertEqual(body['response_format'], {'type': 'json_object'})

    @override_settings(GROQ_MODEL='other-model')
    def test_groq_model_setting_overrides_the_row_name(self):
        seen = []
        with mock.patch('operations.ai.urllib.request.urlopen', lambda r, timeout: seen.append(r) or completion('{}')):
            OpenAICompatibleProvider().complete(self.model, '', 'hi', 'x')
        body = json.loads(seen[0].data)
        self.assertEqual(body['model'], 'other-model')
        self.assertNotIn('reasoning_effort', body)  # only the gpt-oss models take it

    def test_waits_out_429_then_succeeds(self):
        replies = [http_error(429, {'retry-after': '2'}), completion('{"a": 1}')]

        def fake_urlopen(request, timeout):
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        with mock.patch('operations.ai.urllib.request.urlopen', fake_urlopen), \
                mock.patch('operations.ai.time.sleep') as sleep:
            text, _, _ = OpenAICompatibleProvider().complete(self.model, '', 'hi', 'x')
        self.assertEqual(text, '{"a": 1}')
        sleep.assert_called_once_with(2.0)

    def test_rate_limit_that_does_not_clear_blocks_with_a_clear_message(self):
        def always_429(request, timeout):
            raise http_error(429, {'retry-after': '1'})

        with mock.patch('operations.ai.urllib.request.urlopen', always_429), mock.patch('operations.ai.time.sleep') as sleep:
            with self.assertRaisesMessage(AiBlocked, 'rate limit'):
                OpenAICompatibleProvider().complete(self.model, '', 'hi', 'x')
        self.assertEqual(sleep.call_count, 3)

    @override_settings(GROQ_API_KEY='')
    def test_missing_key_blocks(self):
        with self.assertRaisesMessage(AiBlocked, 'GROQ_API_KEY'):
            OpenAICompatibleProvider().complete(self.model, '', 'hi', 'x')

    def test_a_refused_request_is_not_blamed_on_the_key(self):
        def forbidden(request, timeout):
            raise http_error(403, body=b'error code: 1010\n')

        with mock.patch('operations.ai.urllib.request.urlopen', forbidden):
            with self.assertRaises(AiBlocked) as caught:
                OpenAICompatibleProvider().complete(self.model, '', 'hi', 'x')
        self.assertIn('403', str(caught.exception))
        self.assertNotIn('API key', str(caught.exception))

    def test_unknown_model_blocks_with_a_hint(self):
        body = json.dumps({'error': {'message': 'The model `x` does not exist', 'code': 'model_not_found'}}).encode()

        def not_found(request, timeout):
            raise http_error(404, body=body)

        with mock.patch('operations.ai.urllib.request.urlopen', not_found):
            with self.assertRaisesMessage(AiBlocked, 'GROQ_MODEL'):
                OpenAICompatibleProvider().complete(self.model, '', 'hi', 'x')


def scripted(*replies):
    """Fake urlopen that returns (or raises) the given replies in order."""
    queue = list(replies)

    def fake_urlopen(request, timeout):
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply
    return fake_urlopen


@override_settings(AI_PROVIDERS_ENABLED=['groq'], **GROQ)
class GroqReliabilityTest(TestCase):
    def test_an_unusable_reply_is_tried_once_more_on_the_same_model(self):
        with mock.patch('operations.ai.urllib.request.urlopen', scripted(http_error(500), completion('{"answers": []}'))):
            self.assertEqual(ai_complete('interview_prefill', 'prompt', use_cache=False), '{"answers": []}')
        self.assertEqual(list(AiCall.objects.order_by('created_at').values_list('succeeded', flat=True)), [False, True])

    def test_a_reply_cut_off_at_the_token_limit_is_rejected_without_another_try(self):
        cut = FakeResponse({'choices': [{'message': {'content': '{"answers": [{"id": "q1", "ans'},
                                         'finish_reason': 'length'}], 'usage': {}})
        with mock.patch('operations.ai.urllib.request.urlopen', scripted(cut, completion('{"answers": []}'))):
            with self.assertRaisesMessage(AiRejected, 'cut off'):
                ai_complete('interview_prefill', 'prompt', use_cache=False)
        self.assertEqual(AiCall.objects.count(), 1)

    def test_inside_a_web_request_a_rate_limit_blocks_at_once(self):
        def always_429(request, timeout):
            raise http_error(429, {'retry-after': '30'})

        with mock.patch('operations.ai.urllib.request.urlopen', always_429), mock.patch('operations.ai.time.sleep') as sleep:
            with quick_calls(), self.assertRaisesMessage(AiBlocked, 'rate limit'):
                ai_complete('cim_revision', 'prompt', use_cache=False)
        sleep.assert_not_called()

    def test_a_job_waiting_out_a_rate_limit_keeps_showing_signs_of_life(self):
        job, _ = create_job(kind='interview_ai', idempotency_key='heartbeat-test')
        old = timezone.now() - timedelta(minutes=10)
        Job.objects.filter(id=job.id).update(updated_at=old)
        seen = []
        replies = scripted(http_error(429, {'retry-after': '5'}), completion('{}'))
        with mock.patch('operations.ai.urllib.request.urlopen', replies), \
                mock.patch('operations.ai.time.sleep', lambda seconds: seen.append(Job.objects.get(id=job.id).updated_at)):
            ai_complete('interview_prefill', 'prompt', job=job, use_cache=False)
        self.assertEqual(len(seen), 1)
        self.assertGreater(seen[0], old + timedelta(minutes=9))

    def test_inside_a_web_request_an_unusable_reply_is_not_tried_again(self):
        with mock.patch('operations.ai.urllib.request.urlopen', scripted(http_error(500), completion('{}'))):
            with quick_calls(), self.assertRaises(AiRejected):
                ai_complete('cim_revision', 'prompt', use_cache=False)
        self.assertEqual(AiCall.objects.count(), 1)


def browsed(content, tools):
    """A browser-search reply: the model's text plus the tools Groq ran for it (executed_tools)."""
    return FakeResponse({'choices': [{'message': {'content': content, 'executed_tools': tools}}],
                         'usage': {'prompt_tokens': 30000, 'completion_tokens': 900}})


@override_settings(**GROQ)
class GroqWebResearchTest(TestCase):
    def setUp(self):
        self.model = AiModel.objects.get(provider='groq')

    def test_web_research_turns_on_browser_search_and_returns_the_text_of_the_pages_it_opened(self):
        seen = []
        tools = [
            {'type': 'browser_search', 'search_results': {'results': [
                {'url': 'https://market.test/report', 'title': 'Report', 'content': ''},
                {'url': 'https://other.test/', 'title': 'Other', 'content': ''}]}},
            {'type': 'browser.open', 'search_results': {'results': [
                {'url': 'https://market.test/report', 'title': 'viewing lines 0-80', 'content': 'The market grew 8% in 2025.'}]}},
            {'type': 'browser.open', 'search_results': {'results': [
                {'url': 'https://market.test/report', 'title': 'viewing lines 80-160', 'content': 'Online sales lead.'}]}},
        ]

        def fake_urlopen(request, timeout):
            seen.append(request)
            return browsed('{"findings": []}', tools)

        with mock.patch('operations.ai.urllib.request.urlopen', fake_urlopen):
            text, tokens_in, tokens_out = OpenAICompatibleProvider().complete(self.model, 'sys', 'research', 'research_industry')
        body = json.loads(seen[0].data)
        self.assertEqual((body['tools'], body['tool_choice']), ([{'type': 'browser_search'}], 'required'))
        self.assertNotIn('response_format', body)  # browser search does not work with JSON mode
        self.assertEqual(json.loads(text), {'reply': '{"findings": []}', 'pages': [
            {'url': 'https://market.test/report', 'text': 'The market grew 8% in 2025.\nOnline sales lead.'}]})
        self.assertEqual((tokens_in, tokens_out), (30000, 900))

    def test_other_tasks_never_search_the_web(self):
        seen = []
        with mock.patch('operations.ai.urllib.request.urlopen', lambda r, timeout: seen.append(r) or completion('{}')):
            OpenAICompatibleProvider().complete(self.model, '', 'hi', 'research_website')
        self.assertNotIn('tools', json.loads(seen[0].data))

    @override_settings(GROQ_MODEL='other-model')
    def test_web_research_needs_a_model_with_browser_search(self):
        with mock.patch('operations.ai.urllib.request.urlopen') as urlopen:
            with self.assertRaisesMessage(AiBlocked, 'web search'):
                OpenAICompatibleProvider().complete(self.model, '', 'research', 'research_industry')
        urlopen.assert_not_called()

    @override_settings(AI_PROVIDERS_ENABLED=['mock'])
    def test_the_development_stand_in_never_invents_research(self):
        self.assertEqual(json.loads(ai_complete('research_website', 'pages', use_cache=False)), {'findings': [], 'topics': []})
        self.assertEqual(json.loads(ai_complete('research_industry', 'topics', use_cache=False)),
                         {'reply': '{"findings": []}', 'pages': []})


class ExtractJsonTest(TestCase):
    def test_plain_fenced_and_with_preamble(self):
        self.assertEqual(extract_json('{"a": 1}'), {'a': 1})
        self.assertEqual(extract_json('```json\n{"a": 1}\n```'), {'a': 1})
        self.assertEqual(extract_json('Here you go:\n{"a": [1, 2]}\nThanks'), {'a': [1, 2]})
        self.assertEqual(extract_json('["x", "y"]'), ['x', 'y'])

    def test_not_json_raises_value_error(self):
        with self.assertRaises(ValueError):
            extract_json('no json here')


@override_settings(AI_PROVIDERS_ENABLED=['mock', 'groq'], **GROQ)
class RealBeforeMockRoutingTest(TestCase):
    def test_real_provider_wins_over_mock(self):
        with mock.patch('operations.ai.urllib.request.urlopen', lambda r, timeout: completion('{"answers": []}')):
            self.assertEqual(ai_complete('interview_prefill', 'prompt', use_cache=False), '{"answers": []}')
        self.assertEqual(list(AiCall.objects.values_list('model__provider', flat=True)), ['groq'])

    def test_no_silent_fallback_to_mock_when_the_real_provider_fails(self):
        def boom(request, timeout):
            raise urllib.error.URLError('network down')

        with mock.patch('operations.ai.urllib.request.urlopen', boom):
            with self.assertRaises(AiBlocked):
                ai_complete('interview_prefill', 'prompt', use_cache=False)
        self.assertEqual(set(AiCall.objects.values_list('model__provider', flat=True)), {'groq'})

    @override_settings(AI_PROVIDERS_ENABLED=['mock', 'nope'])
    def test_rows_without_an_adapter_are_skipped(self):
        AiModel.objects.create(provider='nope', name='ghost', tier='free', allows_confidential=True, benchmarks={'*': 1.0})
        self.assertTrue(ai_complete('summary', 'hello', use_cache=False))
        self.assertEqual(list(AiCall.objects.values_list('model__provider', flat=True)), ['mock'])


@override_settings(AI_PROVIDERS_ENABLED=['groq'], **GROQ)
class AiCheckCommandTest(TestCase):
    def test_lists_models_and_runs_a_tiny_completion(self):
        def fake_urlopen(request, timeout):
            self.assertTrue(request.get_header('User-agent', '').startswith('DealHack/'))
            if request.full_url.endswith('/models'):
                return FakeResponse({'data': [{'id': 'openai/gpt-oss-120b'}, {'id': 'other'}]})
            return completion('{"ok": true}')

        out = io.StringIO()
        with mock.patch('operations.ai.urllib.request.urlopen', fake_urlopen):
            call_command('ai_check', stdout=out)
        text = out.getvalue()
        self.assertIn('openai/gpt-oss-120b (available)', text)
        self.assertIn('OK', text)

    def test_a_vision_row_is_listed_and_the_text_model_is_still_the_one_tested(self):
        AiModel.objects.filter(provider='groq').update(created_at=timezone.now() - timedelta(days=1))
        AiModel.objects.create(provider='groq', name='qwen/qwen3.8-27b', tier='free', allows_confidential=True,
                               supports_images=True, benchmarks={'*': 0.8})
        sent = []

        def fake_urlopen(request, timeout):
            if request.full_url.endswith('/models'):
                return FakeResponse({'data': [{'id': 'openai/gpt-oss-120b'}]})
            sent.append(json.loads(request.data)['model'])
            return completion('{"ok": true}')

        out = io.StringIO()
        with mock.patch('operations.ai.urllib.request.urlopen', fake_urlopen), override_settings(GROQ_MODEL=''):
            call_command('ai_check', stdout=out)
        text = out.getvalue()
        self.assertEqual(sent, ['openai/gpt-oss-120b'])
        self.assertIn('Vision model: qwen/qwen3.8-27b (NOT available)', text)
