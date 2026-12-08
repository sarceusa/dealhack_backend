"""Interview generation, editing and versioning. All writes go through here so versions stay consistent."""
from django.db import transaction
from django.utils import timezone

from .library import DEFAULT_QUESTIONS, INDUSTRY_LIBRARY, looks_like_answer, normalize_prompt
from .models import Interview, InterviewSuggestion, InterviewVersion, Question, QuestionTemplate

# Only the client's main questionnaire for the industry is used; later keys are fallbacks when it is missing.
CLOSING_SECTION = 'Additional Information'
CLOSING_PROMPT = 'Is there anything else a buyer should know about the business that was not covered above?'


def _library_rows(industry):
    keys = INDUSTRY_LIBRARY.get(industry) or INDUSTRY_LIBRARY['Other']
    rows, seen = [], set()
    for key in keys:
        for template in QuestionTemplate.objects.filter(industry_key=key).order_by('section_position', 'position'):
            norm = normalize_prompt(template.prompt)
            if norm in seen or looks_like_answer(template.prompt):  # never show a past seller's data
                continue
            seen.add(norm)
            rows.append((template.section_title, template.prompt, f'library:{key}'))
        if rows:
            break
    if not rows:
        rows = [(section, prompt, 'library:default') for section, prompt in DEFAULT_QUESTIONS]
    return rows


def _prefill(deal, prompt):
    """Only facts the broker already entered. Everything else stays open for the seller (INT-03)."""
    norm = normalize_prompt(prompt)
    if 'domain' in norm and deal.website:
        return deal.website, 'Broker intake: website'
    if ('owner' in norm or 'shareholder' in norm) and 'percent' not in norm and deal.owner_name:
        return deal.owner_name, 'Broker intake: seller / owner name'
    if ('describe' in norm or 'overview' in norm) and ('product' in norm or 'service' in norm) and deal.description:
        return deal.description, 'Broker intake: business description'
    return None, None


def snapshot_row(q):
    row = {'id': str(q.id), 'section': q.section_title, 'text': q.prompt, 'answer': q.answer or '',
           'state': q.answer_state, 'required': q.is_required}
    # Phase 4 fields only when they differ from the default, so older snapshots compare equal.
    if q.kind != 'question':
        row['kind'] = q.kind
    if q.columns:
        row['columns'] = q.columns
    if not q.allow_na:
        row['allowNa'] = False
    if q.na_reason:
        row['naReason'] = q.na_reason
    return row


def snapshot(interview, word_file=None, note=''):
    data = [snapshot_row(q) for q in interview.questions.all()]
    defaults = {'snapshot': {'status': interview.status, 'questions': data}, 'word_file': word_file}
    if note:
        defaults['note'] = note[:500]
    version, _ = InterviewVersion.objects.update_or_create(interview=interview, number=interview.version, defaults=defaults)
    return version


def bump(interview, status=None, note='', **fields):
    interview.version += 1
    if status:
        interview.status = status
    for key, value in fields.items():
        setattr(interview, key, value)
    interview.save()
    snapshot(interview, note=note)


@transaction.atomic
def generate_initial(deal):
    """Create the first interview from the library plus broker intake (INT-01/02/03)."""
    interview = Interview.objects.create(deal=deal)
    sections = {}
    rows = _library_rows(deal.industry) + [(CLOSING_SECTION, CLOSING_PROMPT, 'generator')]
    for position, (section, prompt, _source) in enumerate(rows):
        sections.setdefault(section, len(sections))
        answer, source = _prefill(deal, prompt)
        Question.objects.create(
            interview=interview, section_title=section[:200], section_position=sections[section], position=position,
            prompt=prompt, answer=answer, prefill_source=source,
            answer_state=Question.AnswerState.PREFILLED if answer else Question.AnswerState.OPEN,
            is_required=prompt != CLOSING_PROMPT,
        )
    snapshot(interview)
    return interview


def _section_positions(items):
    positions = {}
    for item in items:
        positions.setdefault(item['section'], len(positions))
    return positions


BLOCK_KINDS = ('question', 'note', 'table')


