"""PORT-09: broker voice notes (D64).

The browser records audio; it is stored privately on the deal (StoredFile category voice_note) and a job sends it to
OpenAI's /audio/transcriptions endpoint (Whisper; OpenAI is the only AI service, D77). The transcript is a
ChatMessage with the audio attached; the broker reviews and corrects it.
Voice notes are deal material: the deal chat and the interview generation read them. The cost (audio minutes) is
recorded as an AiCall against an inactive AiModel row that names the transcription model."""
import json
import uuid
from decimal import Decimal
from pathlib import Path

import urllib.error
import urllib.request

from django.conf import settings
from django.db import transaction

from dealhack.services.jobs import create_job
from dealhack.tasks import JobFailed, enqueue, handler

from .models import AiCall, AiModel, ChatMessage, Job

KIND = 'voice_transcribe'
MAX_BYTES = 25 * 1024 * 1024           # the transcription APIs' own limit
EXTENSIONS = {'.webm': 'audio/webm', '.ogg': 'audio/ogg', '.m4a': 'audio/mp4', '.mp4': 'audio/mp4', '.mp3': 'audio/mpeg',
              '.wav': 'audio/wav'}
# provider -> (base URL setting, key setting, model, USD per audio hour as listed 2026-12)
PROVIDERS = {
    'openai': ('OPENAI_API_BASE', 'OPENAI_API_KEY', 'whisper-1', Decimal('0.36')),
}


class VoiceError(Exception):
    pass


def _multipart(fields, filename, data, mime):
    boundary = f'----dealhack{uuid.uuid4().hex}'
    parts = []
    for name, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                  f'Content-Type: {mime}\r\n\r\n').encode() + data + b'\r\n')
    parts.append(f'--{boundary}--\r\n'.encode())
    return b''.join(parts), f'multipart/form-data; boundary={boundary}'


def transcribe(data, filename, mime):
    """(text, seconds, provider, model). Tries TRANSCRIBE_PROVIDERS in order; raises VoiceError when none works."""
    errors = []
    for provider in settings.TRANSCRIBE_PROVIDERS:
        if provider == 'mock':
            return f'[mock transcript of {len(data) // 1024 or 1} KB of audio]', 30.0, 'mock', 'mock-whisper'
        if provider not in PROVIDERS:
            continue
        base_setting, key_setting, model, _ = PROVIDERS[provider]
        key = getattr(settings, key_setting, '')
        if not key:
            errors.append(f'{provider}: no key')
            continue
        body, content_type = _multipart({'model': model, 'response_format': 'verbose_json'}, filename, data, mime)
        request = urllib.request.Request(f"{getattr(settings, base_setting).rstrip('/')}/audio/transcriptions", data=body,
                                         method='POST', headers={'Authorization': f'Bearer {key}', 'Content-Type': content_type,
                                                                 'User-Agent': 'DealHack/1.0'})
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                reply = json.loads(response.read() or b'{}')
        except (urllib.error.URLError, OSError, ValueError) as exc:
            errors.append(f'{provider}: {getattr(exc, "code", "")} {type(exc).__name__}'.strip())
            continue
        return (reply.get('text') or '').strip(), float(reply.get('duration') or 0), provider, model
    raise VoiceError('; '.join(errors) or 'no transcription provider is configured')


