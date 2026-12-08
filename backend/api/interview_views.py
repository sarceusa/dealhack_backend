"""Broker-side Seller Interview endpoints (Step 2) and deal file downloads."""
from pathlib import Path

from django.conf import settings
from django.http import FileResponse, HttpResponse, JsonResponse

from deals.models import StoredFile
from interviews import services
from interviews.docx_io import export_interview, import_interview
from interviews.models import Interview, InterviewSuggestion

from .serializers import serialize_deal
from .views import ApiError, api_view, audit, get_deal, read_json

DOCX_MIME = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
MAX_DOCX_BYTES = 10 * 1024 * 1024


def current_interview(deal):
    interview = deal.interviews.order_by('-created_at').first()
    if interview is None:
        raise ApiError('This deal has no Seller Interview yet', status=404)
    return interview


def deal_response(deal, notice=None, status=200, **extra):
    deal.refresh_from_db()
    payload = {'deal': serialize_deal(deal, detail=True), **extra}
    if notice:
        payload['notice'] = notice
    return JsonResponse(payload, status=status)


def guard_not_submitted(interview):
    if interview.status == Interview.Status.SUBMITTED:
        raise ApiError('The seller already submitted this interview; it can no longer be edited', status=409)


def clean_items(raw):
    if not isinstance(raw, list):
        raise ApiError('questions must be a list')
    items = []
    for row in raw:
        if not isinstance(row, dict):
            raise ApiError('Each question must be an object')
        text = str(row.get('text') or '').strip()
        if not text:
            continue  # the editor drops empty rows on manual save
        items.append({
            'id': str(row.get('_id') or row.get('id') or '') or None,
            'text': text,
            'answer': str(row.get('answer') or '').strip(),
            'section': (str(row.get('section') or '').strip() or 'Company questionnaire')[:200],
            'required': row.get('required') is not False,
            **({'kind': row['kind']} if row.get('kind') in services.BLOCK_KINDS else {}),
            **({'columns': [str(c) for c in row['columns'] if str(c).strip()]} if isinstance(row.get('columns'), list) else {}),
            **({'allowNa': bool(row['allowNa'])} if 'allowNa' in row else {}),
            **({'confirmed': bool(row['confirmed'])} if 'confirmed' in row else {}),
        })
    if not items:
        raise ApiError('The interview needs at least one question')
    return items


@api_view('PATCH')
def interview_save(request, deal_id):
    deal = get_deal(request, deal_id)
    interview = current_interview(deal)
    # After submission the interview is read-only; follow-up questions (step 3) reopen it for re-sending.
    guard_not_submitted(interview)
    items = clean_items(read_json(request).get('questions'))
    services.replace_questions(interview, items)
    audit(request, 'interview.saved', deal, {'version': interview.version, 'questions': len(items)})
    return deal_response(deal)


@api_view('GET')
def interview_versions(request, deal_id):
    interview = current_interview(get_deal(request, deal_id))
    rows = interview.versions.order_by('-number')
    return JsonResponse({'current': interview.version, 'versions': [
        {'number': v.number, 'status': (v.snapshot or {}).get('status', ''), 'note': v.note,
         'questions': len((v.snapshot or {}).get('questions') or []), 'createdAt': v.created_at.isoformat(),
         'hasWord': bool(v.word_file_id)} for v in rows]})


@api_view('GET')
def interview_version(request, deal_id, number):
    interview = current_interview(get_deal(request, deal_id))
    version = interview.versions.filter(number=number).first()
    if version is None:
        raise ApiError('Version not found', status=404)
    return JsonResponse({'number': version.number, 'note': version.note, 'createdAt': version.created_at.isoformat(),
                         'status': version.snapshot.get('status', ''), 'questions': version.snapshot.get('questions') or []})


@api_view('POST')
def interview_restore(request, deal_id, number):
    deal = get_deal(request, deal_id)
    interview = current_interview(deal)
    guard_not_submitted(interview)
    note = str(read_json(request).get('note') or '').strip()[:300]
    try:
        services.restore_version(interview, number, note)
    except ValueError as exc:
        raise ApiError(str(exc), status=409)
    audit(request, 'interview.restored', deal, {'from': number, 'version': interview.version, 'note': note})
    return deal_response(deal, notice=f'Version {number} restored as version {interview.version}.')


