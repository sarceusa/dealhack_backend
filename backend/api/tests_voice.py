"""PORT-09: broker voice notes. The audio is kept privately on the deal, transcribed through an OpenAI-compatible
/audio/transcriptions endpoint (OpenAI Whisper), and the transcript is reviewable and editable in the deal. Voice
notes feed the deal chat and the interview material. The transcription service is faked."""
import io
import json
import urllib.error
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from operations.models import AiCall, ChatMessage

from .testing import ApiTestBase

AUDIO = b'\x1aE\xdf\xa3fake-webm-audio' * 50


class FakeWhisper:
    def __init__(self, text='The owner wants to retire next spring.', fail=False):
        self.text, self.fail, self.requests = text, fail, []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        if self.fail:
            raise urllib.error.HTTPError(request.full_url, 500, 'down', {}, io.BytesIO(b'{"error":{"message":"down"}}'))
        return io.BytesIO(json.dumps({'text': self.text, 'duration': 42.0}).encode())


@override_settings(TRANSCRIBE_PROVIDERS=['openai'], OPENAI_API_KEY='openai-test-key')
class VoiceTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal(companyName='Acme Supplies', sellerEmail='ann@acme.test', website='acme.test')
        self.url = f"/api/deals/{self.deal['_id']}/voice"

    def fake(self, **kwargs):
        fake = FakeWhisper(**kwargs)
        patcher = mock.patch('operations.voice.urllib.request.urlopen', fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def record(self, name='note.webm', data=AUDIO, purpose='note'):
        upload = SimpleUploadedFile(name, data, content_type='audio/webm')
        return self.client.post(self.url, {'file': upload, 'purpose': purpose}, **self.csrf())

    def test_a_voice_note_is_kept_transcribed_and_costed(self):
        fake = self.fake()
        response = self.record()
        self.assertEqual(response.status_code, 201, response.content)
        note = response.json()['note']
        self.assertEqual((note['status'], note['transcript']), ('done', 'The owner wants to retire next spring.'))
        request = fake.requests[0]
        self.assertTrue(request.full_url.endswith('/audio/transcriptions'))
        self.assertEqual(request.get_header('Authorization'), 'Bearer openai-test-key')
        self.assertIn(b'whisper-1', request.data)
        self.assertIn(b'fake-webm-audio', request.data)
        call = AiCall.objects.get(deal_id=self.deal['_id'], task_type='voice_transcribe')
        self.assertGreater(call.cost_usd, 0)
        listed = self.client.get(self.url).json()['notes']
        self.assertEqual([n['transcript'] for n in listed], ['The owner wants to retire next spring.'])
        audio = self.client.get(f"/api/deals/{self.deal['_id']}/files/{note['audioFileId']}")
        self.assertEqual(audio.status_code, 200)

    @override_settings(TRANSCRIBE_PROVIDERS=['groq', 'openai'], OPENAI_API_BASE='https://api.openai.test/v1')
    def test_only_openai_transcribes_even_when_a_setting_still_names_groq(self):
        fake = self.fake()
        self.assertEqual(self.record().status_code, 201)
        self.assertEqual([r.full_url for r in fake.requests], ['https://api.openai.test/v1/audio/transcriptions'])

    def test_only_audio_within_the_size_limit_is_accepted(self):
        self.fake()
        self.assertEqual(self.record(name='virus.exe').status_code, 400)
        with mock.patch('operations.voice.MAX_BYTES', 100):
            self.assertEqual(self.record().status_code, 400)
        self.assertFalse(ChatMessage.objects.exists())

    def test_the_broker_can_correct_a_transcript(self):
        self.fake()
        note = self.record().json()['note']
        edited = self.send('patch', f"{self.url}/{note['_id']}", {'transcript': 'The owner wants to retire in spring 2027.'})
        self.assertEqual(edited.status_code, 200, edited.content)
        self.assertEqual(edited.json()['note']['transcript'], 'The owner wants to retire in spring 2027.')
        self.assertTrue(edited.json()['note']['edited'])

    def test_a_failed_transcription_says_so_plainly(self):
        self.fake(fail=True)
        note = self.record().json()['note']
        self.assertEqual(note['status'], 'failed')
        self.assertIn('could not be transcribed', note['blocker'])
        self.assertEqual(note['transcript'], '')

    def test_another_brand_cannot_list_or_record(self):
        self.fake()
        self.record()
        self.sign_out()
        self.sign_in('other@example.com')
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.record().status_code, 404)

    def test_voice_notes_feed_the_chat_and_the_interview_material(self):
        from deals.models import Deal
        from interviews.context import deal_material
        from operations.chat import sources

        self.fake(text='Margins improved after the new supplier contract in March.')
        self.record()
        deal = Deal.objects.get(id=self.deal['_id'])
        self.assertTrue(any('new supplier contract' in s['text'] for s in sources(deal)))
        self.assertIn('new supplier contract', deal_material(deal).get('voice_notes', ''))

    def test_removing_a_voice_note_keeps_the_audio_for_the_audit(self):
        from deals.models import StoredFile

        self.fake()
        note = self.record().json()['note']
        self.assertEqual(self.send('delete', f"{self.url}/{note['_id']}").status_code, 200)
        self.assertEqual(self.client.get(self.url).json()['notes'], [])
        self.assertIsNotNone(StoredFile.objects.get(id=note['audioFileId']).deleted_at)
