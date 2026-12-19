"""Broker-side Seller Interview endpoints (Step 2) and deal file downloads."""
import re
from pathlib import Path

from django.conf import settings
from django.http import FileResponse, HttpResponse, JsonResponse

from deals.models import StoredFile
from interviews import services
from interviews.blocks import BLOCK_KINDS, CAPTION_OPTIONAL_KINDS, CHART_TYPES, answerable, tabular
from interviews.docx_io import added_pictures, as_chart_row, cell_answer, export_interview, import_interview, match_rows
from interviews.models import Interview, InterviewSuggestion
from operations.email import friendly_error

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


def guard_not_with_seller(interview, action):
    """Word import and version restore replace every answer at once, so they wait until the seller is done."""
    if interview.status in (Interview.Status.SENT, Interview.Status.IN_PROGRESS):
        raise ApiError(f'{action} is not available while the interview is with the seller: it would replace the '
                       f"seller's answers. Edit the questions on the page instead.", status=409)


def guard_ai_idle(interview):
    """While an AI run writes into the interview, broker changes are refused (an out-of-date full save would undo it)."""
    from interviews import prefill

    if prefill.busy(interview):
        raise ApiError(prefill.BUSY, status=409)


def clean_items(raw):
    if not isinstance(raw, list):
        raise ApiError('questions must be a list')
    items = []
    for row in raw:
        if not isinstance(row, dict):
            raise ApiError('Each question must be an object')
        text = str(row.get('text') or '').strip()
        kind = row.get('kind') if row.get('kind') in BLOCK_KINDS else None
        if not text and kind not in CAPTION_OPTIONAL_KINDS:
            continue  # the editor drops empty rows on manual save; a picture or chart may have no caption
        tmp_id = row.get('tmpId')
        items.append({
            'id': str(row.get('_id') or row.get('id') or '') or None,
            'text': text,
            'answer': str(row.get('answer') or '').strip(),
            'section': (str(row.get('section') or '').strip() or 'Company questionnaire')[:200],
            'required': row.get('required') is not False,
            **({'kind': kind} if kind else {}),
            **({'columns': [str(c) for c in row['columns'] if str(c).strip()]} if isinstance(row.get('columns'), list) else {}),
            **({'allowNa': bool(row['allowNa'])} if 'allowNa' in row else {}),
            **({'confirmed': bool(row['confirmed'])} if 'confirmed' in row else {}),
            **({'rowVersion': row['rowVersion']} if type(row.get('rowVersion')) is int else {}),
            **({'tmpId': tmp_id} if isinstance(tmp_id, str) and 0 < len(tmp_id) <= 64 else {}),
            **({'attachmentId': str(row['attachmentId'])[:64] if row['attachmentId'] else None} if 'attachmentId' in row else {}),
            **({'chartType': row['chartType']} if row.get('chartType') in CHART_TYPES else {}),
        })
    if not items:
        raise ApiError('The interview needs at least one question')
    return items


def attach_pictures(deal, items):
    """Replace each item's attachmentId with its picture (a live image file of this deal) as item['attachment'];
    None removes the picture. An item without the field keeps its picture."""
    import uuid

    wanted = {item['attachmentId'] for item in items if item.get('attachmentId')}
    try:
        ids = {str(uuid.UUID(value)) for value in wanted}
    except ValueError:
        raise ApiError('A picture must be one of the pictures uploaded to this deal')
    found = {str(f.id): f for f in StoredFile.objects.filter(deal=deal, id__in=ids, category=StoredFile.Category.IMAGE,
                                                               deleted_at__isnull=True, storage_key__isnull=False)}
    if len(found) != len(ids):
        raise ApiError('A picture must be one of the pictures uploaded to this deal')
    for item in items:
        if 'attachmentId' in item:
            value = item.pop('attachmentId')
            item['attachment'] = found[str(uuid.UUID(value))] if value else None
    return items


def clean_removed(raw):
    """The editor's removed rows: [{_id, rowVersion}]. None (key absent): an older page, whose list is the whole state."""
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise ApiError('removed must be a list')
    removed = []
    for row in raw[:2000]:
        if isinstance(row, dict) and (row.get('_id') or row.get('id')):
            entry = {'id': str(row.get('_id') or row.get('id'))[:64]}
            if type(row.get('rowVersion')) is int:
                entry['rowVersion'] = row['rowVersion']
            removed.append(entry)
    return removed


def plural(count, word):
    return f'{count} {word}{"" if count == 1 else "s"}'


