"""Interview generation, editing and versioning. All writes go through here so versions stay consistent."""
import re
from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone

from .blocks import ANSWERABLE_KINDS, BLOCK_KINDS, CHART_TYPES, TABULAR_KINDS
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


def _call_placeholder(description):
    """A folder made from a call whose summary says nothing about the business (D98): not an answer to copy."""
    from deals.fathom import CALL_PLACEHOLDER

    head, tail = CALL_PLACEHOLDER.split('{title}')
    return description.startswith(head) and description.endswith(tail)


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
    if deal.description and not _call_placeholder(deal.description):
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
    if q.attachment_id:  # Track A fields, likewise only when set
        row['attachmentId'] = str(q.attachment_id)
    settings = {k: v for k, v in (q.settings or {}).items() if k != 'tmpId'}  # tmpId: the editor's bookkeeping only
    if settings:
        row['settings'] = settings
    return row


def set_picture(question, stored):
    """Place a picture (an image StoredFile) on a picture block, or remove it (None). Its pixel size is kept in
    settings['imageSize'] so the pages can lay it out without opening the file."""
    from collateral.images import picture_size

    settings = dict(question.settings or {})
    if stored is None:
        question.attachment = None
        settings.pop('imageSize', None)
    elif stored.id != question.attachment_id:
        question.attachment = stored
        size = picture_size(stored)
        if size:
            settings['imageSize'] = list(size)
        else:
            settings.pop('imageSize', None)
    question.settings = settings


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


ANSWER_FIELDS = ('answer', 'answer_state', 'prefill_source', 'confirmed_at', 'na_reason')


@dataclass
class SaveResult:
    kept_answers: list = field(default_factory=list)  # rows whose answer changed since the editor's copy: answer kept
    kept_rows: list = field(default_factory=list)  # rows the editor removed that were answered meanwhile: not removed
    created: dict = field(default_factory=dict)  # {tmpId: id} for the editor's new rows


def _set_chart_type(question, kind, wanted):
    """A chart keeps settings['chartType']: the one sent, else the one it had, else a bar chart. Other blocks have none."""
    settings = dict(question.settings or {})
    if kind == 'chart':
        had = settings.get('chartType')
        settings['chartType'] = wanted if wanted in CHART_TYPES else had if had in CHART_TYPES else 'bar'
    else:
        settings.pop('chartType', None)
    if settings != (question.settings or {}):
        question.settings = settings


def _apply_item(question, item):
    """Write one editor row onto its question (all but its place). True when the row was edited from an older copy:
    its answer changed since (seller, AI), so the stored answer and block type are kept."""
    stale = not question._state.adding and 'rowVersion' in item and item['rowVersion'] != question.row_version
    before = [getattr(question, name) for name in ANSWER_FIELDS]
    kind = question.kind if stale else item.get('kind') if item.get('kind') in BLOCK_KINDS else (question.kind or 'question')
    changed_answer = (question.answer or '') != item['answer']
    question.prompt = item['text']
    columns = item.get('columns') if not stale or item.get('kind', kind) == kind else question.columns
    question.columns = [str(c)[:80] for c in (columns or [])][:8] if kind in TABULAR_KINDS else []
    question.kind = kind
    if 'attachment' in item or (kind != 'image' and question.attachment_id):
        set_picture(question, item.get('attachment') if kind == 'image' else None)
    _set_chart_type(question, kind, item.get('chartType'))
    question.is_required = item['required'] and kind in ANSWERABLE_KINDS
    if 'allowNa' in item:
        question.allow_na = bool(item['allowNa'])
    if stale:
        item = {**item, 'answer': question.answer or ''}
        item.pop('confirmed', None)
        item.pop('notApplicable', None)
        changed_answer = False
    if kind not in ANSWERABLE_KINDS:  # a note or a picture: nothing to answer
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
    if not question._state.adding and before != [getattr(question, name) for name in ANSWER_FIELDS]:
        question.row_version += 1  # only an answer change: other open copies keep their rows valid
    return stale


def _remember_tmp_id(question, tmp):
    """settings['tmpId']: the editor's temporary id of a row it added, kept until the editor lists the row by its id."""
    settings = dict(question.settings or {})
    if tmp:
        settings['tmpId'] = tmp
    else:
        settings.pop('tmpId', None)
    if settings != (question.settings or {}):
        question.settings = settings


