"""Background job that adds AI suggestions to a Seller Interview before it is sent (INT-01..03, RES-01).

Step 1 researches the company website and the industry (deals.auto_research; once per deal, only with a real AI
provider; a research problem never stops the job). Step 2 adds company- and industry-specific questions (tailoring).
Step 3 drafts answers for open questions from the deal material only (interviews.context), which includes the facts
found on the company website. Code checks every drafted answer before it is saved: unknown question ids, numbers that
are not in the material, passages that repeat another answer and over-long answers are dropped; then a short second
AI call drops answers that do not give what their question asks for. A suggestion goes
only into a question that is still open and empty, so an answer typed while the job runs is never overwritten, and
it stays 'prefilled' until the seller or broker confirms it. One job per interview version; progress is kept in
job.checkpoint for the editor.
"""
import difflib
import logging
import re
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from dealhack.services.jobs import create_job
from dealhack.tasks import JobBlocked, enqueue, handler
from deals import auto_research
from operations.ai import AiBlocked, AiRejected, ai_complete, extract_json
from operations.models import Job

from . import tailoring
from .context import deal_material, render_material, source_label
from .models import Interview, Question
from .services import CLOSING_PROMPT, INDUSTRY_SECTION, bump

log = logging.getLogger(__name__)
KIND = 'interview_ai'
OPEN_STATUSES = tailoring.OPEN_STATUSES
ALIVE_FOR = timedelta(minutes=4)  # a run records a sign of life at least every ~2 minutes (operations.ai._alive)
BATCH = 15  # questions per AI call: their answers fit well within the reply's token limit
MAX_UNUSABLE = 3  # unusable replies in a row that stop the run (the model or service is not working)
MAX_ANSWER = 1200
SIMILAR = 0.85  # answers at least this similar to another answer repeat the same passage
MIN_COMPARE = 40  # short facts ("Shopify") may legitimately repeat
NUMBER_RE = re.compile(r'\d[\d,]*(?:\.\d+)?')
_SOURCE = r'(?:the )?(?:provided |given |available )?(?:material|materials|notes|description|intake|information|documents?)'
# Non-answers ("N/A", "Unknown", "Not mentioned in the material", "The notes do not say ..."): never a suggestion.
FILLER_RE = re.compile(
    r'^(?:n/?a|none|nil|unknown|tbd|tbc|not applicable|not available|unclear|no answer|no data|no information'
    r'|(?:(?:this|that|it) is |(?:the )?(?:information|answer|details?|data) (?:is |are )?)?not '
    r'(?:mentioned|specified|provided|stated|given|known|available|included|covered|discussed|clear|disclosed)'
    rf'(?: (?:in|by|from) {_SOURCE})?'
    rf'|{_SOURCE} (?:does|do) not (?:mention|specify|say|state|include|cover|provide)\b.*'
    r'|(?:no|insufficient) (?:information|details?|data) (?:in|from|about|on)\b.*'
    r"|(?:cannot|can't|could not) be (?:determined|confirmed|answered)\b.*)$")
SYSTEM = (
    'You help an M&A broker prepare a Seller Interview. Draft answers ONLY from the MATERIAL. Rules:\n'
    '- Answer a question only when the material clearly supports it. Leave out every other question.\n'
    "- Use only the part of the material that answers that question, briefly (one to three sentences), in the "
    "seller's voice.\n"
    '- Never reuse the same passage for two questions.\n'
    '- Never guess numbers, names, dates or places that are not in the material.\n'
    '- State only what the material says. Do not infer or assume anything it does not say: for example that contracts '
    'or agreements exist, that something is NOT used or done, that a statement covers "all" or "every" item, or how '
    'many people do a task.\n'
    '- If the material answers only part of a question, answer only that part.\n'
    '- Give what the question asks for. A different fact about a related topic is not an answer: leave the question '
    'out.\n'
    'Return ONLY JSON: {"answers": [{"id": "q1", "answer": "...", "source": "description"}]}. "source" lists the '
    'material blocks used: intake, description, broker_notes, first_call, research.'
)
# Second opinion on each batch's drafted answers: a model writing many answers at once sometimes fills a question
# with a nearby fact (inventory software -> "packaging is printed locally"); judging one pair at a time catches that.
CHECK_SYSTEM = (
    'You check suggested answers for a Seller Interview before the seller sees them. For each item, decide whether '
    'the ANSWER gives the information its QUESTION asks for. true: it does, even if only in part. false: it gives '
    'other information instead (for example a different fact about a related topic), or it does not answer the '
    'question.\n'
    'Return ONLY JSON with a verdict for every item: {"verdicts": {"a1": true, "a2": false}}.'
)


