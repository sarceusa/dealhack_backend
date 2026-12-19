"""PORT-09: deals/<id>/voice, the broker's voice notes (operations.voice)."""
from django.http import JsonResponse
from django.utils import timezone

from operations import voice
from operations.models import AuditEvent

from .views import ApiError, api_view, get_deal, read_json


@api_view('GET', 'POST')
def voice_notes(request, deal_id):
    deal = get_deal(request, deal_id)
    if request.method == 'POST':
        upload = request.FILES.get('file')
        if upload is None:
            raise ApiError('Attach the recording')
        try:
            message = voice.save_note(deal, request.user, upload, request.POST.get('purpose') or 'note')
        except voice.VoiceError as exc:
            raise ApiError(str(exc))
        AuditEvent.objects.create(actor=request.user, organization=deal.organization, deal=deal, action='voice.recorded',
                                  object_type='voice_note', object_id=str(message.id), data={})
        return JsonResponse({'note': voice.serialize(message)}, status=201)
    return JsonResponse({'notes': [voice.serialize(m) for m in voice.notes(deal)[:50]]})


@api_view('GET', 'PATCH', 'DELETE')
def voice_note(request, deal_id, note_id):
    deal = get_deal(request, deal_id)
    message = voice.recordings(deal).filter(id=note_id).first()
    if message is None:
        raise ApiError('Voice note not found', status=404)
    if request.method == 'GET':  # the chat waits here for a spoken question's transcript
        return JsonResponse({'note': voice.serialize(message)})
    if request.method == 'DELETE':  # the recording stays in private storage for the audit, marked deleted
        message.audio_file.deleted_at = timezone.now()
        message.audio_file.save(update_fields=['deleted_at', 'updated_at'])
        AuditEvent.objects.create(actor=request.user, organization=deal.organization, deal=deal, action='voice.removed',
                                  object_type='voice_note', object_id=str(message.id), data={})
        return JsonResponse({'ok': True})
    text = str(read_json(request).get('transcript') or '').strip()
    if not text:
        raise ApiError('The transcript cannot be empty')
    message.content = text[:20000]
    message.save(update_fields=['content', 'updated_at'])
    stored = message.audio_file
    stored.provenance = {**(stored.provenance or {}), 'edited': True, 'editedBy': request.user.full_name}
    stored.save(update_fields=['provenance', 'updated_at'])
    return JsonResponse({'note': voice.serialize(message)})