def _removals(existing, listed, removed):
    """(ids to delete, ids kept although the editor removed them). removed=None: every row left out is deleted."""
    if removed is None:
        return [qid for qid in existing if qid not in listed], []
    delete, kept = {}, {}
    for entry in removed:
        qid = entry.get('id') or ''
        question = existing.get(qid)
        if question is None or qid in listed:
            continue  # another interview's row, an unknown id, or a row the editor still lists
        if 'rowVersion' in entry and entry['rowVersion'] != question.row_version:
            kept[qid] = True  # answered since the editor's copy: removing it would lose that answer
        else:
            delete[qid] = True
    return list(delete), list(kept)


def _final_order(listed_ids, stored, unlisted, section_of):
    """The editor's rows in its order, each row it does not list placed right after the row it follows: its
    settings.anchorId when the editor lists that row (it moves with it, into its section), else the row before it
    when the interview was loaded (same section, if they shared one). Fills section_of for the unlisted rows."""
    position = {str(q.id): n for n, q in enumerate(stored)}
    placed = set(listed_ids) | unlisted
    followers, front = {}, []
    for question in stored:
        qid = str(question.id)
        if qid not in unlisted:
            continue
        anchor = (question.settings or {}).get('anchorId')
        if anchor in listed_ids:
            followers.setdefault(anchor, []).append(qid)
            section_of[qid] = section_of[anchor]
            continue
        previous = next((p for p in reversed(stored[:position[qid]]) if str(p.id) in placed), None)
        if previous is None:
            front.append(qid)
            section_of[qid] = question.section_title
        else:
            followers.setdefault(str(previous.id), []).append(qid)
            same = previous.section_title == question.section_title
            section_of[qid] = section_of[str(previous.id)] if same else question.section_title
    order, pending = [], list(reversed(front + listed_ids))
    while pending:
        qid = pending.pop()
        order.append(qid)
        pending.extend(reversed(followers.get(qid, [])))
    return order