def key_prefix(interview):
    return f'interview-ai:{interview.id}:'


def latest_job(interview):
    return (Job.objects.filter(kind=KIND, deal_id=interview.deal_id, idempotency_key__startswith=key_prefix(interview))
            .order_by('-created_at').first())


def is_active(job):
    """Queued or running, with a sign of life (Job.updated_at) within ALIVE_FOR: a run whose worker stopped (a deploy
    or restart) no longer locks the interview after a few minutes. A queued job with an error waits for a retry that
    only Celery makes."""
    if job is None or job.updated_at <= timezone.now() - ALIVE_FOR:
        return False
    return job.status == Job.Status.RUNNING or (job.status == Job.Status.QUEUED and not job.error)


BUSY = ('AI suggestions are being added to this interview, so it cannot be changed right now. Wait until they finish '
        '(the page updates by itself), then try again.')


def busy(interview):
    """True while an AI run may still write into the interview: broker changes are refused until it ends."""
    return is_active(latest_job(interview))


def enabled():
    return settings.AI_TAILOR_INTERVIEWS or settings.AI_PREFILL_INTERVIEWS


def editor_state(interview):
    """What the interview editor shows about the AI step: {state, step, done, total, added, prefilled, message,
    canRetry}. state: off (no run), queued, running, done, blocked (reason in message) or failed."""
    job = latest_job(interview)
    open_for_ai = interview.status in OPEN_STATUSES and enabled()
    checkpoint = (job.checkpoint or {}) if job else {}
    active = is_active(job)
    if job is None:
        state, message = 'off', ''
    elif active:
        state, message = job.status, ''
    elif job.status == Job.Status.SUCCEEDED:
        state, message = 'done', checkpoint.get('message') or ''
    elif job.status == Job.Status.BLOCKED:
        state, message = 'blocked', job.error or 'The AI step could not run.'
    else:  # failed, waiting for a retry that inline mode never makes, or stalled
        state = 'failed'
        message = f'The AI step failed: {job.error[:300]}' if job.error else 'The AI step stopped before it finished.'
    return {'state': state, 'step': checkpoint.get('step', ''), 'done': checkpoint.get('done', 0),
            'total': checkpoint.get('total', 0), 'added': checkpoint.get('added', 0),
            'prefilled': checkpoint.get('prefilled', 0), 'message': message, 'canRetry': open_for_ai and not active}


def schedule(interview, retry=False):
    """Queue the AI job for the interview's current version; retry=True queues another one for the same version.
    Returns the job, or None when AI suggestions are switched off."""
    if interview is None or not enabled():
        return None
    key = f'{key_prefix(interview)}v{interview.version}'
    if retry:
        runs = Job.objects.filter(Q(idempotency_key=key) | Q(idempotency_key__startswith=f'{key}:retry')).count()
        key = f'{key}:retry{runs}'
    job, created = create_job(kind=KIND, idempotency_key=key, deal=interview.deal)
    if created:
        job.checkpoint = {'interview_id': str(interview.id), 'step': 'queued'}
        job.save(update_fields=['checkpoint', 'updated_at'])
        enqueue(job)
    return job


def _progress(job, **changes):
    """Keep the job's checkpoint current, in memory (it becomes the final checkpoint) and for pollers."""
    job.checkpoint = {**job.checkpoint, **changes}
    Job.objects.filter(id=job.id).update(checkpoint=job.checkpoint, updated_at=timezone.now())


