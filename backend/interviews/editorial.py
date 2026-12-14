"""INT-05: the Editor Agent reviews a Seller Interview before the seller sees it.

The requirement: "The independent Editor Agent must review the interview before it is presented, checking for
repetitive questions, missing information, factual accuracy, industry relevance, and professional formatting."

- Code checks: repeated questions; formatting (placeholder text, two questions in one, overlong questions, a lowercase
  start or no closing punctuation); figures in unconfirmed AI-drafted answers that the deal's material does not
  contain. Questions worded as in the approved library are the client's own text: only repeats are reported for them.
- The AI pass (agent interview_editor), two sections per call, for what code cannot judge: missing information,
  industry relevance and the accuracy of suggested answers against the material. Each reply is checked (reply_problem)
  before it is used; a section whose replies cannot be used is reported as not reviewed.

Findings are advisory ReviewItems on the interview's questions: the broker marks each one Fixed or dismisses it, and
none of them stops approving or sending the interview. A run replaces the open findings of the run before; a finding
the broker dismissed is not reported again. The review runs after the AI suggestions are drafted (prefill) and when
the broker asks for it, while the interview can still be edited.
"""
import difflib
import logging
import re

from django.db import transaction
from django.db.models import Q

from collateral.editor import split_message
from collateral.models import ReviewItem
from dealhack.services.jobs import create_job
from dealhack.tasks import enqueue, handler
from operations.ai import AiBlocked, AiRejected, ai_complete, extract_json
from operations.models import Job

from .context import deal_material, render_material
from .library import normalize_prompt
from .models import Interview, Question
from .prefill import NUMBER_RE, OPEN_STATUSES, _progress, is_active, numbers
from .services import CLOSING_PROMPT, _library_rows

log = logging.getLogger(__name__)

KIND = 'interview_review'
TASK = 'interview_editor_review'
AGENT = 'interview_editor'
CATEGORY = 'Interview Editor'  # findings of the AI pass
CHECKS = 'Interview checks'  # findings of the code checks
SECTIONS_PER_CALL = 2
MAX_FINDINGS_PER_CALL = 8
MAX_FIELD = 600
MAX_MATERIAL = 8000  # characters of the deal's material sent with each call
MAX_ANSWER = 600
LONG_QUESTION = 300  # characters
SIMILAR = 0.9  # questions at least this similar (normalized text) ask almost the same thing
MIN_SIMILAR = 25  # shorter questions ("Revenue?") are compared only for exact repeats

FINDING, OPEN = ReviewItem.Kind.FINDING, ReviewItem.Status.OPEN
EDITORIAL, FORMAT = ReviewItem.CheckType.EDITORIAL, ReviewItem.CheckType.FORMAT
MAJOR, MINOR = ReviewItem.Severity.MAJOR, ReviewItem.Severity.MINOR
DECISIONS = {'fixed': ReviewItem.Status.FIXED, 'dismissed': ReviewItem.Status.WAIVED, 'open': OPEN}
SHOWN_STATUS = {ReviewItem.Status.WAIVED: 'dismissed'}

PLACEHOLDER_RE = re.compile(r'\[[^\]]+\]|\{[^}]+\}|<[^>]+>|\b(?:TBD|TBC|XX+|lorem ipsum)\b', re.I)
TWO_ASKS_RE = re.compile(r'\b(?:and|or)\s+(?:what|how|why|when|where|who|which|whether)\b', re.I)

SYSTEM = (
    'You are the independent Editor of a Seller Interview: the questions an M&A broker sends to the owner of a '
    "business for sale. Some questions carry a suggested answer drafted from the deal's MATERIAL, which the owner "
    'will check. Review the SECTIONS given and report only real problems, the most important first:\n'
    '- missing information: something a buyer of this kind of business needs that these sections do not ask;\n'
    '- industry relevance: a question that does not fit this business or its industry;\n'
    '- factual accuracy: a suggested answer that the MATERIAL does not support;\n'
    '- repetitive questions: two questions that ask the same thing;\n'
    '- professional formatting: unclear, informal or badly written wording.\n'
    '"question" is the id of the question a finding is about; for missing information, the question after which the '
    'missing one should be added. "severity" is "major" when a buyer would be misled or the seller confused, '
    'otherwise "minor". "fix" says exactly what to change.\n'
    'Return ONLY JSON: {"findings": [{"question": "q3", "severity": "minor", "problem": "...", "fix": "..."}]}. '
    'Return {"findings": []} when nothing needs fixing.'
)


