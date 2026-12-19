"""TST-04: launch exit gate (owner console > Launch readiness). No live declaration until the automatic checks pass
and the independent sign-offs are recorded; the declaration is audited and ends the "Development workspace" badge."""
import io
import json
from unittest import mock

from django.test import override_settings

from accounts.models import User
from operations import launch_gate
from operations.models import AuditEvent

from .testing import PASSWORD, ApiTestBase

ALL_OK = [{'key': 'x', 'label': 'Everything', 'state': 'ok', 'detail': ''}]


class LaunchGateTest(ApiTestBase):
    def setUp(self):
        super().setUp()
        User.objects.create_user('owner@example.com', password=PASSWORD, full_name='Olive Owner', is_owner=True)
        self.sign_in('owner@example.com')

    def gate(self):
        response = self.client.get('/api/owner/launch')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_the_checks_name_what_is_missing_in_development(self):
        data = self.gate()
        states = {c['key']: c['state'] for c in data['checks']}
        self.assertEqual(states['ai'], 'fail')          # tests run on the mock AI
        self.assertEqual(states['debug'], 'fail' if self.settings_debug() else 'ok')
        self.assertIn('requirements', states)
        self.assertFalse(data['ready'])
        self.assertEqual({s['key'] for s in data['signoffs']}, set(launch_gate.SIGNOFFS))

    def settings_debug(self):
        from django.conf import settings
        return settings.DEBUG

    def test_declaring_live_is_refused_until_everything_passes(self):
        self.assertEqual(self.send('post', '/api/owner/launch/declare').status_code, 409)
        with mock.patch.object(launch_gate, 'automatic_checks', return_value=ALL_OK):
            for key in launch_gate.SIGNOFFS:
                self.assertEqual(self.send('post', '/api/owner/launch/signoff', {'key': key, 'note': ''}).status_code, 400)
                ok = self.send('post', '/api/owner/launch/signoff', {'key': key, 'note': f'{key}: report attached'})
                self.assertEqual(ok.status_code, 200, ok.content)
            self.assertTrue(self.gate()['ready'])
            declared = self.send('post', '/api/owner/launch/declare')
            self.assertEqual(declared.status_code, 200, declared.content)
        self.assertTrue(AuditEvent.objects.filter(action='launch.declared_live').exists())
        me = self.client.get('/api/auth/me').json()['user']
        self.assertEqual(me['workspace'], {'live': True, 'label': 'Live'})

    def test_a_signoff_can_be_withdrawn(self):
        key = launch_gate.SIGNOFFS[0]
        self.send('post', '/api/owner/launch/signoff', {'key': key, 'note': 'done'})
        self.assertEqual(self.send('post', '/api/owner/launch/signoff', {'key': key, 'withdraw': True}).status_code, 200)
        self.assertFalse(next(s for s in self.gate()['signoffs'] if s['key'] == key)['done'])

    def test_only_the_owner(self):
        self.sign_out()
        self.sign_in('admin@example.com')
        self.assertEqual(self.client.get('/api/owner/launch').status_code, 403)
        self.assertEqual(self.client.get('/api/auth/me').json()['user']['workspace']['live'], False)

    @override_settings(EMAIL_BACKEND='operations.email_backends.ResendEmailBackend', RESEND_API_KEY='re_test',
                       DEFAULT_FROM_EMAIL='DealHack <no-reply@broker.test>', EMAIL_DELIVERS=True)
    def test_the_email_check_asks_resend_whether_the_sending_domain_is_verified(self):
        def fake(request, timeout=None):
            self.assertTrue(request.full_url.endswith('/domains'))
            return io.BytesIO(json.dumps({'data': [{'name': 'broker.test', 'status': 'verified'}]}).encode())

        with mock.patch('operations.launch_gate.urllib.request.urlopen', fake):
            check = next(c for c in launch_gate.automatic_checks() if c['key'] == 'email')
        self.assertEqual(check['state'], 'ok', check)

        def unverified(request, timeout=None):
            return io.BytesIO(json.dumps({'data': [{'name': 'broker.test', 'status': 'pending'}]}).encode())

        with mock.patch('operations.launch_gate.urllib.request.urlopen', unverified):
            check = next(c for c in launch_gate.automatic_checks() if c['key'] == 'email')
        self.assertEqual(check['state'], 'fail')
        self.assertIn('broker.test', check['detail'])