@api_view('PATCH')
def interview_save(request, deal_id):
    deal = get_deal(request, deal_id)
    interview = current_interview(deal)
    # After submission the interview is read-only; follow-up questions (step 3) reopen it for re-sending.
    guard_not_submitted(interview)
    guard_ai_idle(interview)
    data = read_json(request)
    items, removed = attach_pictures(deal, clean_items(data.get('questions'))), clean_removed(data.get('removed'))
    saved = services.replace_questions(interview, items, removed=removed)
    audit(request, 'interview.saved', deal, {'version': interview.version, 'questions': len(items),
                                             'keptAnswers': len(saved.kept_answers), 'keptRows': len(saved.kept_rows)})
    notices, extra = [], {}
    if saved.kept_answers:
        notices.append(f'The seller changed {plural(len(saved.kept_answers), "answer")} while you were editing; '
                       'their answers were kept.')
        extra['keptAnswers'] = saved.kept_answers
    if saved.kept_rows:
        notices.append(f'{plural(len(saved.kept_rows), "question")} you deleted had been answered meanwhile, so '
                       f'{"it was" if len(saved.kept_rows) == 1 else "they were"} kept; delete again to remove.')
        extra['keptRows'] = saved.kept_rows
    if saved.created:
        extra['createdIds'] = saved.created
    return deal_response(deal, notice=' '.join(notices) or None, **extra)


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
    guard_not_with_seller(interview, 'Restoring an earlier version')
    guard_ai_idle(interview)
    note = str(read_json(request).get('note') or '').strip()[:300]
    try:
        services.restore_version(interview, number, note)
    except ValueError as exc:
        raise ApiError(str(exc), status=409)
    audit(request, 'interview.restored', deal, {'from': number, 'version': interview.version, 'note': note})
    return deal_response(deal, notice=f'Version {number} restored as version {interview.version}.')


@api_view('POST')
def interview_ai(request, deal_id):
    """'Try AI suggestions again': another AI run for the current version, e.g. after the free plan's limit."""
    from interviews import prefill

    deal = get_deal(request, deal_id)
    interview = current_interview(deal)
    if interview.status not in prefill.OPEN_STATUSES:
        raise ApiError('AI suggestions can only be added before the interview is approved and sent.', status=409)
    if prefill.is_active(prefill.latest_job(interview)):
        raise ApiError('AI suggestions are already being drafted for this interview.', status=409)
    job = prefill.schedule(interview, retry=True)
    if job is None:
        raise ApiError('AI suggestions are switched off on this server.', status=409)
    audit(request, 'interview.ai_requested', deal, {'version': interview.version})
    return deal_response(deal)  # the editor's progress card says the suggestions are being drafted


@api_view('POST')
def interview_ai_edit(request, deal_id):
    """The AI editing box: the AI's proposed changes to the outline for the broker's instruction (interviews.ai_edit).
    Nothing is saved: the editor previews them, applies the ones the broker keeps and autosaves."""
    from interviews import ai_edit
    from operations.ai import AiBlocked, AiRejected, quick_calls

    deal = get_deal(request, deal_id)
    interview = current_interview(deal)
    guard_not_submitted(interview)
    guard_ai_idle(interview)
    data = read_json(request)
    instruction = ' '.join(str(data.get('instruction') or '').split())
    if not instruction:
        raise ApiError('Tell the AI what to change in the interview.')
    if len(instruction) > ai_edit.MAX_INSTRUCTION:
        raise ApiError(f'Keep the instruction under {ai_edit.MAX_INSTRUCTION} characters.')
    section = ' '.join(str(data.get('section') or '').split()) or None
    if section and not interview.questions.filter(section_title=section).exists():
        raise ApiError(f'The section “{section}” is not in the interview.')
    try:
        with quick_calls():  # inside the request: one try, no waiting out a rate limit
            proposal = ai_edit.propose(interview, instruction, section)
    except AiRejected as exc:
        reason = str(exc).rsplit('attempt(s): ', 1)[-1]
        raise ApiError(f'The AI\'s proposal could not be used ({reason}). Try again, or say it another way.', status=502)
    except AiBlocked as exc:
        raise ApiError(str(exc), status=503)
    audit(request, 'interview.ai_edit_proposed', deal, {'instruction': instruction[:300], 'section': section,
                                                        'operations': len(proposal['operations']),
                                                        'leftOut': len(proposal['dropped'])})
    return JsonResponse(proposal)


