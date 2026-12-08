"""Seller portal: no account, access only through the secret link. Everything is scoped to one interview."""
from functools import wraps

from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie

from interviews.invites import InviteError, resolve, submit
from interviews.models import Interview, InterviewSuggestion, Question
from interviews.services import bump
from operations.models import AuditEvent

from .interview_views import docx_response
from .serializers import iso, serialize_suggestion
from .views import ApiError, api_view, read_json, save_upload

SUBMITTED_MESSAGE = ('Thank you. Your completed Seller Interview has been submitted to your broker for further '
                     'processing. No additional action is required at this time.')
MAX_ANSWER = 20000


def seller_view(*methods, writes=False):
    """Resolve the token, translate link errors, and refuse writes after submission."""
    def decorate(view):
        @api_view(*methods, auth=False)
        @wraps(view)
        def wrapper(request, token, *args, **kwargs):
            try:
                interview = resolve(token)
            except InviteError as exc:
                raise ApiError(str(exc), status=exc.status)
            if writes and interview.status == Interview.Status.SUBMITTED:
                raise ApiError('This interview was already submitted and can no longer be changed.', status=409)
            return view(request, interview, *args, **kwargs)
        return wrapper
    return decorate


def seller_audit(interview, action, data=None):
    deal = interview.deal
    AuditEvent.objects.create(actor=None, organization=deal.organization, deal=deal, action=action,
                              object_type='interview', object_id=str(interview.id), data={'by': 'seller', **(data or {})})


def serialize_for_seller(interview):
    return {
        'status': interview.status,
        'brand': interview.deal.organization.name,
        'companyName': interview.deal.company_name,
        'lastSavedAt': iso(interview.updated_at),
        'questions': [{
            'id': str(q.id), 'text': q.prompt, 'section': q.section_title, 'answer': q.answer or '',
            'confirmed': q.answer_state == Question.AnswerState.CONFIRMED,
            'notApplicable': q.answer_state == Question.AnswerState.NOT_APPLICABLE,
            'required': q.is_required, 'naReason': q.na_reason or '',
            'kind': q.kind, 'columns': q.columns or [], 'allowNa': q.allow_na,
        } for q in interview.questions.all()],
        'suggestions': [serialize_suggestion(s) for s in interview.suggestions.all()],
    }


@ensure_csrf_cookie
@seller_view('GET')
def seller_interview(request, interview):
    if interview.invite_opened_at is None:
        Interview.objects.filter(id=interview.id).update(invite_opened_at=timezone.now())
        seller_audit(interview, 'seller.opened')
    return JsonResponse({'interview': serialize_for_seller(interview)})


@seller_view('PATCH', writes=True)
def seller_answers(request, interview):
    answers = read_json(request).get('answers')
    if not isinstance(answers, list):
        raise ApiError('answers must be a list')
    with transaction.atomic():
        questions = {str(q.id): q for q in interview.questions.select_for_update()}
        changed = []
        for row in answers:
            question = questions.get(str((row or {}).get('id')))
            if question is None:
                continue
            if question.kind == 'note':
                continue  # guidance only; nothing to answer
            answer = str(row.get('answer') or '').strip()[:MAX_ANSWER]
            if row.get('notApplicable') and not question.allow_na:
                raise ApiError(f'"{question.prompt[:80]}" must be answered; Not applicable is not allowed for it')
            if row.get('notApplicable'):
                state = Question.AnswerState.NOT_APPLICABLE
            elif row.get('confirmed') and answer:
                state = Question.AnswerState.CONFIRMED
            elif answer:
                state = Question.AnswerState.PREFILLED  # answered but not yet confirmed by the seller
            else:
                state = Question.AnswerState.OPEN
            # The reason is kept when the seller undoes Not applicable, so marking it again restores it.
            na_reason = str(row.get('naReason') or '').strip()[:1000] if state == Question.AnswerState.NOT_APPLICABLE \
                else (question.na_reason or '')
            if answer == (question.answer or '') and state == question.answer_state and na_reason == (question.na_reason or ''):
                continue
            question.na_reason = na_reason or None
            if answer != (question.answer or ''):
                question.prefill_source = 'Seller'
            question.answer = answer or None
            question.answer_state = state
            question.confirmed_at = timezone.now() if state == Question.AnswerState.CONFIRMED else None
            question.row_version += 1
            question.save()
            changed.append(str(question.id))
        if changed or interview.status == Interview.Status.SENT:
            status = Interview.Status.IN_PROGRESS if interview.status == Interview.Status.SENT else interview.status
            interview.status = status
            interview.save(update_fields=['status', 'updated_at'])
        if changed:
            seller_audit(interview, 'seller.answers_saved', {'questions': changed})
    return JsonResponse({'interview': serialize_for_seller(interview)})


@seller_view('POST', writes=True)
def seller_submit(request, interview):
    try:
        submit(interview)
    except InviteError as exc:
        if exc.extra:
            return JsonResponse({'error': str(exc), **exc.extra}, status=exc.status)
        raise ApiError(str(exc), status=exc.status)
    seller_audit(interview, 'seller.submitted')
    from collateral.cim import queue_autodraft

    queue_autodraft(interview.deal)
    return JsonResponse({'interview': serialize_for_seller(interview), 'message': SUBMITTED_MESSAGE})