@transaction.atomic
def replace_questions(interview, items):
    """Broker save: the list is the full desired state (order = array order; missing ids are removed).

    items: [{'id': str|None, 'text', 'answer', 'section', 'required', 'kind'?, 'columns'?, 'allowNa'?, 'confirmed'?}]
    Never called for a submitted interview: it is read-only once the seller submits.
    """
    existing = {str(q.id): q for q in interview.questions.select_for_update()}
    sections = _section_positions(items)
    keep = set()
    for position, item in enumerate(items):
        question = existing.get(item.get('id') or '')
        if question is None:
            question = Question(interview=interview)
        kind = item.get('kind') if item.get('kind') in BLOCK_KINDS else (question.kind or 'question')
        changed_answer = (question.answer or '') != item['answer']
        question.section_title = item['section'][:200]
        question.section_position = sections[item['section']]
        question.position = position
        question.prompt = item['text']
        question.kind = kind
        question.columns = [str(c)[:80] for c in (item.get('columns') or [])][:8] if kind == 'table' else []
        question.is_required = item['required'] and kind != 'note'
        if 'allowNa' in item:
            question.allow_na = bool(item['allowNa'])
        if kind == 'note':
            item = {**item, 'answer': ''}
            changed_answer = bool(question.answer)
        if changed_answer:
            question.answer = item['answer'] or None
            question.answer_state = Question.AnswerState.PREFILLED if item['answer'] else Question.AnswerState.OPEN
            question.prefill_source = 'Broker edit' if item['answer'] else None
            question.confirmed_at = None
        if item.get('confirmed') is True and question.answer:
            # The broker confirms the answer (e.g. checked with the seller by phone).
            question.answer_state, question.confirmed_at = Question.AnswerState.CONFIRMED, question.confirmed_at or timezone.now()
        elif item.get('confirmed') is False and question.answer_state == Question.AnswerState.CONFIRMED and not changed_answer:
            question.answer_state, question.confirmed_at = Question.AnswerState.PREFILLED, None
        if question.answer_state == Question.AnswerState.NOT_APPLICABLE and not question.allow_na:
            question.answer_state = Question.AnswerState.PREFILLED if question.answer else Question.AnswerState.OPEN
        if question.pk and not question._state.adding:
            question.row_version += 1
        question.save()
        keep.add(str(question.id))
    interview.questions.exclude(id__in=keep).delete()
    status = interview.status if interview.status in (Interview.Status.SENT, Interview.Status.IN_PROGRESS) else Interview.Status.EDITED
    bump(interview, status=status)


@transaction.atomic
def restore_version(interview, number, user_note=''):
    """Make an earlier version's questions and answers current again, as a new version (history is kept)."""
    version = interview.versions.filter(number=number).first()
    if version is None:
        raise ValueError(f'Version {number} not found')
    if number == interview.version:
        raise ValueError('That version is already the current one')
    interview.questions.all().delete()
    rows = version.snapshot.get('questions') or []
    sections = _section_positions([{'section': r.get('section') or 'Company questionnaire'} for r in rows])
    for position, row in enumerate(rows):
        section = (row.get('section') or 'Company questionnaire')[:200]
        state = row.get('state') if row.get('state') in Question.AnswerState.values else Question.AnswerState.OPEN
        Question.objects.create(
            interview=interview, section_title=section, section_position=sections[section], position=position,
            prompt=row.get('text') or '', answer=row.get('answer') or None, answer_state=state,
            is_required=row.get('required', True), kind=row.get('kind', 'question'), columns=row.get('columns', []),
            allow_na=row.get('allowNa', True), na_reason=row.get('naReason') or None,
            prefill_source=f'Restored from version {number}',
            confirmed_at=timezone.now() if state == Question.AnswerState.CONFIRMED else None,
        )
    keep_status = interview.status in (Interview.Status.SUBMITTED, Interview.Status.SENT, Interview.Status.IN_PROGRESS)
    note = f'Restored from version {number}' + (f': {user_note}' if user_note else '')
    bump(interview, status=None if keep_status else Interview.Status.EDITED, note=note)