def _record_cost(deal, job, provider, model_name, seconds, chars):
    price = PROVIDERS.get(provider, (None, None, None, Decimal('0')))[3]
    model, _ = AiModel.objects.get_or_create(provider=provider, name=model_name, defaults={
        'tier': 'economy', 'allows_confidential': True, 'is_active': False,  # never routed to for text tasks
        'benchmarks': {'transcription': True}})
    AiCall.objects.create(job=job, deal=deal, organization=deal.organization, model=model, agent='voice', task_type=KIND,
                          input_tokens=int(seconds), output_tokens=max(1, chars // 4),
                          cost_usd=(price * Decimal(str(seconds)) / Decimal(3600)).quantize(Decimal('0.000001')),
                          succeeded=True, routing_reason=f'transcription via {provider} ({int(seconds)} s of audio)')


def save_note(deal, user, upload, purpose='note'):
    """Store the recording and queue its transcription. Returns the voice note message. A spoken chat question
    (purpose 'question') is transcribed the same way but is not a deal voice note (review I4)."""
    from deals.storage import store_bytes

    ext = Path(upload.name or '').suffix.lower()
    if ext not in EXTENSIONS:
        raise VoiceError(f'Record or upload audio ({", ".join(sorted(EXTENSIONS))}); {ext or "this file"} is not audio.')
    if upload.size > MAX_BYTES:
        raise VoiceError(f'The recording is over {MAX_BYTES // (1024 * 1024)} MB; record a shorter note.')
    data = upload.read()
    if not data:
        raise VoiceError('The recording is empty.')
    with transaction.atomic():
        stamp = f'Voice note {uuid.uuid4().hex[:6]}{ext}'
        stored = store_bytes(deal, data, stamp, 'voice_note', EXTENSIONS[ext], user=user)
        if purpose == 'question':
            stored.provenance = {'purpose': 'question'}
            stored.save(update_fields=['provenance', 'updated_at'])
        message = ChatMessage.objects.create(deal=deal, user=user, role=ChatMessage.Role.USER, content='', audio_file=stored)
        job, _ = create_job(kind=KIND, idempotency_key=f'voice:{message.id}', deal=deal)
        job.checkpoint = {'message_id': str(message.id), 'step': 'queued'}
        job.save(update_fields=['checkpoint', 'updated_at'])
    enqueue(job)
    message.refresh_from_db()
    return message


@handler(KIND)
def transcribe_job(job):
    from deals.storage import file_path

    message = ChatMessage.objects.select_related('audio_file', 'deal').get(id=job.checkpoint['message_id'])
    stored = message.audio_file
    try:
        text, seconds, provider, model = transcribe(file_path(stored).read_bytes(), stored.original_name, stored.mime_type)
    except VoiceError as exc:
        raise JobFailed(f'The voice note could not be transcribed ({exc}). Play it back, or record it again.')
    message.content = text
    message.save(update_fields=['content', 'updated_at'])
    stored.provenance = {**(stored.provenance or {}), 'transcribedBy': f'{provider}/{model}', 'seconds': seconds}
    stored.save(update_fields=['provenance', 'updated_at'])
    _record_cost(message.deal, job, provider, model, seconds, len(text))
    return {**job.checkpoint, 'step': 'done', 'seconds': seconds}


def note_state(message):
    job = Job.objects.filter(idempotency_key=f'voice:{message.id}').first()
    if job is None or job.status == Job.Status.SUCCEEDED:
        return 'done', ''
    if job.status in (Job.Status.FAILED, Job.Status.BLOCKED):
        from .progress import blocker

        return 'failed', blocker(job)
    return 'transcribing', ''


def serialize(message):
    status, why = note_state(message)
    provenance = message.audio_file.provenance if message.audio_file_id else {}
    return {'_id': str(message.id), 'transcript': message.content, 'status': status, 'blocker': why,
            'audioFileId': str(message.audio_file_id), 'edited': bool((provenance or {}).get('edited')),
            'seconds': (provenance or {}).get('seconds'), 'by': message.user.full_name if message.user_id else None,
            'createdAt': message.created_at.isoformat()}


def recordings(deal):
    """Every live recording on the deal: voice notes and spoken chat questions."""
    return (ChatMessage.objects.filter(deal=deal, audio_file__isnull=False, audio_file__deleted_at__isnull=True)
            .select_related('audio_file', 'user').order_by('-created_at'))


def notes(deal):
    """The deal's voice notes (spoken chat questions are not deal material)."""
    return recordings(deal).exclude(audio_file__provenance__contains={'purpose': 'question'})


def notes_text(deal, limit=20):
    """The deal's transcribed voice notes as plain text (newest first) for the chat and the interview material."""
    lines = [f"Voice note {m.created_at:%d %b %Y}: {m.content.strip()}" for m in notes(deal)[:limit] if m.content.strip()]
    return '\n'.join(lines)