@seller_view('POST', writes=True)
def seller_suggestion(request, interview):
    data = read_json(request)
    text = str(data.get('text') or '').strip()
    if not text:
        raise ApiError('Please describe the information you want to add')
    InterviewSuggestion.objects.create(interview=interview, text=text[:MAX_ANSWER],
                                       answer=str(data.get('answer') or '').strip()[:MAX_ANSWER])
    bump(interview)
    seller_audit(interview, 'seller.suggestion_added')
    return JsonResponse({'interview': serialize_for_seller(interview)}, status=201)


@seller_view('POST', writes=True)
def seller_file(request, interview):
    upload = request.FILES.get('file')
    if upload is None:
        raise ApiError('No file was sent')
    stored = save_upload(interview.deal, upload, 'supporting', user=None, seller=True)
    return JsonResponse({'file': {'_id': str(stored.id), 'name': stored.original_name}}, status=201)


def _norm(text):
    return ' '.join(str(text or '').lower().split())


def _table_answer(question, text):
    """A table cell comes back as "a | b" lines (see docx_io.answer_text); store it as JSON rows again."""
    import json

    rows = [[cell.strip() for cell in line.split('|')] for line in text.splitlines() if line.strip()]
    if rows and question.columns and [_norm(c) for c in rows[0]] == [_norm(c) for c in question.columns]:
        rows = rows[1:]
    width = max(len(question.columns or []), 1)
    rows = [(row + [''] * width)[:width] for row in rows if any(row)]
    return json.dumps(rows) if rows else ''


@seller_view('POST', writes=True)
def seller_import(request, interview):
    """The seller fills the downloaded Word workbook and uploads it: its Seller Response cells become the answers.

    Rows are matched to questions by section and question text (or by position when the lists line up). With
    confirm=1 ("I confirm the answers in this document are accurate") the answers count as confirmed."""
    from pathlib import Path

    from interviews.docx_io import answer_text, import_interview

    from .interview_views import MAX_DOCX_BYTES

    upload = request.FILES.get('file')
    if upload is None:
        raise ApiError('No file was sent')
    if Path(upload.name).suffix.lower() != '.docx':
        raise ApiError('Please upload the Word (.docx) document you downloaded from this page')
    if upload.size > MAX_DOCX_BYTES:
        raise ApiError('The Word file is larger than 10 MB')
    try:
        rows = [r for r in import_interview(upload.read()) if not r['text'].startswith('Note: ')]
    except ValueError as exc:
        raise ApiError(str(exc))
    confirm = str(request.POST.get('confirm') or '') in ('1', 'true', 'on')

    questions = list(interview.questions.exclude(kind='note').order_by('section_position', 'position'))
    by_key = {(_norm(q.section_title), _norm(q.prompt)): q for q in questions}
    by_text = {}
    for q in questions:
        by_text.setdefault(_norm(q.prompt), []).append(q)
    same_order = len(rows) == len(questions)
    now = timezone.now()
    imported = unmatched = 0
    with transaction.atomic():
        for index, row in enumerate(rows):
            question = by_key.get((_norm(row['section']), _norm(row['text'])))
            if question is None and len(by_text.get(_norm(row['text']), [])) == 1:
                question = by_text[_norm(row['text'])][0]
            if question is None and same_order:
                question = questions[index]
            if question is None:
                unmatched += 1
                continue
            if row['notApplicable'] and not question.allow_na:
                continue  # N/A is not allowed for this question; keep what is there
            if row['notApplicable']:
                state, answer, reason = Question.AnswerState.NOT_APPLICABLE, question.answer, row['naReason'][:1000] or question.na_reason
            else:
                text = row['answer'].strip()
                if not text and (question.answer or question.answer_state == Question.AnswerState.NOT_APPLICABLE):
                    continue  # a blank cell (e.g. an older download) never erases an answer given on the page
                if question.kind == 'table':
                    text = (question.answer or '') if text == answer_text(question).strip() else _table_answer(question, text)
                answer, reason = text[:MAX_ANSWER] or None, question.na_reason
                state = (Question.AnswerState.CONFIRMED if confirm else Question.AnswerState.PREFILLED) if answer \
                    else Question.AnswerState.OPEN
            if (answer or None) == (question.answer or None) and state == question.answer_state \
                    and (reason or None) == (question.na_reason or None):
                continue
            if (answer or None) != (question.answer or None):
                question.prefill_source = 'Seller Word upload'
            question.answer, question.answer_state, question.na_reason = answer or None, state, reason or None
            question.confirmed_at = now if state == Question.AnswerState.CONFIRMED else None
            question.row_version += 1
            question.save()
            imported += 1
        if interview.status == Interview.Status.SENT or imported:
            interview.status = Interview.Status.IN_PROGRESS if interview.status == Interview.Status.SENT else interview.status
            interview.save(update_fields=['status', 'updated_at'])
    upload.seek(0)
    try:  # keep the uploaded workbook with the deal's files; a re-upload of the identical file is not stored twice
        save_upload(interview.deal, upload, 'supporting', user=None, seller=True)
    except ApiError:
        pass
    seller_audit(interview, 'seller.word_imported', {'file': upload.name[:255], 'updated': imported,
                                                     'unmatched': unmatched, 'confirmed': confirm})
    return JsonResponse({'interview': serialize_for_seller(interview), 'imported': imported, 'unmatched': unmatched})


@seller_view('GET')
def seller_docx(request, interview):
    return docx_response(interview)