@api_view('POST')
def interview_review(request, deal_id):
    """INT-05 'Run editorial review': the Editor Agent reviews the interview as it is now (interviews.editorial).
    Its findings are advisory; they never stop approval or sending."""
    from interviews import editorial, prefill

    deal = get_deal(request, deal_id)
    interview = current_interview(deal)
    if interview.status not in prefill.OPEN_STATUSES:
        raise ApiError('The editorial review runs before the interview is approved and sent.', status=409)
    if prefill.busy(interview):
        raise ApiError('AI suggestions are still being added to this interview. Run the review when they finish.',
                       status=409)
    if editorial.running(interview):
        raise ApiError('The editorial review is already running.', status=409)
    job = editorial.schedule(interview, rerun=True)
    audit(request, 'interview.review_requested', deal, {'version': interview.version})
    job.refresh_from_db()
    done = job.status == job.Status.SUCCEEDED
    return deal_response(deal, notice=(job.checkpoint or {}).get('message') if done else 'Reviewing the interview…')


@api_view('PATCH')
def interview_finding(request, deal_id, item_id):
    """The broker's decision on an editorial finding: {"status": "fixed" | "dismissed" | "open"}."""
    from collateral.models import ReviewItem
    from interviews import editorial

    deal = get_deal(request, deal_id)
    item = ReviewItem.objects.filter(id=item_id, deal=deal, interview__isnull=False,
                                     kind=ReviewItem.Kind.FINDING).first()
    if item is None:
        raise ApiError('Finding not found', status=404)
    status = read_json(request).get('status')
    try:
        editorial.decide(item, status, request.user)
    except ValueError as exc:
        raise ApiError(str(exc))
    audit(request, 'interview.finding_' + {'open': 'reopened'}.get(status, status), deal, {'finding': str(item.id)})
    return deal_response(deal)


@api_view('POST')
def interview_approve(request, deal_id):
    deal = get_deal(request, deal_id)
    interview = current_interview(deal)
    guard_ai_idle(interview)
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


def docx_filename(interview):
    """'Summit_Performance_Products_Seller_Interview_v3.docx' (ASCII only, safe in a header)."""
    company = re.sub(r'[^A-Za-z0-9]+', '_', interview.deal.company_name).strip('_')[:60] or 'Company'
    return f'{company}_Seller_Interview_v{interview.version}.docx'


def docx_response(interview):
    response = HttpResponse(export_interview(interview), content_type=DOCX_MIME)
    response['Content-Disposition'] = f'attachment; filename="{docx_filename(interview)}"'
    return response


@api_view('POST')
def interview_import(request, deal_id):
    deal = get_deal(request, deal_id)
    interview = current_interview(deal)
    guard_not_submitted(interview)
    guard_ai_idle(interview)
    upload = request.FILES.get('file')
    if upload is None:
        raise ApiError('No file was sent')
    # One "Upload Word or PDF": a PDF, or anything once the seller has the interview, fills in answers only (as the
    # seller's); before sending, a Word file is the full round trip of questions and answers.
    with_seller = interview.status in (Interview.Status.SENT, Interview.Status.IN_PROGRESS)
    if Path(upload.name).suffix.lower() == '.pdf' or with_seller or str(request.POST.get('answers') or '') == '1':
        return answers_import(request, deal, interview, upload)
    guard_not_with_seller(interview, 'Word import')
    if Path(upload.name).suffix.lower() != '.docx':
        raise ApiError('Please upload a Word (.docx) or PDF file')
    if upload.size > MAX_DOCX_BYTES:
        raise ApiError('The Word file is larger than 10 MB')
    try:
        rows = import_interview(upload.read())
    except ValueError as exc:
        raise ApiError(str(exc))
    items = import_items(list(interview.questions.order_by('section_position', 'position')), rows)
    services.replace_questions(interview, items)
    audit(request, 'interview.imported', deal, {'file': upload.name[:255], 'questions': len(items)})
    notice = f'Imported {len(items)} questions from {upload.name}.'
    pictures = added_pictures(rows)
    if pictures:
        notice += (f' {plural(pictures, "picture")} added in Word {"was" if pictures == 1 else "were"} not imported; '
                   'add pictures on the page with "Add picture".')
    return deal_response(deal, notice=notice)


