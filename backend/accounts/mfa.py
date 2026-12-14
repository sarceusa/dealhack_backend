"""Time-based one-time passwords (authenticator apps). The shared secret is stored encrypted."""
import base64
import hashlib

import pyotp
import segno
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


def _fernet():
    key = settings.MFA_ENCRYPTION_KEY
    if not key:  # development/tests only; settings refuse to start production without a key
        key = base64.urlsafe_b64encode(hashlib.sha256(settings.SECRET_KEY.encode()).digest()).decode()
    return Fernet(key.encode() if isinstance(key, str) else key)


def _secret(user):
    if not user.mfa_secret_encrypted:
        return None
    try:
        return _fernet().decrypt(user.mfa_secret_encrypted.encode()).decode()
    except InvalidToken:
        return None


def start_setup(user):
    """Create a new (not yet active) secret and return the otpauth:// URL for the authenticator app."""
    secret = pyotp.random_base32()
    user.mfa_secret_encrypted = _fernet().encrypt(secret.encode()).decode()
    user.mfa_enabled = False
    user.save(update_fields=['mfa_secret_encrypted', 'mfa_enabled', 'updated_at'])
    return secret, pyotp.TOTP(secret).provisioning_uri(name=user.email, issuer_name=settings.MFA_ISSUER)


def qr_data_uri(url):
    """A scannable QR code of the otpauth:// URL, drawn on the server (the key never goes to a third party)."""
    return segno.make(url, error='m').svg_data_uri(scale=5, border=2)


def verify(user, code):
    secret = _secret(user)
    code = ''.join(ch for ch in str(code or '') if ch.isdigit())
    return bool(secret and len(code) == 6 and pyotp.TOTP(secret).verify(code, valid_window=1))


def enable(user, code):
    if not verify(user, code):
        return False
    user.mfa_enabled = True
    user.save(update_fields=['mfa_enabled', 'updated_at'])
    return True


def disable(user):
    user.mfa_enabled = False
    user.mfa_secret_encrypted = None
    user.save(update_fields=['mfa_enabled', 'mfa_secret_encrypted', 'updated_at'])