def one_line(text):
    return ' '.join(str(text or '').split())


def excerpt(text, limit=120):
    text = one_line(text)
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


# ---- code checks ------------------------------------------------------------------------------

def library_prompts(deal):
    return {normalize_prompt(p) for _section, p, _source in _library_rows(deal.industry)} | {normalize_prompt(CLOSING_PROMPT)}


def similar(a, b):
    if min(len(a), len(b)) < MIN_SIMILAR:
        return False
    matcher = difflib.SequenceMatcher(None, a, b)
    return matcher.real_quick_ratio() >= SIMILAR and matcher.quick_ratio() >= SIMILAR and matcher.ratio() >= SIMILAR


def repeat_finding(question, norm, earlier, library):
    """A finding when the question repeats one before it: the same words (major), or almost (minor). Two library
    questions that are only alike are the client's own template and are not reported."""
    for norm_before, before in earlier:
        if norm == norm_before:
            return (question, EDITORIAL, MAJOR, f'Repeats an earlier question: "{excerpt(before.prompt)}"',
                    'Remove this question, or change it so it asks something the earlier one does not.')
        if not (norm in library and norm_before in library) and similar(norm, norm_before):
            return (question, EDITORIAL, MINOR, f'Asks almost the same as an earlier question: "{excerpt(before.prompt)}"',
                    'Merge the two questions, or make clear how they differ.')
    return None


def formatting_findings(question):
    text = one_line(question.prompt)
    found = []
    placeholder = PLACEHOLDER_RE.search(text)
    if placeholder:
        found.append((question, FORMAT, MAJOR, f'Contains placeholder text: "{placeholder.group(0)}".',
                      'Replace it with the real wording before the seller sees the question.'))
    if text.count('?') > 1 or TWO_ASKS_RE.search(text):
        found.append((question, FORMAT, MINOR, 'Asks more than one thing in one question.',
                      'Split it into separate questions so each gets its own answer.'))
    if len(text) > LONG_QUESTION:
        found.append((question, FORMAT, MINOR, f'Is long ({len(text)} characters).', 'Shorten it to one clear ask.'))
    style = []
    if text[:1].islower():
        style.append('starts with a lowercase letter')
    if text[-1:] not in ('?', '.', ':', '!', ')'):
        style.append('has no closing punctuation')
    if style:
        found.append((question, FORMAT, MINOR, ' and '.join(style).capitalize() + '.',
                      'Start with a capital letter and end with a question mark or full stop.'))
    return found


def answer_finding(question, known):
    """An unconfirmed AI-drafted answer with figures that are not in the deal's material (or the question)."""
    if (question.answer_state != Question.AnswerState.PREFILLED or not (question.answer or '').strip()
            or not (question.prefill_source or '').startswith('AI draft')):
        return None
    allowed = known | numbers(question.prompt)
    extra = list(dict.fromkeys(n for n in NUMBER_RE.findall(question.answer) if n.replace(',', '') not in allowed))
    if not extra:
        return None
    return (question, EDITORIAL, MAJOR,
            f"The suggested answer has figures the deal's material does not contain: {', '.join(extra)}.",
            'Check the figures with the seller, or remove them from the suggested answer.')


def code_findings(questions, library, known):
    """[(question, check type, severity, problem, fix)] from the code checks, in question order."""
    found, earlier = [], []
    for question in questions:
        norm = normalize_prompt(question.prompt)
        repeat = repeat_finding(question, norm, earlier, library)
        if repeat:
            found.append(repeat)
        earlier.append((norm, question))
        if norm not in library:
            found += formatting_findings(question)
        drafted = answer_finding(question, known)
        if drafted:
            found.append(drafted)
    return found


# ---- the AI pass ------------------------------------------------------------------------------

def reply_problem(text, ids):
    """Why the editor's reply cannot be used, or None."""
    shape = 'expected {"findings": [{"question": "q1", "severity": "minor", "problem": "...", "fix": "..."}]}'
    try:
        data = extract_json(text)
    except ValueError:
        return 'not valid JSON'
    if not isinstance(data, dict) or not isinstance(data.get('findings'), list):
        return shape
    if len(data['findings']) > MAX_FINDINGS_PER_CALL:
        return f'at most {MAX_FINDINGS_PER_CALL} findings: report the most important'
    for entry in data['findings']:
        if not isinstance(entry, dict):
            return shape
        ref = entry.get('question')
        if ref not in ids:
            return f'question {ref} is not one of the questions to review'
        if entry.get('severity') not in ('major', 'minor'):
            return 'severity must be "major" or "minor"'
        for field in ('problem', 'fix'):
            value = entry.get(field)
            if not isinstance(value, str) or not value.strip():
                return f'each finding needs a "{field}"'
            if len(value) > MAX_FIELD:
                return f'keep each "{field}" under {MAX_FIELD} characters'
    return None


