import pyotp

from accounts import mfa
from accounts.models import User

from .testing import PASSWORD, ApiTestBase


class MfaTest(ApiTestBase):
    def login(self, code=None):
        body = {'email': 'broker@example.com', 'password': PASSWORD}
        if code is not None:
            body['code'] = code
        return self.send('post', '/api/auth/login', body)

    def test_enrol_then_login_requires_code(self):
        self.sign_in()
        setup = self.send('post', '/api/auth/mfa/setup')
        self.assertEqual(setup.status_code, 200)
        secret = setup.json()['secret']
        self.assertTrue(setup.json()['otpauthUrl'].startswith('otpauth://totp/'))
        self.assertTrue(setup.json()['qr'].startswith('data:image/svg+xml'))  # scannable QR of the same key
        user = User.objects.get(email='broker@example.com')
        self.assertNotIn(secret, user.mfa_pending_secret_encrypted)  # stored encrypted (active once a code is entered)
        self.assertEqual(self.send('post', '/api/auth/mfa/enable', {'code': '000000'}).status_code, 400)
        enabled = self.send('post', '/api/auth/mfa/enable', {'code': pyotp.TOTP(secret).now()})
        self.assertEqual(enabled.status_code, 200)
        self.assertTrue(enabled.json()['user']['mfaEnabled'])
        self.sign_out()

        missing = self.login()
        self.assertEqual(missing.status_code, 401)
        self.assertTrue(missing.json()['mfaRequired'])
        self.assertEqual(self.login('123456').status_code, 401)
        self.assertEqual(self.client.get('/api/auth/me').status_code, 401)
        ok = self.login(pyotp.TOTP(secret).now())
        self.assertEqual(ok.status_code, 200)

        disabled = self.send('post', '/api/auth/mfa/disable', {'code': pyotp.TOTP(secret).now()})
        self.assertEqual(disabled.status_code, 200)
        self.assertFalse(User.objects.get(email='broker@example.com').mfa_enabled)

    def test_wrong_password_never_reveals_mfa(self):
        user = User.objects.get(email='broker@example.com')
        mfa.start_setup(user)
        user.mfa_enabled = True
        user.save()
        response = self.send('post', '/api/auth/login', {'email': 'broker@example.com', 'password': 'wrong'})
        self.assertEqual(response.status_code, 401)
        self.assertNotIn('mfaRequired', response.json())

    def test_restarting_setup_while_on_needs_a_current_code(self):
        self.sign_in()
        secret = self.send('post', '/api/auth/mfa/setup').json()['secret']
        self.send('post', '/api/auth/mfa/enable', {'code': pyotp.TOTP(secret).now()})
        before = User.objects.get(email='broker@example.com').mfa_secret_encrypted
        refused = self.send('post', '/api/auth/mfa/setup', {})
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(self.send('post', '/api/auth/mfa/setup', {'code': '000000'}).status_code, 400)
        user = User.objects.get(email='broker@example.com')
        self.assertEqual((user.mfa_enabled, user.mfa_secret_encrypted), (True, before))  # a stolen session cannot swap the key
        again = self.send('post', '/api/auth/mfa/setup', {'code': pyotp.TOTP(secret).now()})
        self.assertEqual(again.status_code, 200)
        self.assertNotEqual(again.json()['secret'], secret)