@api_view('POST')
def interview_approve(request, deal_id):
    deal = get_deal(request, deal_id)
    interview = current_interview(deal)
    try:
        services.approve(interview)
    except ValueError as exc:
        raise ApiError(str(exc), status=409)
    audit(request, 'interview.approved', deal, {'version': interview.version})
    return deal_response(deal, notice='Interview approved. You can now send it to the seller.')


@api_view('GET')
def interview_docx(request, deal_id):
    deal = get_deal(request, deal_id)
    return docx_response(current_interview(deal))


def docx_response(interview):
    response = HttpResponse(export_interview(interview), content_type=DOCX_MIME)
    response['Content-Disposition'] = 'attachment; filename="Seller_Interview.docx"'
    return response


@api_view('POST')
def interview_import(request, deal_id):
    deal = get_deal(request, deal_id)
    interview = current_interview(deal)
    guard_not_submitted(interview)
    upload = request.FILES.get('file')
    if upload is None:
        raise ApiError('No file was sent')
    if Path(upload.name).suffix.lower() != '.docx':
        raise ApiError('Please upload a Word .docx file')
    if upload.size > MAX_DOCX_BYTES:
        raise ApiError('The Word file is larger than 10 MB')
    try:
        items = import_interview(upload.read())
    except ValueError as exc:
        raise ApiError(str(exc))
    services.replace_questions(interview, [{**item, 'id': None} for item in items])
    audit(request, 'interview.imported', deal, {'file': upload.name[:255], 'questions': len(items)})
    return deal_response(deal, notice=f'Imported {len(items)} questions from {upload.name}.')


@api_view('POST')
def suggestion_review(request, deal_id, suggestion_id):
    deal = get_deal(request, deal_id)
    suggestion = InterviewSuggestion.objects.filter(id=suggestion_id, interview__deal=deal).first()
    if suggestion is None:
        raise ApiError('Suggestion not found', status=404)
    decision = read_json(request).get('decision')
    if decision not in (InterviewSuggestion.Status.APPROVED, InterviewSuggestion.Status.DECLINED):
        raise ApiError("decision must be 'approved' or 'declined'")
    try:
        services.review_suggestion(suggestion, decision, request.user)
    except ValueError as exc:
        raise ApiError(str(exc), status=409)
    audit(request, f'suggestion.{decision}', deal, {'suggestion': str(suggestion.id)})
    notice = 'Added to the interview.' if decision == 'approved' else 'Suggestion declined.'
    return deal_response(deal, notice=notice)


def stored_file_response(stored):
    if not stored.storage_key:
        raise ApiError('This item is not a stored file', status=404)
    path = (Path(settings.PRIVATE_MEDIA_ROOT) / stored.storage_key).resolve()
    root = Path(settings.PRIVATE_MEDIA_ROOT).resolve()
    if root not in path.parents or not path.is_file():
        raise ApiError('File not found', status=404)
    return FileResponse(open(path, 'rb'), as_attachment=True, filename=stored.original_name or path.name,
                        content_type=stored.mime_type or 'application/octet-stream')


@api_view('GET')
def deal_file_download(request, deal_id, file_id):
    deal = get_deal(request, deal_id)
    stored = StoredFile.objects.filter(id=file_id, deal=deal, deleted_at__isnull=True).first()
    if stored is None:
        raise ApiError('File not found', status=404)
    return stored_file_response(stored)


@api_view('POST')
def interview_invite(request, deal_id):
    from interviews.invites import InviteError, send_invite, seller_url

    deal = get_deal(request, deal_id)
    interview = current_interview(deal)
    try:
        token, message = send_invite(interview, request.user)
    except InviteError as exc:
        raise ApiError(str(exc), status=exc.status)
    audit(request, 'interview.invited', deal, {'email': str(message.id), 'status': message.status})
    if message.status == 'accepted':
        notice = f'Interview emailed to {deal.owner_email}. A new link replaces any earlier one.'
    elif message.status == 'failed':
        notice = f'The link was created, but the email could not be sent ({message.error}). Copy the link below instead.'
    else:
        notice = f'Interview email queued for {deal.owner_email}.'
    return deal_response(deal, notice=notice, sellerUrl=seller_url(token))