def sections_of(questions):
    """[(title, [question, ...])] in interview order."""
    sections = []
    for question in questions:
        key = (question.section_position, question.section_title)
        if not sections or sections[-1][0] != key:
            sections.append((key, []))
        sections[-1][1].append(question)
    return [(key[1], rows) for key, rows in sections]


def batch_prompt(deal, material, batch, refs):
    lines = [f'Industry: {deal.industry}', '', 'MATERIAL:', material or '(none)', '', 'SECTIONS:']
    for title, rows in batch:
        lines.append(f'## {title}')
        for question in rows:
            lines.append(f'[{refs[question.id]}] {one_line(question.prompt)}')
            if question.answer_state == Question.AnswerState.PREFILLED and (question.answer or '').strip():
                lines.append(f'    Suggested answer: {excerpt(question.answer, MAX_ANSWER)}')
    return '\n'.join(lines)


def ai_findings(job, interview, questions, material):
    """(findings, sections not reviewed, the reason the AI could not run or None). Each batch's findings are kept
    as it comes back; a batch whose replies cannot be used is counted and skipped; AiBlocked stops the pass."""
    refs = {question.id: f'q{number}' for number, question in enumerate(questions, start=1)}
    by_ref = {refs[q.id]: q for q in questions}
    sections = sections_of(questions)
    batches = [sections[i:i + SECTIONS_PER_CALL] for i in range(0, len(sections), SECTIONS_PER_CALL)]
    found, unusable, blocked = [], 0, None
    _progress(job, step='ai_review', done=0, total=len(batches))
    for number, batch in enumerate(batches, start=1):
        allowed = {refs[q.id] for _title, rows in batch for q in rows}
        try:
            text = ai_complete(TASK, batch_prompt(interview.deal, material, batch, refs), system=SYSTEM,
                               deal=interview.deal, job=job, agent=AGENT, confidential=True, use_cache=False,
                               validate=lambda reply, allowed=allowed: reply_problem(reply, allowed))
        except AiRejected:  # a subclass of AiBlocked: this batch only
            unusable += len(batch)
        except AiBlocked as exc:
            blocked = str(exc)
            break
        else:
            for entry in extract_json(text)['findings']:
                found.append((by_ref[entry['question']], EDITORIAL, entry['severity'], one_line(entry['problem']),
                              one_line(entry['fix']), CATEGORY))
        _progress(job, done=number)
    return found, unusable, blocked


# ---- storing and showing findings ---------------------------------------------------------------

def _message(problem, fix):
    return problem + (f'\nSuggested fix: {fix}' if fix else '')


def record(interview, findings):
    """Replace the interview's open findings with this run's. A finding the broker dismissed is not stored again;
    one whose question was removed meanwhile is skipped. Returns {'major': n, 'minor': n} of what was stored."""
    counts = {'major': 0, 'minor': 0}
    with transaction.atomic():
        Interview.objects.select_for_update().get(id=interview.id)  # one run writes at a time
        mine = ReviewItem.objects.filter(interview=interview, kind=FINDING, category__in=(CHECKS, CATEGORY))
        mine.filter(status=OPEN).delete()
        dismissed = set(mine.filter(status=ReviewItem.Status.WAIVED).values_list('question_id', 'message'))
        live = set(interview.questions.values_list('id', flat=True))
        for question, check, severity, problem, fix, category in findings:
            message = _message(problem, fix)[:4000]
            if question.id not in live or (question.id, message) in dismissed:
                continue
            ReviewItem.objects.create(deal=interview.deal, interview=interview, question_id=question.id, kind=FINDING,
                                      check_type=check, severity=severity, message=message, category=category)
            dismissed.add((question.id, message))  # the same finding twice in one run is stored once
            counts[severity] += 1
    return counts


def plural(count, noun):
    return f"{count} {noun}{'s' if count != 1 else ''}"


def summary(counts, unusable, blocked):
    total = counts['major'] + counts['minor']
    if total:
        parts = [plural(counts[s], s) for s in ('major', 'minor') if counts[s]]
        message = f"The editorial review found {plural(total, 'point')} to check: {' and '.join(parts)}."
    else:
        message = 'The editorial review found nothing to fix.'
    if unusable:
        message += (f" {plural(unusable, 'section')} could not be reviewed because the AI's replies could not be "
                    'used; run the review again to retry them.')
    if blocked:
        message += f' The AI review did not run: {blocked.rstrip(".")}. Only the automatic checks ran.'
    return message