# ---- checks on drafted answers ----------------------------------------------------------------

def numbers(text):
    """Every number in the text, without thousands separators: '47,000 SKUs since 2019' -> {'47000', '2019'}."""
    return {n.replace(',', '') for n in NUMBER_RE.findall(text or '')}


def validate_answers(text):
    try:
        parse_answers(text)
    except ValueError as exc:
        return str(exc) or 'not valid JSON'
    return None


def parse_answers(text):
    """[{id, answer, source}] from {"answers": [...]} or a bare list. Rows that are not objects are skipped."""
    data = extract_json(text)
    if isinstance(data, dict):
        data = data.get('answers')
    if not isinstance(data, list):
        raise ValueError('expected {"answers": [...]}')
    return [row for row in data if isinstance(row, dict)]


def cap(answer):
    if len(answer) <= MAX_ANSWER:
        return answer
    cut = answer[:MAX_ANSWER]
    end = cut.rfind('. ')
    return cut[:end + 1] if end > MAX_ANSWER // 2 else cut.rsplit(' ', 1)[0] + ' …'


def is_filler(answer):
    return bool(FILLER_RE.match(answer.lower().strip(' .!;:')))


def repeats(answer, others):
    if len(answer) < MIN_COMPARE:
        return False
    low = answer.lower()
    return any(len(other) >= MIN_COMPARE and difflib.SequenceMatcher(None, low, other.lower()).ratio() >= SIMILAR
               for other in others)


def check(rows, refs, material, known, others):
    """(accepted [(question, answer, source label)], dropped count). `others` grows with each accepted answer."""
    accepted, dropped, used = [], 0, set()
    for row in rows:
        question = refs.get(str(row.get('id') or '').strip())
        answer = ' '.join(str(row.get('answer') or '').split())
        if question is None or question.id in used or not answer:
            dropped += 1
            continue
        allowed = known | numbers(question.prompt)
        if is_filler(answer) or not numbers(answer) <= allowed or repeats(answer, others):
            dropped += 1
            continue
        answer = cap(answer)
        used.add(question.id)
        others.append(answer)
        accepted.append((question, answer, source_label(row.get('source'), material)))
    return accepted, dropped


def parse_verdicts(text, refs):
    """{ref: bool} from {"verdicts": {"a1": true, ...}}, with a true/false verdict for every ref."""
    data = extract_json(text)
    verdicts = data.get('verdicts') if isinstance(data, dict) else None
    if not isinstance(verdicts, dict) or not all(isinstance(verdicts.get(ref), bool) for ref in refs):
        raise ValueError('expected {"verdicts": {...}} with true or false for every item')
    return verdicts


def fitting(interview, job, accepted):
    """The accepted answers that give what their question asks for, judged by one short AI call (CHECK_SYSTEM).
    No call when there is nothing to judge. Raises AiRejected when the replies could not be used."""
    if not accepted:
        return []
    refs = {f'a{i}': row for i, row in enumerate(accepted, start=1)}
    lines = '\n'.join(f'{ref}: QUESTION: {" ".join(question.prompt.split())}\n    ANSWER: {answer}'
                      for ref, (question, answer, _) in refs.items())

    def validate(text):
        try:
            parse_verdicts(text, refs)
        except ValueError as exc:
            return str(exc) or 'not valid JSON'
        return None

    reply = ai_complete('interview_check', f'ITEMS:\n{lines}', system=CHECK_SYSTEM, deal=interview.deal, job=job,
                        agent='interview', confidential=True, validate=validate)
    verdicts = parse_verdicts(reply, refs)
    return [row for ref, row in refs.items() if verdicts[ref]]


# ---- saving -----------------------------------------------------------------------------------

class Stopped(Exception):
    """The interview was approved or sent while the job ran: nothing more is added."""