def answers_import(request, deal, interview, upload):
    """The seller's completed interview sent back by email (Word, or a PDF, which is always read this way): only its
    answers are read and merged, as the seller's answers (interviews.answer_upload). The questions stay as they are,
    so this works while the seller still has the link too."""
    from interviews.answer_upload import MAX_BYTES, kind_label, merge_answers, read_rows

    from .views import save_upload

    if upload.size > MAX_BYTES:
        raise ApiError('The file is larger than 10 MB')
    try:
        rows = read_rows(upload.name, upload.read())
    except ValueError as exc:
        raise ApiError(str(exc))
    try:
        updated, unmatched, missing = merge_answers(interview, rows, confirm=False,
                                                    source=f'Seller {kind_label(upload.name)} (uploaded by the broker)',
                                                    pdf=kind_label(upload.name) == 'PDF')
    except ValueError as exc:
        raise ApiError(str(exc))
    upload.seek(0)
    try:  # keep the seller's document with the deal's files
        save_upload(deal, upload, 'supporting', user=request.user)
    except ApiError:
        pass
    audit(request, 'interview.answers_imported', deal, {'file': upload.name[:255], 'updated': updated,
                                                             'unmatched': unmatched})
    notice = f'Filled in {plural(updated, "answer")} from {upload.name}.'
    if unmatched:
        notice += f' {plural(unmatched, "row")} did not match a question and {"was" if unmatched == 1 else "were"} skipped.'
    if missing:
        notice += (f' {plural(missing, "question")} of the interview {"was" if missing == 1 else "were"} not in the '
                   'document (an older copy?); answer them on the page.')
    return deal_response(deal, notice=notice)


def import_items(questions, rows):
    """The workbook as the interview's new full state (replace_questions). A row that matches a question keeps
    that question (its id, block kind, table columns, N/A rule); an answer shown unchanged keeps its state and
    source, so confirmed answers stay confirmed. Rows without a match become new questions."""
    items = []
    for row, question in match_rows(questions, rows):
        if question is not None and question.kind == 'chart' and answerable(row['kind']):
            row = as_chart_row(row)
        item = {'id': None, 'text': row['text'], 'section': row['section'], 'required': row['required'],
                'kind': row['kind'], 'answer': row['answer'], 'notApplicable': row['notApplicable'],
                'naReason': row['naReason']}
        if question is not None:
            item['id'] = str(question.id)
            if tabular(question.kind) and answerable(row['kind']):
                item['kind'], item['columns'] = question.kind, question.columns
                if row.get('chartType'):
                    item['chartType'] = row['chartType']  # "Chart: line" typed in Word
            if row['notApplicable'] and not question.allow_na:
                item['notApplicable'] = False  # N/A is not allowed here: keep the answer it had
                item['answer'] = question.answer or ''
            elif not row['notApplicable']:
                item['answer'] = cell_answer(question, row['answer'])
        items.append(item)
    return items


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


PICTURE_TYPES = {'.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png'}


def picture_response(stored):
    """A picture shown on a page (not downloaded): the content type is chosen by the server from the stored file's
    extension, never taken from the upload; the browser must not guess another type; only this user's browser caches it."""
    ext = Path(stored.storage_key or '').suffix.lower()
    if stored.category != StoredFile.Category.IMAGE or ext not in PICTURE_TYPES:
        raise ApiError('Picture not found', status=404)
    path = (Path(settings.PRIVATE_MEDIA_ROOT) / stored.storage_key).resolve()
    if Path(settings.PRIVATE_MEDIA_ROOT).resolve() not in path.parents or not path.is_file():
        raise ApiError('Picture not found', status=404)
    response = FileResponse(open(path, 'rb'), content_type=PICTURE_TYPES[ext])
    response['Content-Disposition'] = 'inline'
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'private, max-age=3600'
    return response


@api_view('GET')
def deal_file_view(request, deal_id, file_id):
    deal = get_deal(request, deal_id)
    stored = StoredFile.objects.filter(id=file_id, deal=deal, deleted_at__isnull=True).first()
    if stored is None:
        raise ApiError('Picture not found', status=404)
    return picture_response(stored)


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
    tone = 'info'
    if message.status == 'accepted' and not settings.EMAIL_DELIVERS:
        notice = (f'The invitation for {deal.owner_email} was saved to the development outbox — not emailed. '
                  'Copy the link below to test the seller page.')
    elif message.status == 'accepted':
        notice = f'Interview emailed to {deal.owner_email}. A new link replaces any earlier one.'
    elif message.status == 'failed':
        notice = (f'The email could not be sent: {friendly_error(message.error)} The link below works: copy it to the '
                  'seller, or retry.')
        tone = 'error'
    else:
        notice = f'Sending the interview to {deal.owner_email}…'
    return deal_response(deal, notice=notice, noticeTone=tone, sellerUrl=seller_url(token))