def serialize(item):
    problem, fix = split_message(item.message)
    question = item.question
    return {'_id': str(item.id), 'questionId': str(question.id), 'question': excerpt(question.prompt, 160),
            'section': question.section_title, 'severity': item.severity, 'check': item.check_type,
            'message': problem, 'fix': fix, 'source': 'editor' if item.category == CATEGORY else 'checks',
            'status': SHOWN_STATUS.get(item.status, item.status)}


def decide(item, status, user):
    """The broker's decision on a finding: fixed, dismissed, or open again."""
    if status not in DECISIONS:
        raise ValueError('status must be "fixed", "dismissed" or "open"')
    item.status = DECISIONS[status]
    item.waived_by = user if status == 'dismissed' else None
    item.save(update_fields=['status', 'waived_by', 'updated_at'])


# ---- the job ----------------------------------------------------------------------------------

def key_prefix(interview):
    return f'interview-review:{interview.id}:'


def latest_job(interview):
    return (Job.objects.filter(kind=KIND, deal_id=interview.deal_id, idempotency_key__startswith=key_prefix(interview))
            .order_by('-created_at').first())


def running(interview):
    return is_active(latest_job(interview))


def schedule(interview, rerun=False):
    """Queue the review of the interview's current version; rerun=True queues another one for the same version."""
    key = f'{key_prefix(interview)}v{interview.version}'
    if rerun:
        runs = Job.objects.filter(Q(idempotency_key=key) | Q(idempotency_key__startswith=f'{key}:run')).count()
        key = f'{key}:run{runs}'
    job, created = create_job(kind=KIND, idempotency_key=key, deal=interview.deal)
    if created:
        job.checkpoint = {'interview_id': str(interview.id), 'step': 'queued'}
        job.save(update_fields=['checkpoint', 'updated_at'])
        enqueue(job)
    return job


def editor_state(interview):
    """What the interview editor shows: {state, message, canRun, counts, findings}. state: off (never run), queued,
    running, done, blocked or failed. Findings whose question was removed are left out; open ones come first."""
    job = latest_job(interview)
    active = is_active(job)
    checkpoint = (job.checkpoint or {}) if job else {}
    if job is None:
        state, message = 'off', ''
    elif active:
        state, message = job.status, ''
    elif job.status == Job.Status.SUCCEEDED:
        state, message = 'done', checkpoint.get('message') or ''
    elif job.status == Job.Status.BLOCKED:
        state, message = 'blocked', job.error or 'The editorial review could not run.'
    else:
        state = 'failed'
        message = (f'The editorial review failed: {job.error[:300]}' if job.error
                   else 'The editorial review stopped before it finished.')
    items = (ReviewItem.objects.filter(interview=interview, kind=FINDING, question__isnull=False)
             .select_related('question'))
    items = sorted(items, key=lambda f: (f.status != OPEN, f.question.section_position, f.question.position,
                                         f.severity != MAJOR, f.created_at))
    findings = [serialize(item) for item in items]
    still_open = [f for f in findings if f['status'] == OPEN]
    return {'state': state, 'message': message, 'canRun': interview.status in OPEN_STATUSES and not active,
            'counts': {'open': len(still_open), 'major': sum(f['severity'] == MAJOR for f in still_open),
                       'minor': sum(f['severity'] == MINOR for f in still_open)},
            'findings': findings}


@handler(KIND)
def review(job):
    interview = Interview.objects.select_related('deal').get(id=job.checkpoint['interview_id'])
    if interview.status not in OPEN_STATUSES:
        return {**job.checkpoint, 'step': 'done', 'message': 'Skipped: the interview was already approved or sent.'}
    deal = interview.deal
    questions = [q for q in interview.questions.order_by('section_position', 'position')
                 if q.kind == 'question' and q.prompt.strip()]
    material = render_material(deal_material(deal))
    _progress(job, step='checks')
    found = [(*finding, CHECKS) for finding in code_findings(questions, library_prompts(deal), numbers(material))]
    ai, unusable, blocked = ai_findings(job, interview, questions, material[:MAX_MATERIAL])
    counts = record(interview, found + ai)
    return {**job.checkpoint, 'step': 'done', **counts, 'unusable': unusable,
            'message': summary(counts, unusable, blocked)}
