"""Final review of the remaining-requirements round: each Critical or Important finding reproduced, then fixed."""
import io
import json
from datetime import timedelta
from unittest import mock

import pyotp
from django.test import override_settings
from django.utils import timezone

from accounts.models import User
from operations.models import ChangeProposal

from .testing import PASSWORD, ApiTestBase

SHA_A = 'a' * 40
SHA_B = 'b' * 40
RUNNING = 'c' * 40


class DeploymentReviewTest(ApiTestBase):
    """C1 and I1: deployment records."""

    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_user('owner@example.com', password=PASSWORD, full_name='Olive Owner', is_owner=True)

    def approved(self, title='Fix'):
        return ChangeProposal.objects.create(title=title, description='x', scope='platform', status='approved',
                                             decided_by=self.owner, decided_at=timezone.now())

    def test_c1_an_admin_cannot_mark_a_platform_change_deployed(self):
        p = self.approved()
        self.sign_in('admin@example.com')
        response = self.send('patch', f'/api/admin/corrections/{p.id}', {'status': 'deployed', 'commitSha': SHA_A})
        self.assertEqual(response.status_code, 403)
        p.refresh_from_db()
        self.assertEqual(p.status, 'approved')

    def test_c1_admins_do_not_see_the_developer_agents_diagnoses(self):
        ChangeProposal.objects.create(title='Fix: secret error', description='raw error text', scope='platform',
                                      payload={'agent': 'developer'})
        self.sign_in('admin@example.com')
        titles = [p['title'] for p in self.client.get('/api/admin/corrections').json()['proposals']]
        self.assertNotIn('Fix: secret error', titles)

    @override_settings(GITHUB_DEPLOY_TOKEN='gh', GITHUB_REPO='acme/dealhack', RELEASE_SHA=RUNNING)
    def test_i1_full_shas_only_one_dispatch_and_the_running_release_is_the_rollback_target(self):
        sent = []

        def github(request, timeout=None):
            sent.append(json.loads(request.data)['inputs']['sha'])
            return io.BytesIO(b'')

        self.sign_in('owner@example.com')
        p = self.approved()
        with mock.patch('operations.qa_agent.urllib.request.urlopen', github):
            self.assertEqual(self.send('post', f'/api/owner/proposals/{p.id}/deploy', {'commitSha': 'abc1234'}).status_code, 400)
            self.assertEqual(self.send('post', f'/api/owner/proposals/{p.id}/deploy', {'commitSha': SHA_A}).status_code, 200)
            self.assertEqual(self.send('post', f'/api/owner/proposals/{p.id}/deploy', {'commitSha': SHA_A}).status_code, 409)
        self.assertEqual(sent, [SHA_A])
        p.refresh_from_db()
        self.assertEqual(p.payload['previousSha'], RUNNING)  # what production actually runs, not the last proposal

    @override_settings(GITHUB_DEPLOY_TOKEN='gh', GITHUB_REPO='acme/dealhack', RELEASE_SHA='')
    def test_i1_only_the_latest_deployment_can_be_rolled_back(self):
        self.sign_in('owner@example.com')
        first, second = self.approved('First'), self.approved('Second')
        with mock.patch('operations.qa_agent.urllib.request.urlopen', lambda r, timeout=None: io.BytesIO(b'')):
            self.send('post', f'/api/owner/proposals/{first.id}/deploy', {'commitSha': SHA_A})
            # the post-deploy check rewrites the first record later; the second deploy must still follow it
            ChangeProposal.objects.filter(id=first.id).update(updated_at=timezone.now() + timedelta(minutes=10))
            self.send('post', f'/api/owner/proposals/{second.id}/deploy', {'commitSha': SHA_B})
            second.refresh_from_db()
            self.assertEqual(second.payload['previousSha'], SHA_A)
            self.assertEqual(self.send('post', f'/api/owner/proposals/{first.id}/rollback').status_code, 409)
            self.assertEqual(self.send('post', f'/api/owner/proposals/{second.id}/rollback').status_code, 200)


class MfaReviewTest(ApiTestBase):
    """I2: starting a new key while 2FA is on must not turn 2FA off."""

    def test_i2_an_abandoned_new_key_leaves_the_old_one_working(self):
        self.sign_in()
        old = self.send('post', '/api/auth/mfa/setup').json()['secret']
        self.send('post', '/api/auth/mfa/enable', {'code': pyotp.TOTP(old).now()})
        new = self.send('post', '/api/auth/mfa/setup', {'code': pyotp.TOTP(old).now()}).json()['secret']
        user = User.objects.get(email='broker@example.com')
        self.assertTrue(user.mfa_enabled)  # abandoned here: still on, with the old key
        self.sign_out()
        login = self.send('post', '/api/auth/login', {'email': 'broker@example.com', 'password': PASSWORD,
                                                      'code': pyotp.TOTP(old).now()})
        self.assertEqual(login.status_code, 200)
        self.assertEqual(self.send('post', '/api/auth/mfa/enable', {'code': pyotp.TOTP(new).now()}).status_code, 200)
        self.sign_out()
        self.assertEqual(self.send('post', '/api/auth/login', {'email': 'broker@example.com', 'password': PASSWORD,
                                                               'code': pyotp.TOTP(new).now()}).status_code, 200)


class ChatVoiceReviewTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.deal = self.create_deal(companyName='Acme Supplies', sellerEmail='ann@acme.test', website='acme.test')

    def test_i3_the_chat_answers_inside_the_request_without_waiting_out_rate_limits(self):
        from operations import ai

        seen = []
        real = ai.ai_complete

        def spy(*args, **kwargs):
            seen.append(ai._QUICK.get())
            return real(*args, **kwargs)

        with mock.patch('operations.chat.ai_complete', spy):
            self.assertEqual(self.send('post', f"/api/deals/{self.deal['_id']}/chat", {'question': 'What does it sell?'}).status_code, 200)
        self.assertEqual(seen, [True])

    def test_i4_a_spoken_question_is_not_kept_as_a_deal_voice_note(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from deals.models import Deal
        from operations.chat import sources

        upload = SimpleUploadedFile('q.webm', b'\x1aE\xdf\xa3question-audio' * 20, content_type='audio/webm')
        response = self.client.post(f"/api/deals/{self.deal['_id']}/voice", {'file': upload, 'purpose': 'question'}, **self.csrf())
        self.assertEqual(response.status_code, 201, response.content)
        self.assertTrue(response.json()['note']['transcript'])  # the transcript still comes back for the question box
        self.assertEqual(self.client.get(f"/api/deals/{self.deal['_id']}/voice").json()['notes'], [])
        self.assertFalse(any(s['label'] == 'Broker voice notes' for s in sources(Deal.objects.get(id=self.deal['_id']))))


@override_settings(FATHOM_WEBHOOK_BASE_URL='https://dealhack.test')
class FathomReviewTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        from .tests_fathom import FathomTest
        self.sign_in()
        self.deal = self.create_deal(companyName='Acme Supplies', sellerEmail='ann@acme.test', website='acme.test')
        self.fake = lambda **kw: FathomTest.fake(self, **kw)
        self.connect = lambda **kw: FathomTest.connect(self, **kw)
        self.deliver = lambda c, p, **h: FathomTest.deliver(self, c, p, **h)

    def test_i5_a_filed_call_reaches_the_interview_material(self):
        from deals.models import Deal
        from interviews.context import deal_material

        from .tests_fathom import meeting
        connection, _ = self.connect()
        self.deliver(connection, meeting(601, [('Ann Owner', 'ann@acme.test', True)], summary='Owner plans to retire in June.'))
        self.assertIn('retire in June', deal_material(Deal.objects.get(id=self.deal['_id'])).get('first_call', ''))

    def test_i6_two_calls_with_the_same_title_keep_their_own_files(self):
        from deals.models import CallRecord, StoredFile

        from .tests_fathom import meeting, signed
        connection, _ = self.connect()
        first = meeting(602, [('Ann Owner', 'ann@acme.test', True)], title='Weekly sync', summary='First call notes.')
        second = meeting(603, [('Ann Owner', 'ann@acme.test', True)], title='Weekly sync', summary='Second call notes.')
        self.deliver(connection, first)
        self.deliver(connection, second, **signed(json.dumps(second), message_id='msg_2'))
        live = StoredFile.objects.filter(deal_id=self.deal['_id'], category='first_call', source_platform='fathom', deleted_at__isnull=True)
        self.assertEqual(live.count(), 2)
        record = CallRecord.objects.get(recording_id=602)
        self.assertEqual(self.send('post', f'/api/meetings/{record.id}/unfile').status_code, 200)
        remaining = [f.text_content for f in live.all()]
        self.assertEqual(len(remaining), 1)
        self.assertIn('Second call notes', remaining[0])

    def test_i7_an_inactive_brokers_webhook_imports_nothing(self):
        from deals.models import CallRecord

        from .tests_fathom import meeting
        connection, _ = self.connect()
        User.objects.filter(email='broker@example.com').update(is_active=False)
        self.deliver(connection, meeting(604, [('Ann Owner', 'ann@acme.test', True)]))
        self.assertFalse(CallRecord.objects.filter(recording_id=604).exists())

    def test_i8_a_failing_saved_cursor_is_dropped_and_reconnecting_starts_fresh(self):
        from deals import fathom
        from deals.models import FathomConnection

        connection, fake = self.connect()
        FathomConnection.objects.filter(id=connection.id).update(
            sync_state={'since': timezone.now().isoformat(), 'started': timezone.now().isoformat(), 'cursor': 'dead'},
            team_domains=['old.test'])
        connection.refresh_from_db()
        fake.refuse = True
        with self.assertRaises(fathom.FathomError):
            fathom.sync(connection)
        connection.refresh_from_db()
        self.assertEqual(connection.sync_state, {})
        FathomConnection.objects.filter(id=connection.id).update(sync_state={'cursor': 'x', 'since': '', 'started': ''},
                                                                last_synced_at=timezone.now())
        fake.refuse = False
        connection, _ = self.connect(fake=fake)
        self.assertEqual((connection.sync_state, connection.last_synced_at, connection.team_domains), ({}, None, []))


class OpsReviewTest(ApiTestBase):
    def test_i9_an_incident_with_many_failures_is_counted_exactly(self):
        from operations import qa_agent
        from operations.models import Incident, Job

        for n in range(55):
            Job.objects.create(kind='cim_render', status='failed', idempotency_key=f'many-{n}', error=f'RuntimeError: render {n} failed')
        qa_agent.collect_incidents()
        qa_agent.collect_incidents()
        self.assertEqual(Incident.objects.get().occurrences, 55)

    def test_i10_the_owner_sees_development_agent_spend(self):
        from decimal import Decimal

        from operations.models import AiCall, AiModel
        User.objects.create_user('owner@example.com', password=PASSWORD, full_name='Olive Owner', is_owner=True)
        model = AiModel.objects.create(provider='test', name='dev', tier='economy', allows_confidential=True)
        AiCall.objects.create(model=model, agent='developer', task_type='dev_diagnosis', cost_usd=Decimal('0.40'),
                              succeeded=True, routing_reason='test', is_development=True)
        self.sign_in('owner@example.com')
        month = timezone.localtime().strftime('%Y-%m')
        self.assertEqual(self.client.get('/api/reports/monthly', {'month': month}).json()['development'],
                         {'calls': 1, 'spendUsd': 0.4})
