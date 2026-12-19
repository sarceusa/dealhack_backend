"""Django email backend for Resend's HTTPS API (D60).

Railway's Hobby plan blocks outbound SMTP, so production sends through https://api.resend.com/emails.
Use it with EMAIL_BACKEND=operations.email_backends.ResendEmailBackend and RESEND_API_KEY set in the environment.
"""
import base64
import json
import urllib.error
import urllib.request

from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

TIMEOUT = 30
USER_AGENT = 'DealHack/1.0'  # Resend refuses requests without a User-Agent


class ResendError(Exception):
    pass


class ResendEmailBackend(BaseEmailBackend):
    def send_messages(self, email_messages):
        sent = 0
        for message in email_messages or []:
            try:
                message.provider_message_id = self._send(message)
                sent += 1
            except Exception:
                if not self.fail_silently:
                    raise
        return sent

    def _send(self, message):
        key = getattr(settings, 'RESEND_API_KEY', '')
        if not key:
            raise ResendError('RESEND_API_KEY is not set')
        base = getattr(settings, 'RESEND_API_BASE', 'https://api.resend.com').rstrip('/')
        request = urllib.request.Request(
            f'{base}/emails', method='POST', data=json.dumps(payload(message)).encode(),
            headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json',
                     'Accept': 'application/json', 'User-Agent': USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                body = json.loads(response.read() or b'{}')
        except urllib.error.HTTPError as exc:
            raise ResendError(_reason(exc)) from None
        return body.get('id')


def payload(message):
    data = {'from': message.from_email or settings.DEFAULT_FROM_EMAIL, 'to': list(message.to)}
    for field, values in (('cc', message.cc), ('bcc', message.bcc), ('reply_to', message.reply_to)):
        if values:
            data[field] = list(values)
    data['subject'] = message.subject
    html = next((content for content, mime in getattr(message, 'alternatives', []) if mime == 'text/html'), None)
    if getattr(message, 'content_subtype', 'plain') == 'html':
        html = html or message.body
    else:
        data['text'] = message.body
    if html:
        data['html'] = html
    files = [_attachment(item) for item in message.attachments]
    if files:
        data['attachments'] = files
    return data


def _attachment(item):
    if hasattr(item, 'get_payload'):  # a MIMEBase part
        return {'filename': item.get_filename() or 'attachment',
                'content': base64.b64encode(item.get_payload(decode=True)).decode()}
    filename, content = item[0], item[1]
    raw = content.encode() if isinstance(content, str) else content
    return {'filename': filename, 'content': base64.b64encode(raw).decode()}


def _reason(exc):
    try:
        detail = json.loads(exc.read() or b'{}')
    except ValueError:
        detail = {}
    return f"Resend HTTP {exc.code} {detail.get('name', 'error')}: {detail.get('message', exc.reason)}"
