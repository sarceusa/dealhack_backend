"""AI step that adds company-specific questions to a generated interview (INT-02). Runs as a job."""
import json

from django.conf import settings
from django.db import transaction

from dealhack.services.jobs import create_job
from dealhack.tasks import JobBlocked, enqueue, handler
from operations.ai import AiBlocked, ai_complete

from .library import normalize_prompt
from .models import Interview, Question
from .services import bump

SECTION = 'Company-Specific Questions'
MAX_NEW = 8
SYSTEM = ('You write seller-interview questions for an M&A broker. Return ONLY a JSON array of short, specific '
          'questions that are not already asked. Never invent facts about the company.')


def validate_questions(text):
    try:
        data = json.loads(text)
    except ValueError:
        return 'not valid JSON'
    if not isinstance(data, list) or not all(isinstance(x, str) and x.strip() for x in data):
        return 'expected a JSON array of question strings'
    return None


def schedule(interview):
    if not settings.AI_TAILOR_INTERVIEWS:
        return None
    job, created = create_job(kind='interview_tailoring', idempotency_key=f'tailor:{interview.id}', deal=interview.deal)
    if created:
        job.checkpoint = {'interview_id': str(interview.id)}
        job.save(update_fields=['checkpoint', 'updated_at'])
        enqueue(job)
    return job


@handler('interview_tailoring')
def tailor(job):
    interview = Interview.objects.select_related('deal').get(id=job.checkpoint['interview_id'])
    if interview.status not in (Interview.Status.GENERATED, Interview.Status.EDITED):
        return {**job.checkpoint, 'skipped': 'interview already approved or sent'}
    deal = interview.deal
    existing = [q.prompt for q in interview.questions.all()]
    payload = {'industry': deal.industry, 'description': deal.description, 'website': deal.website,
               'broker_notes': deal.broker_notes or '', 'existing_questions': existing[:120]}
    prompt = 'Suggest up to 8 company-specific seller interview questions.\n' + json.dumps(payload)
    try:
        text = ai_complete('interview_tailoring', prompt, system=SYSTEM, deal=deal, job=job, agent='interview',
                           confidential=True, validate=validate_questions)
    except AiBlocked as exc:
        raise JobBlocked(str(exc))
    seen = {normalize_prompt(p) for p in existing}
    new = [q.strip() for q in json.loads(text) if normalize_prompt(q) not in seen][:MAX_NEW]
    with transaction.atomic():
        last = interview.questions.order_by('-section_position', '-position').first()
        section_position = (last.section_position + 1) if last else 0
        position = (last.position + 1) if last else 0
        for offset, prompt_text in enumerate(new):
            Question.objects.create(interview=interview, section_title=SECTION, section_position=section_position,
                                    position=position + offset, prompt=prompt_text, prefill_source=None,
                                    is_required=False)
        if new:
            bump(interview)
    return {**job.checkpoint, 'added': len(new)}
