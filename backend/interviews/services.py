"""Interview generation, editing and versioning. All writes go through here so versions stay consistent."""
import re

from django.db import transaction
from django.utils import timezone

from .library import DEFAULT_QUESTIONS, INDUSTRY_LIBRARY, looks_like_answer, normalize_prompt
from .models import Interview, InterviewSuggestion, InterviewVersion, Question, QuestionTemplate

# Only the client's main questionnaire for the industry is used; later keys are fallbacks when it is missing.
CLOSING_SECTION = 'Additional Information'
CLOSING_PROMPT = 'Is there anything else a buyer should know about the business that was not covered above?'
# Questions the AI adds for this company and for its industry (interviews.tailoring), in this order at the end.
TAILORED_SECTION = 'Company-Specific Questions'
INDUSTRY_SECTION = 'Industry-Specific Questions'
AI_SECTIONS = (TAILORED_SECTION, INDUSTRY_SECTION)
# Answers the system filled in. Regenerate rebuilds these; every other answer is human work and is kept.
AUTOMATIC_SOURCES = ('Broker intake:', 'From intake', 'AI draft')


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


def _words(prompt):
    return ' ' + re.sub(r'[^a-z0-9]+', ' ', prompt.lower()).strip() + ' '


def _asks_for_domains(words):
    # Not "Name and address of the business that owns the domains" or "assets other than the domain names".
    return ' domain' in words and ' name and address ' not in words and ' other than ' not in words


def _asks_for_overview(words):
    return (' overview ' in words and (' business ' in words or ' company ' in words)
            and ' operations ' not in words)


DESCRIBE_RE = re.compile(r' (describe|overview) ')
PRODUCTS_RE = re.compile(r' (products?|services?) ')
# "Describe how your products are sourced", "...the technologies used": specific topics, not the overview.
NOT_AN_OVERVIEW_RE = re.compile(r' (how|where|process|sourced?|technolog\w*|support|ship\w*|pric\w*|operations) ')


def _asks_for_products(words):
    return bool(DESCRIBE_RE.search(words) and PRODUCTS_RE.search(words)) and not NOT_AN_OVERVIEW_RE.search(words)


def intake_answers(deal, prompts):
    """{index: (answer, source)} for the few questions the broker's intake answers outright (INT-03): the website
    goes into the first question that lists the domains, the business description into the single overview
    question (else the first products/services description). Nothing is guessed; the AI job suggests the rest."""
    words = [_words(p) for p in prompts]
    answers = {}
    if deal.website:
        index = next((i for i, w in enumerate(words) if _asks_for_domains(w)), None)
        if index is not None:
            answers[index] = (deal.website, 'From intake: website')
    if deal.description:
        index = next((i for i, w in enumerate(words) if _asks_for_overview(w) and i not in answers), None)
        if index is None:
            index = next((i for i, w in enumerate(words) if _asks_for_products(w) and i not in answers), None)
        if index is not None:
            answers[index] = (deal.description, 'From intake: business description')
    return answers


def keeps_answer(question):
    """Human work survives Regenerate: confirmed and N/A answers and anything typed by the broker or seller."""
    if question.answer_state in (Question.AnswerState.CONFIRMED, Question.AnswerState.NOT_APPLICABLE):
        return True
    return bool((question.answer or '').strip()) and not (question.prefill_source or '').startswith(AUTOMATIC_SOURCES)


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


def lock(interview):
    """Take the interview's row lock before any question lock (the AI job does the same, so two writers never
    deadlock) and refresh the caller's copy under it, so bump() counts from the latest version. Call inside a
    transaction."""
    list(Interview.objects.select_for_update().filter(pk=interview.pk).values_list('pk', flat=True))
    interview.refresh_from_db()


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
    intake = intake_answers(deal, [prompt for _section, prompt, _source in rows])
    for position, (section, prompt, _source) in enumerate(rows):
        sections.setdefault(section, len(sections))
        answer, source = intake.get(position, (None, None))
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

    items: [{'id': str|None, 'text', 'answer', 'section', 'required', 'kind'?, 'columns'?, 'allowNa'?, 'confirmed'?,
             'notApplicable'?, 'naReason'?}]
    Never called for a submitted interview: it is read-only once the seller submits.
    """
    lock(interview)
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
        if item.get('notApplicable') and kind == 'question' and question.allow_na:  # Word import: "N/A - reason"
            question.answer, question.answer_state, question.confirmed_at = None, Question.AnswerState.NOT_APPLICABLE, None
            question.na_reason = (str(item.get('naReason') or '').strip() or question.na_reason or '')[:1000] or None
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
    lock(interview)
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
    lock(interview)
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
    lock(interview)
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


def _answer_fields(question):
    return {'answer': question.answer, 'answer_state': question.answer_state, 'prefill_source': question.prefill_source,
            'confirmed_at': question.confirmed_at, 'na_reason': question.na_reason}


@transaction.atomic
def regenerate(interview):
    """Rebuild the questions from the library and the (edited) intake. Human answers (keeps_answer) stay with
    their question when its wording matches a new question; answers the system filled in are rebuilt from the
    intake, and the AI job (queued by the caller) drafts suggestions again. Answered company- and industry-specific
    questions are kept as they are; the AI job adds the others again. Only before the interview is sent."""
    lock(interview)
    if interview.status not in REGENERATE_STATUSES:
        raise ValueError('The interview was already sent to the seller; edit it instead of regenerating it')
    deal = interview.deal
    current = list(interview.questions.select_for_update())
    old = {normalize_prompt(q.prompt): q for q in current}
    rows = _library_rows(deal.industry) + [(CLOSING_SECTION, CLOSING_PROMPT, 'generator')]
    prompts = [prompt for _section, prompt, _source in rows]
    intake = intake_answers(deal, prompts)
    interview.questions.all().delete()
    sections, kept = {}, 0
    for position, (section, prompt, _source) in enumerate(rows):
        sections.setdefault(section, len(sections))
        previous = old.get(normalize_prompt(prompt))
        if previous and keeps_answer(previous):
            kept += 1
            fields = _answer_fields(previous)
        else:
            answer, source = intake.get(position, (None, None))
            fields = {'answer': answer, 'prefill_source': source,
                      'answer_state': Question.AnswerState.PREFILLED if answer else Question.AnswerState.OPEN}
        Question.objects.create(
            interview=interview, section_title=section[:200], section_position=sections[section], position=position,
            prompt=prompt, is_required=prompt != CLOSING_PROMPT, **fields,
        )
    library = {normalize_prompt(p) for p in prompts}
    tailored = [q for q in current if q.section_title in AI_SECTIONS and keeps_answer(q)
                and normalize_prompt(q.prompt) not in library]
    for position, question in enumerate(tailored, start=len(rows)):
        Question.objects.create(
            interview=interview, section_title=question.section_title,
            section_position=len(sections) + AI_SECTIONS.index(question.section_title), position=position,
            prompt=question.prompt, is_required=question.is_required, kind=question.kind, columns=question.columns,
            allow_na=question.allow_na, **_answer_fields(question),
        )
    kept += len(tailored)
    bump(interview, status=Interview.Status.EDITED, approved_at=None)
    return kept, len(rows) + len(tailored)