@transaction.atomic
def replace_questions(interview, items, removed=None):
    """Broker save. items is the editor's list, in order:
    [{'id': str|None, 'tmpId'?, 'text', 'answer', 'section', 'required', 'kind'?, 'columns'?, 'allowNa'?, 'confirmed'?,
      'notApplicable'?, 'naReason'?, 'rowVersion'?}]
    Never called for a submitted interview: it is read-only once the seller submits.

    removed=None (the Word import, older pages): the list is the whole interview and a row left out is deleted.
    removed=[{'id', 'rowVersion'}] (the editor): only those rows are deleted, unless their answer changed since the
    editor's copy; a row the editor does not know about (added by the seller, an approved suggestion or the AI after it
    loaded) is kept, after the row it follows (_final_order).

    An item whose rowVersion differs from the stored row was edited from an older copy: the answer was changed since
    (by the seller, or the AI), so the row's answer is kept and only the broker's wording, place and rules apply.
    Items without rowVersion (Word import, older pages) replace the answer as before.

    A new row keeps its tmpId (settings['tmpId']) until a save lists it by id, so the same save arriving twice (a
    retry after a lost reply, or the save sent as the tab closes while an autosave is on its way) updates that row
    instead of adding it again.
    """
    lock(interview)
    stored = list(interview.questions.select_for_update().order_by('section_position', 'position'))
    existing = {str(q.id): q for q in stored}
    by_tmp = {q.settings['tmpId']: q for q in stored if (q.settings or {}).get('tmpId')}
    result, rows, section_of, listed_ids = SaveResult(), {}, {}, []
    for item in items:
        tmp = item.get('tmpId')
        question = existing.get(item.get('id') or '')
        again = by_tmp.get(tmp) if question is None and tmp else None  # a new row this editor already saved
        question = question or again or Question(interview=interview)
        qid = str(question.id)
        if qid in rows:
            continue  # the same row twice: the first one counts
        if _apply_item(question, item):
            result.kept_answers.append(qid)
        new = question._state.adding or again is not None
        if new and tmp:
            result.created[tmp] = qid
        _remember_tmp_id(question, tmp if new else None)
        rows[qid], section_of[qid] = question, item['section']
        listed_ids.append(qid)
    deleted, result.kept_rows = _removals(existing, set(rows), removed)
    unlisted = {qid for qid in existing if qid not in rows and qid not in deleted}
    rows.update({qid: existing[qid] for qid in unlisted})
    sections = {}
    for position, qid in enumerate(_final_order(listed_ids, stored, unlisted, section_of)):
        question, section = rows[qid], section_of[qid][:200]
        sections.setdefault(section, len(sections))
        question.section_title, question.section_position, question.position = section, sections[section], position
        if qid in unlisted:
            question.save(update_fields=['section_title', 'section_position', 'position', 'updated_at'])
        else:
            question.save()
    interview.questions.filter(id__in=deleted).delete()
    status = interview.status if interview.status in (Interview.Status.SENT, Interview.Status.IN_PROGRESS) else Interview.Status.EDITED
    bump(interview, status=status)
    return result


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
    from deals.models import StoredFile

    pictures = {str(f.id): f for f in StoredFile.objects.filter(
        deal=interview.deal, category=StoredFile.Category.IMAGE, deleted_at__isnull=True,
        id__in=[r['attachmentId'] for r in rows if r.get('attachmentId')])}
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
            # A picture removed from the deal's files since then is not restored; the block stays, without it.
            attachment=pictures.get(row.get('attachmentId') or ''), settings=row.get('settings') or {},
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
    current = list(interview.questions.select_for_update().order_by('section_position', 'position'))
    old = {normalize_prompt(q.prompt): q for q in current if q.kind == 'question'}
    blocks, loose = _blocks_by_anchor(current)
    rows = _library_rows(deal.industry) + [(CLOSING_SECTION, CLOSING_PROMPT, 'generator')]
    prompts = [prompt for _section, prompt, _source in rows]
    intake = intake_answers(deal, prompts)
    library = {normalize_prompt(p) for p in prompts}
    tailored = [q for q in current if q.kind == 'question' and q.section_title in AI_SECTIONS and keeps_answer(q)
                and normalize_prompt(q.prompt) not in library]
    interview.questions.all().delete()
    entries, kept = [], 0  # (section, fields) in their new order
    for position, (section, prompt, _source) in enumerate(rows):
        previous = old.get(normalize_prompt(prompt))
        if previous and keeps_answer(previous):
            kept += 1
            fields = _answer_fields(previous)
        else:
            answer, source = intake.get(position, (None, None))
            fields = {'answer': answer, 'prefill_source': source,
                      'answer_state': Question.AnswerState.PREFILLED if answer else Question.AnswerState.OPEN}
        entries.append((section, {'prompt': prompt, 'is_required': prompt != CLOSING_PROMPT, **fields}))
        entries += [(section, _copy_fields(block)) for block in blocks.pop(normalize_prompt(prompt), [])]
    ai_entries = []
    for question in tailored:
        ai_entries.append((question.section_title, _copy_fields(question)))
        ai_entries += [(question.section_title, _copy_fields(b)) for b in blocks.pop(normalize_prompt(question.prompt), [])]
    # Blocks whose question is gone stay in their section, after the library questions.
    entries += [(block.section_title, _copy_fields(block)) for block in loose + [b for group in blocks.values() for b in group]]
    entries += ai_entries
    sections = {}
    for position, (section, fields) in enumerate(entries):
        sections.setdefault(section[:200], len(sections))
        Question.objects.create(interview=interview, section_title=section[:200], section_position=sections[section[:200]],
                                position=position, **fields)
    kept += len(tailored)
    bump(interview, status=Interview.Status.EDITED, approved_at=None)
    return kept, len(rows) + len(tailored)


def _blocks_by_anchor(current):
    """The broker's notes, tables, charts and pictures, by the question each follows ({normalized prompt: [block]}),
    and those before any question."""
    anchored, loose, anchor = {}, [], None
    for question in current:
        if question.kind == 'question':
            anchor = normalize_prompt(question.prompt)
        elif anchor is None:
            loose.append(question)
        else:
            anchored.setdefault(anchor, []).append(question)
    return anchored, loose


def _copy_fields(question):
    return {'prompt': question.prompt, 'is_required': question.is_required, 'kind': question.kind,
            'columns': question.columns, 'allow_na': question.allow_na, 'attachment_id': question.attachment_id,
            'settings': question.settings or {}, **_answer_fields(question)}