def save_answers(interview, accepted):
    """Write accepted answers into questions that are still open and empty. Returns how many were written."""
    written = 0
    with transaction.atomic():
        if Interview.objects.select_for_update().get(id=interview.id).status not in OPEN_STATUSES:
            raise Stopped
        rows = {q.id: q for q in Question.objects.select_for_update().filter(id__in=[q.id for q, _, _ in accepted])}
        for question, answer, source in accepted:
            row = rows.get(question.id)
            if row is None or row.answer_state != Question.AnswerState.OPEN or (row.answer or '').strip():
                continue  # answered (or removed) while the AI was drafting
            row.answer, row.answer_state, row.prefill_source = answer, Question.AnswerState.PREFILLED, source
            row.row_version += 1
            row.save(update_fields=['answer', 'answer_state', 'prefill_source', 'row_version', 'updated_at'])
            written += 1
    return written


def new_version(interview, result):
    """One interview version for everything this run added (the editor reloads on a version change)."""
    if not (result['added'] or result['prefilled']):
        return
    with transaction.atomic():
        bump(Interview.objects.select_for_update().get(id=interview.id), note='AI suggestions added')


def open_questions(interview):
    return [q for q in interview.questions.all()
            if q.kind == 'question' and q.answer_state == Question.AnswerState.OPEN and not (q.answer or '').strip()
            and q.prompt != CLOSING_PROMPT]


