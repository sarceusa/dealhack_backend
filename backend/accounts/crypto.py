"""Encrypting secrets kept in the database (MFA secrets, a broker's Fathom API key): Fernet with MFA_ENCRYPTION_KEY,
or in development and tests a key derived from SECRET_KEY (settings refuse to start production without the key)."""
import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


def fernet():
    key = settings.MFA_ENCRYPTION_KEY
    if not key:  # development/tests only
        key = base64.urlsafe_b64encode(hashlib.sha256(settings.SECRET_KEY.encode()).digest()).decode()
    return Fernet(key.encode() if isinstance(key, str) else key)


def encrypt(text):
    return fernet().encrypt(str(text).encode()).decode()


def decrypt(token):
    """The secret, or None when it cannot be read (no value, or encrypted with another key)."""
    if not token:
        return None
    try:
        return fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        return None
