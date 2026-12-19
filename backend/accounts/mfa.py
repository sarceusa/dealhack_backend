"""Time-based one-time passwords (authenticator apps). The shared secret is stored encrypted."""
import pyotp
import segno
from django.conf import settings

from .crypto import decrypt, fernet as _fernet


def _secret(user):
    return decrypt(user.mfa_secret_encrypted)


def start_setup(user):
    """Create a new (not yet active) secret and return the otpauth:// URL for the authenticator app. The active key
    keeps working until a code from the new one is entered (enable), so an abandoned setup changes nothing."""
    secret = pyotp.random_base32()
    user.mfa_pending_secret_encrypted = _fernet().encrypt(secret.encode()).decode()
    user.save(update_fields=['mfa_pending_secret_encrypted', 'updated_at'])
    return secret, pyotp.TOTP(secret).provisioning_uri(name=user.email, issuer_name=settings.MFA_ISSUER)


def qr_data_uri(url):
    """A scannable QR code of the otpauth:// URL, drawn on the server (the key never goes to a third party)."""
    return segno.make(url, error='m').svg_data_uri(scale=5, border=2)


def verify(user, code):
    secret = _secret(user)
    code = ''.join(ch for ch in str(code or '') if ch.isdigit())
    return bool(secret and len(code) == 6 and pyotp.TOTP(secret).verify(code, valid_window=1))


def _check(secret, code):
    code = ''.join(ch for ch in str(code or '') if ch.isdigit())
    return bool(secret and len(code) == 6 and pyotp.TOTP(secret).verify(code, valid_window=1))


def enable(user, code):
    """Activate the key being set up, once a code from it is entered."""
    if not _check(decrypt(user.mfa_pending_secret_encrypted), code):
        return False
    user.mfa_secret_encrypted, user.mfa_pending_secret_encrypted, user.mfa_enabled = user.mfa_pending_secret_encrypted, None, True
    user.save(update_fields=['mfa_secret_encrypted', 'mfa_pending_secret_encrypted', 'mfa_enabled', 'updated_at'])
    return True


def disable(user):
    user.mfa_enabled = False
    user.mfa_secret_encrypted = user.mfa_pending_secret_encrypted = None
    user.save(update_fields=['mfa_enabled', 'mfa_secret_encrypted', 'mfa_pending_secret_encrypted', 'updated_at'])
