"""Seller portal: no account, access only through the secret link. Everything is scoped to one interview."""
from functools import wraps

from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie

from interviews.blocks import ANSWERABLE_KINDS, answerable, tabular
from interviews.invites import InviteError, resolve, submit
from interviews.models import Interview, InterviewSuggestion, Question
from interviews.services import bump
from operations.models import AuditEvent

from .interview_views import docx_response, picture_response
from .serializers import chart_type, iso, question_image, serialize_suggestion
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
    from interviews.docx_io import workbook_payload

    return {
        'status': interview.status,
        'brand': interview.deal.organization.name,
        'companyName': interview.deal.company_name,
        'workbook': workbook_payload(interview),  # the same cover and look as the Word file the seller can download
        'lastSavedAt': iso(interview.updated_at),
        'questions': [{
            'id': str(q.id), 'text': q.prompt, 'section': q.section_title, 'answer': q.answer or '',
            'confirmed': q.answer_state == Question.AnswerState.CONFIRMED,
            'notApplicable': q.answer_state == Question.AnswerState.NOT_APPLICABLE,
            'required': q.is_required, 'naReason': q.na_reason or '',
            'kind': q.kind, 'columns': q.columns or [], 'allowNa': q.allow_na, 'image': question_image(q),
            'chartType': chart_type(q), 'addedBy': (q.settings or {}).get('addedBy'),
        } for q in interview.questions.all()],
        'suggestions': [serialize_suggestion(s) for s in interview.suggestions.all()],
    }


@seller_view('GET')
def seller_image(request, interview, file_id):
    """A picture placed in this interview (a picture block); no other file of the deal is reachable from the link."""
    question = interview.questions.filter(attachment_id=file_id, attachment__deleted_at__isnull=True) \
        .select_related('attachment').first()
    if question is None:
        raise ApiError('Picture not found', status=404)
    return picture_response(question.attachment)


@ensure_csrf_cookie
@seller_view('GET')
def seller_interview(request, interview):
    # Sellers have no accounts: a signed-in user here is the broker (or staff) previewing the link, not the client.
    if interview.invite_opened_at is None and not request.user.is_authenticated:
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
            if not answerable(question.kind):
                continue  # a note or a picture: nothing to answer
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
        if changed:  # the client is completing the interview only once an answer actually changed
            if interview.status == Interview.Status.SENT:
                interview.status = Interview.Status.IN_PROGRESS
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


PICTURE_TYPES = ('.png', '.jpg', '.jpeg')


def block_call(func, *args):
    from interviews.seller_blocks import BlockError

    try:
        return func(*args)
    except BlockError as exc:
        raise ApiError(str(exc), status=exc.status)


@seller_view('POST', writes=True)
def seller_blocks(request, interview):
    """Add a table, chart or picture after a question: JSON {after, kind, text?, columns?, chartType?}, or for a
    picture a form with after, kind=image, text and the file (checked and saved without its metadata)."""
    from pathlib import Path

    from interviews import seller_blocks as blocks

    multipart = request.content_type.startswith('multipart/')
    data = request.POST if multipart else read_json(request)
    kind = str(data.get('kind') or '')
    block_call(blocks.check_add, interview, data.get('after'), kind)  # before anything is stored
    picture = None
    if kind == 'image':
        upload = request.FILES.get('file')
        if upload is None:
            raise ApiError('Choose the picture to add')
        if Path(upload.name).suffix.lower() not in PICTURE_TYPES:
            raise ApiError('The picture must be a .png or .jpg file')
        picture = save_upload(interview.deal, upload, 'image', user=None, seller=True)
    columns = None if multipart else data.get('columns')
    block = block_call(blocks.add_block, interview, data.get('after'), kind, data.get('text'), columns,
                       data.get('chartType'), picture)
    seller_audit(interview, 'seller.block_added', {'question': str(block.id), 'kind': kind,
                                                   'after': str(data.get('after'))})
    return JsonResponse({'interview': serialize_for_seller(interview), 'block': str(block.id)}, status=201)


@seller_view('PATCH', 'DELETE', writes=True)
def seller_block(request, interview, block_id):
    """Change ({text?, columns?, chartType?}) or remove a table, chart or picture the seller added. Removing a picture
    the seller uploaded also removes the file, unless something else uses it."""
    from django.utils import timezone

    from interviews import seller_blocks as blocks

    from .views import file_in_use

    if request.method == 'PATCH':
        block_call(blocks.change_block, interview, block_id, read_json(request))
        return JsonResponse({'interview': serialize_for_seller(interview)})
    picture = block_call(blocks.remove_block, interview, block_id)
    if picture is not None and picture.uploaded_by_seller and picture.deleted_at is None and not picture.cim_use \
            and file_in_use(picture) is None:
        picture.deleted_at = timezone.now()
        picture.save(update_fields=['deleted_at'])
    seller_audit(interview, 'seller.block_removed', {'question': str(block_id)})
    return JsonResponse({'interview': serialize_for_seller(interview)})


@seller_view('POST', writes=True)
def seller_import(request, interview):
    """The seller fills the downloaded Word workbook and uploads it: its Seller Response cells become the answers.

    Rows are matched to questions by section and question text (or by position when the lists line up). With
    confirm=1 ("I confirm the answers in this document are accurate") the answers count as confirmed, except a
    suggestion left unchanged under its SUGGESTED label: the seller accepts one by deleting the label or editing it."""
    from pathlib import Path

    from interviews.docx_io import as_chart_row, cell_answer, import_interview, match_rows, norm_text

    from .interview_views import MAX_DOCX_BYTES

    upload = request.FILES.get('file')
    if upload is None:
        raise ApiError('No file was sent')
    if Path(upload.name).suffix.lower() != '.docx':
        raise ApiError('Please upload the Word (.docx) document you downloaded from this page')
    if upload.size > MAX_DOCX_BYTES:
        raise ApiError('The Word file is larger than 10 MB')
    try:
        rows = [r for r in import_interview(upload.read()) if answerable(r['kind'])]
    except ValueError as exc:
        raise ApiError(str(exc))
    confirm = str(request.POST.get('confirm') or '') in ('1', 'true', 'on')

    questions = list(interview.questions.filter(kind__in=ANSWERABLE_KINDS).order_by('section_position', 'position'))
    now = timezone.now()
    imported = unmatched = 0
    with transaction.atomic():
        for row, question in match_rows(questions, rows):
            if question is None:
                unmatched += 1
                continue
            if question.kind == 'chart':
                row = as_chart_row(row)  # the "Chart: <type>" line is the broker's; the seller fills the rows
            if row['notApplicable'] and not question.allow_na:
                continue  # N/A is not allowed for this question; keep what is there
            if row['notApplicable']:
                state, answer, reason = Question.AnswerState.NOT_APPLICABLE, question.answer, row['naReason'][:1000] or question.na_reason
            else:
                text = row['answer'].strip()
                if not text and (question.answer or question.answer_state == Question.AnswerState.NOT_APPLICABLE):
                    continue  # a blank cell (e.g. an older download) never erases an answer given on the page
                if tabular(question.kind):
                    text = cell_answer(question, text)
                if row['suggested'] and norm_text(text) == norm_text(question.answer):
                    continue  # still under the SUGGESTED label and unchanged: the seller has not accepted it yet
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