@transaction.atomic
def approve(interview):
    if not interview.questions.exists():
        raise ValueError('The interview has no questions')
    if interview.status in (Interview.Status.SUBMITTED,):
        raise ValueError('The interview was already submitted by the seller')
    bump(interview, status=Interview.Status.APPROVED, approved_at=timezone.now())


@transaction.atomic
def review_suggestion(suggestion, decision, user):
    if suggestion.status != InterviewSuggestion.Status.PENDING:
        raise ValueError('This suggestion was already reviewed')
    suggestion.status = decision
    suggestion.decided_by = user
    suggestion.decided_at = timezone.now()
    suggestion.save()
    interview = suggestion.interview
    if decision == InterviewSuggestion.Status.APPROVED:
        last = interview.questions.order_by('-section_position', '-position').first()
        Question.objects.create(
            interview=interview, section_title='Seller Additions',
            section_position=(last.section_position + 1) if last else 0, position=(last.position + 1) if last else 0,
            prompt=suggestion.text, answer=suggestion.answer or None, prefill_source='Seller suggestion',
            answer_state=Question.AnswerState.CONFIRMED if suggestion.answer else Question.AnswerState.OPEN,
            is_required=False, confirmed_at=timezone.now() if suggestion.answer else None,
        )
    bump(interview)


MIN_NA_REASON = 3


def question_issue(question):
    """Why a required question is not complete yet, or None. Prefilled answers count only once confirmed, and
    Not applicable needs a short reason (prototype G1.6.2)."""
    state = question.answer_state
    if state == Question.AnswerState.CONFIRMED and (question.answer or '').strip():
        return None
    if state == Question.AnswerState.NOT_APPLICABLE:
        return None if len((question.na_reason or '').strip()) >= MIN_NA_REASON else 'Not applicable needs a reason'
    if state == Question.AnswerState.PREFILLED and (question.answer or '').strip():
        return 'Answer not confirmed yet'
    return 'Needs an answer'


def outstanding(interview):
    """[{id, number, section, text, reason}] for every required question that blocks submission."""
    rows = []
    for number, q in enumerate(interview.questions.all(), start=1):
        reason = question_issue(q) if q.is_required else None
        if reason:
            rows.append({'id': str(q.id), 'number': number, 'section': q.section_title, 'text': q.prompt, 'reason': reason})
    return rows


def progress(interview):
    required = [q for q in interview.questions.all() if q.is_required]
    done = [q for q in required if question_issue(q) is None]
    return len(done), len(required)


REGENERATE_STATUSES = (Interview.Status.GENERATED, Interview.Status.EDITED, Interview.Status.APPROVED)


@transaction.atomic
def regenerate(interview):
    """Rebuild the questions from the library and the (edited) intake. An answer is kept when its question's
    wording matches a new question; everything else starts open. Only before the interview is sent."""
    if interview.status not in REGENERATE_STATUSES:
        raise ValueError('The interview was already sent to the seller; edit it instead of regenerating it')
    deal = interview.deal
    old = {normalize_prompt(q.prompt): q for q in interview.questions.select_for_update()}
    rows = _library_rows(deal.industry) + [(CLOSING_SECTION, CLOSING_PROMPT, 'generator')]
    interview.questions.all().delete()
    sections, kept = {}, 0
    for position, (section, prompt, _source) in enumerate(rows):
        sections.setdefault(section, len(sections))
        previous = old.get(normalize_prompt(prompt))
        fields = {}
        if previous and (previous.answer or previous.answer_state == Question.AnswerState.NOT_APPLICABLE):
            kept += 1
            fields = {'answer': previous.answer, 'answer_state': previous.answer_state,
                      'prefill_source': previous.prefill_source, 'confirmed_at': previous.confirmed_at,
                      'na_reason': previous.na_reason}
        else:
            answer, source = _prefill(deal, prompt)
            fields = {'answer': answer, 'prefill_source': source,
                      'answer_state': Question.AnswerState.PREFILLED if answer else Question.AnswerState.OPEN}
        Question.objects.create(
            interview=interview, section_title=section[:200], section_position=sections[section], position=position,
            prompt=prompt, is_required=prompt != CLOSING_PROMPT, **fields,
        )
    bump(interview, status=Interview.Status.EDITED, approved_at=None)
    return kept, len(rows)