def prefill(job, interview, material, result):
    """Draft answers batch by batch; result counts are updated as batches are saved.

    A batch whose replies could not be used (AiRejected: cut off, invalid) is tried again in two halves; a half that
    fails too is skipped and its questions stay open. MAX_UNUSABLE unusable replies in a row stop the run; rate-limit
    and set-up problems (AiBlocked) stop it at once. Answers that pass the code checks are saved only when the fit
    check (fitting) judges that they answer their question; when its replies cannot be used, they are skipped."""
    questions = open_questions(interview)
    batches = [questions[i:i + BATCH] for i in range(0, len(questions), BATCH)]
    _progress(job, step='prefill', done=0, total=len(batches))
    text = render_material(material)
    known = numbers(text)
    others = [q.answer for q in interview.questions.all() if (q.answer or '').strip()]
    unusable = 0
    for number, batch in enumerate(batches, start=1):
        parts = [batch]
        while parts:
            part = parts.pop(0)
            refs = {f'q{i}': q for i, q in enumerate(part, start=1)}
            lines = '\n'.join(f'{ref}: {" ".join(q.prompt.split())}' for ref, q in refs.items())
            try:
                reply = ai_complete('interview_prefill', f'MATERIAL:\n{text}\n\nQUESTIONS:\n{lines}', system=SYSTEM,
                                    deal=interview.deal, job=job, agent='interview', confidential=True,
                                    validate=validate_answers)
            except AiRejected as exc:
                unusable += 1
                if unusable >= MAX_UNUSABLE:
                    raise AiBlocked(f"The AI's replies could not be used ({exc}). Try again later.") from exc
                if part is batch and len(part) > 1:
                    parts = [part[:len(part) // 2], part[len(part) // 2:]]
                else:
                    result['skipped'] += len(part)
                continue
            unusable = 0
            accepted, dropped = check(parse_answers(reply), refs, material, known, others)
            try:
                kept = fitting(interview, job, accepted)
            except AiRejected:
                kept = None  # not judged: none of them is saved
            for row in accepted:
                if kept is None or row not in kept:
                    others.remove(row[1])  # never saved, so later answers may use the same passage
            if kept is None:
                result['skipped'] += len(accepted)
            else:
                result['prefilled'] += save_answers(interview, kept)
                dropped += len(accepted) - len(kept)
            result['dropped'] += dropped
        _progress(job, done=number, prefilled=result['prefilled'], dropped=result['dropped'], skipped=result['skipped'])


def sentence(text):
    text = str(text).strip()
    return text if text.endswith(('.', '!', '?')) else text + '.'


def plural(count, noun):
    return f"{count} {noun}{'s' if count != 1 else ''}"


def summary(result):
    industry = result.get('industry_added', 0)
    parts = []
    if result['added'] - industry:
        parts.append(plural(result['added'] - industry, 'company-specific question'))
    if industry:
        parts.append(plural(industry, 'industry-specific question'))
    if result['prefilled']:
        parts.append(plural(result['prefilled'], 'suggested answer'))
    skipped = result.get('skipped', 0)
    skipped = (f" {skipped} question{'s were' if skipped != 1 else ' was'} left without a suggestion because the "
               "AI's replies could not be used.") if skipped else ''
    if not parts:
        return 'The intake and first-call notes did not support any further suggested answers.' + skipped
    confirm = ' Suggested answers stay unconfirmed until the seller checks them.' if result['prefilled'] else ''
    listed = ', '.join(parts[:-1]) + ' and ' + parts[-1] if len(parts) > 1 else parts[0]
    return f'Added {listed}.' + confirm + skipped


def research(job, deal, notes):
    """The research step (deals.auto_research): its message goes first in the job's message. Research is advisory,
    so any problem in it is reported and the job goes on."""
    _progress(job, step='research')
    try:
        found = auto_research.run(deal, job)
    except Exception:
        log.exception('Research for deal %s failed', deal.id)
        found = {'website': 0, 'industry': 0,
                 'message': 'Research could not be completed because of an unexpected error; the suggestions were '
                            'drafted without it.'}
    if found['message']:
        notes.append(found['message'])
    _progress(job, research=found)


@handler(KIND)
def draft_suggestions(job):
    interview = Interview.objects.select_related('deal', 'deal__organization').get(id=job.checkpoint['interview_id'])
    if interview.status not in OPEN_STATUSES:
        return {**job.checkpoint, 'step': 'done', 'message': 'Skipped: the interview was already approved or sent.'}
    result, notes = {'added': 0, 'industry_added': 0, 'prefilled': 0, 'dropped': 0, 'skipped': 0}, []
    if auto_research.enabled():
        research(job, interview.deal, notes)
    material = deal_material(interview.deal)
    try:
        if settings.AI_TAILOR_INTERVIEWS:
            _progress(job, step='tailoring')
            try:
                added = tailoring.tailor_interview(interview, job, material)
                result['added'], result['industry_added'] = sum(added.values()), added[INDUSTRY_SECTION]
            except AiBlocked as exc:
                notes.append(sentence(f'Company- and industry-specific questions were not added: {exc}'))
            _progress(job, added=result['added'], industry_added=result['industry_added'])
        if settings.AI_PREFILL_INTERVIEWS:
            prefill(job, interview, material, result)
    except Stopped:
        notes.append('Stopped: the interview was approved or sent while suggestions were drafted.')
    except AiBlocked as exc:
        new_version(interview, result)
        _progress(job, step='blocked', **result, message=' '.join(notes))
        _tell(interview, 'interview.ai_stopped', {**result, 'reason': str(exc)[:300]})
        raise JobBlocked(str(exc))
    except Exception:  # unexpected: still make the version, so the editor shows (and keeps) what was saved
        try:
            new_version(interview, result)
        except Exception:
            log.exception('Could not record the AI suggestions version for interview %s', interview.id)
        raise
    new_version(interview, result)
    review_after(interview)
    _tell(interview, 'interview.ai_ready', result)
    return {**job.checkpoint, **result, 'step': 'done', 'message': ' '.join(notes + [summary(result)])}


def _tell(interview, action, data):
    """An audit event for the end of a run; operations.notifications tells the deal's broker in the app."""
    from operations.models import AuditEvent

    deal = interview.deal
    AuditEvent.objects.create(actor=None, organization=deal.organization, deal=deal, action=action,
                              object_type='interview', object_id=str(interview.id), data=data)


def review_after(interview):
    """INT-05: the Editor Agent reviews the interview this run produced (interviews.editorial). A problem in starting it
    never fails the suggestions run."""
    from . import editorial

    try:
        interview.refresh_from_db(fields=['version', 'status'])
        if interview.status in OPEN_STATUSES:
            editorial.schedule(interview)
    except Exception:
        log.exception('Could not start the editorial review of interview %s', interview.id)
