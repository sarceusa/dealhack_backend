"""How ai_complete behaves with a real provider (OpenAI, the only AI service, D77): retries, cut-off replies, rate
limits inside and outside a web request, JSON extraction and real-before-mock routing. No network: urlopen is faked."""
import io
import json
import urllib.error
from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone

from dealhack.services.jobs import create_job
from operations.ai import AiBlocked, AiRejected, ai_complete, extract_json, quick_calls
from operations.models import AiCall, AiModel, Job

OPENAI = dict(OPENAI_API_KEY='test-key', OPENAI_API_BASE='https://api.openai.test/v1')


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
    return urllib.error.HTTPError('https://api.openai.test', code, 'error', headers or {}, io.BytesIO(body))


def scripted(*replies):
    """Fake urlopen that returns (or raises) the given replies in order."""
    queue = list(replies)

    def fake_urlopen(request, timeout):
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply
    return fake_urlopen


@override_settings(AI_PROVIDERS_ENABLED=['openai'], **OPENAI)
class ReliabilityTest(TestCase):
    def test_an_unusable_reply_is_tried_once_more(self):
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

    def test_a_rate_limit_that_does_not_clear_blocks_with_a_clear_message(self):
        def always_429(request, timeout):
            raise http_error(429, {'retry-after': '1'})

        with mock.patch('operations.ai.urllib.request.urlopen', always_429), mock.patch('operations.ai.time.sleep'):
            with self.assertRaisesMessage(AiBlocked, 'OpenAI is busy or the account reached its rate or spending limit'):
                ai_complete('interview_prefill', 'prompt', use_cache=False)

    def test_inside_a_web_request_a_rate_limit_blocks_at_once(self):
        def always_429(request, timeout):
            raise http_error(429, {'retry-after': '30'})

        with mock.patch('operations.ai.urllib.request.urlopen', always_429), mock.patch('operations.ai.time.sleep') as sleep:
            with quick_calls(), self.assertRaisesMessage(AiBlocked, 'OpenAI is busy'):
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

    @override_settings(AI_PROVIDERS_ENABLED=['mock'])
    def test_the_development_stand_in_never_invents_research(self):
        self.assertEqual(json.loads(ai_complete('research_website', 'pages', use_cache=False)), {'findings': [], 'topics': []})
        self.assertEqual(json.loads(ai_complete('research_industry', 'topics', use_cache=False)),
                         {'reply': '{"findings": []}', 'pages': []})

    def test_the_retired_groq_rows_are_switched_off(self):
        self.assertFalse(AiModel.objects.filter(provider='groq', is_active=True).exists())


class ProviderSettingTest(TestCase):
    """config.settings.ai_providers: a stale value inherited from a terminal (the retired groq) can't switch AI off."""

    def test_retired_and_unknown_names_are_dropped(self):
        from config.settings import ai_providers

        self.assertEqual(ai_providers('openai,groq', ''), ['openai'])
        self.assertEqual(ai_providers('mock', ''), ['mock'])

    def test_with_nothing_usable_left_the_openai_key_turns_openai_on(self):
        from config.settings import ai_providers

        self.assertEqual(ai_providers('groq', 'sk-test'), ['openai'])
        self.assertEqual(ai_providers('', 'sk-test'), ['openai'])

    def test_without_a_key_nothing_usable_stays_as_set(self):
        from config.settings import ai_providers

        self.assertEqual(ai_providers('groq', ''), ['groq'])  # ordered_models then explains it
        self.assertEqual(ai_providers('', ''), ['mock'])


class ExtractJsonTest(TestCase):
    def test_plain_fenced_and_with_preamble(self):
        self.assertEqual(extract_json('{"a": 1}'), {'a': 1})
        self.assertEqual(extract_json('```json\n{"a": 1}\n```'), {'a': 1})
        self.assertEqual(extract_json('Here you go:\n{"a": [1, 2]}\nThanks'), {'a': [1, 2]})
        self.assertEqual(extract_json('["x", "y"]'), ['x', 'y'])

    def test_not_json_raises_value_error(self):
        with self.assertRaises(ValueError):
            extract_json('no json here')


@override_settings(AI_PROVIDERS_ENABLED=['mock', 'openai'], **OPENAI)
class RealBeforeMockRoutingTest(TestCase):
    def test_real_provider_wins_over_mock(self):
        with mock.patch('operations.ai.urllib.request.urlopen', lambda r, timeout: completion('{"answers": []}')):
            self.assertEqual(ai_complete('interview_prefill', 'prompt', use_cache=False), '{"answers": []}')
        self.assertEqual(list(AiCall.objects.values_list('model__provider', flat=True)), ['openai'])

    def test_no_silent_fallback_to_mock_when_the_real_provider_fails(self):
        def boom(request, timeout):
            raise urllib.error.URLError('network down')

        with mock.patch('operations.ai.urllib.request.urlopen', boom):
            with self.assertRaises(AiBlocked):
                ai_complete('interview_prefill', 'prompt', use_cache=False)
        self.assertEqual(set(AiCall.objects.values_list('model__provider', flat=True)), {'openai'})

    @override_settings(AI_PROVIDERS_ENABLED=['groq'])
    def test_with_no_usable_service_the_message_names_what_the_server_sees(self):
        with self.assertRaises(AiBlocked) as caught:
            ai_complete('summary', 'hello', use_cache=False)
        self.assertIn("AI_PROVIDERS_ENABLED is 'groq'", str(caught.exception))
        self.assertIn('terminal', str(caught.exception))

    @override_settings(AI_PROVIDERS_ENABLED=['mock', 'nope'])
    def test_rows_without_an_adapter_are_skipped(self):
        AiModel.objects.create(provider='nope', name='ghost', tier='free', allows_confidential=True, benchmarks={'*': 1.0})
        self.assertTrue(ai_complete('summary', 'hello', use_cache=False))
        self.assertEqual(list(AiCall.objects.values_list('model__provider', flat=True)), ['mock'])
