"""Pre-CIM completeness score and interview follow-ups (prototype renderCompleteness / renderFollowups).

The score is deterministic and weighted: company information 15, Seller Interview completion 35, financial statements
uploaded 15, financial periods complete and sourced 15, discrepancies resolved 10, add-back evidence and approval 10.
First-call material is optional and never blocks.
"""
from interviews.services import progress

from . import financials

WEIGHTS = [('intake', 'Company & broker information', 15), ('interview', 'Seller Interview completion', 35),
           ('documents', 'Financial statements uploaded', 15), ('periods', 'Financial periods complete & sourced', 15),
           ('conflicts', 'Discrepancies resolved', 10), ('addbacks', 'Add-back evidence & approval', 10)]
FOLLOWUP_SECTION = 'Follow-up questions'
THIN_ANSWER = 25


def score(deal):
    from .validity import _intake

    interview = deal.interviews.order_by('-created_at').first()
    complete, total = progress(interview) if interview else (0, 0)
    review = financials.current_review(deal)
    status = financials.review_status(deal, review)
    rows = financials.review_rows(review) if review else []
    addbacks = financials.review_addbacks(review) if review else []
    values = {
        'intake': 1.0 if _intake(deal)['state'] == 'current' else 0.0,
        'interview': complete / total if total else 0.0,
        'documents': 1.0 if deal.files.filter(category='financial', deleted_at__isnull=True, storage_key__isnull=False).exists() else 0.0,
        'periods': 1.0 if rows and not financials.reconcile(financials._rows_for_calc(review))
        and all((r.get('sourceNote') or '').strip() for r in rows) else 0.0,
        'conflicts': 1.0 if not any(not c['resolved'] for c in status['conflicts']) else 0.0,
        'addbacks': 1.0 if all(a['evidenceFileId'] and a['accepted'] for a in addbacks) else 0.0,
    }
    parts = [{'key': k, 'label': label, 'weight': w, 'value': round(values[k], 3), 'points': round(values[k] * w, 1)}
             for k, label, w in WEIGHTS]
    first_call = deal.files.filter(category='first_call', deleted_at__isnull=True).exists()
    return {'score': round(sum(p['points'] for p in parts)), 'parts': parts,
            'interview': {'complete': complete, 'total': total},
            'firstCall': 'On file' if first_call else 'Optional: never blocks'}


def followup_candidates(deal):
    """Questions that are unanswered, unconfirmed prefills, or answered too briefly."""
    interview = deal.interviews.order_by('-created_at').first()
    if interview is None:
        return []
    from interviews.blocks import answerable

    rows = []
    for number, q in enumerate(interview.questions.all(), start=1):
        if q.section_title == FOLLOWUP_SECTION or not answerable(q.kind):
            continue  # a note or a picture has nothing to follow up
        answer = (q.answer or '').strip()
        if q.answer_state == 'open' or not answer and q.answer_state != 'not_applicable':
            reason = 'Unanswered'
        elif q.answer_state == 'prefilled':
            reason = 'Prefilled, not confirmed by the seller'
        elif q.answer_state in ('answered', 'confirmed') and len(answer) < THIN_ANSWER:
            reason = f'Brief answer ({len(answer)} characters)'
        else:
            continue
        rows.append({'id': str(q.id), 'number': number, 'section': q.section_title, 'question': q.prompt,
                     'answer': answer, 'reason': reason, 'followup': f'Please expand on: {q.prompt}'})
    return rows


def add_followups(deal, ids, user):
    """Append the chosen follow-ups as a "Follow-up questions" section. A submitted interview reopens for editing:
    approve it and send it to the seller again (the seller's earlier answers are kept)."""
    from django.db import transaction

    from interviews.models import Interview, Question
    from interviews.services import bump

    chosen = {str(i) for i in ids or []}
    rows = [r for r in followup_candidates(deal) if r['id'] in chosen]
    if not rows:
        raise ValueError('Choose at least one follow-up question')
    with transaction.atomic():
        interview = deal.interviews.select_for_update().order_by('-created_at').first()
        last = interview.questions.order_by('-section_position', '-position').first()
        existing = interview.questions.filter(section_title=FOLLOWUP_SECTION)
        section_position = existing.first().section_position if existing.exists() else (last.section_position + 1 if last else 0)
        position = (last.position + 1) if last else 0
        prompts = set(existing.values_list('prompt', flat=True))
        added = 0
        for row in rows:
            if row['followup'] in prompts:
                continue
            Question.objects.create(interview=interview, section_title=FOLLOWUP_SECTION, section_position=section_position,
                                    position=position, prompt=row['followup'][:2000], is_required=True,
                                    answer_state=Question.AnswerState.OPEN)
            position += 1
            added += 1
        status = Interview.Status.EDITED if interview.status in (Interview.Status.SUBMITTED, Interview.Status.APPROVED) else None
        bump(interview, status=status)
    return added
