"""AI step that adds company- and industry-specific questions to a generated interview (INT-02).

Company-specific questions ask about this business; industry-specific ones about how it stands in its industry and
market, informed by the research done when the deal was created (deals.auto_research). Runs inside the interview AI
job (interviews.prefill). The 'interview_tailoring' handler stays for jobs queued before that job existed.
"""
import json

from django.db import transaction
from django.db.models import Max

from dealhack.tasks import JobBlocked, handler
from deals.auto_research import all_facts
from operations.ai import AiBlocked, ai_complete, extract_json

from .library import normalize_prompt
from .models import Interview, Question
from .services import AI_SECTIONS, INDUSTRY_SECTION, TAILORED_SECTION, bump

LIMITS = {TAILORED_SECTION: 8, INDUSTRY_SECTION: 6}  # the most AI questions each section holds
KINDS = {TAILORED_SECTION: 'company', INDUSTRY_SECTION: 'industry'}  # reply keys
OPEN_STATUSES = (Interview.Status.GENERATED, Interview.Status.EDITED)
SYSTEM = ('You write seller-interview questions for an M&A broker, in two kinds:\n'
          '- "company": about THIS business (its products, customers, channels, suppliers, operations, people) that a '
          'buyer would need answered.\n'
          '- "industry": about how the business stands in its industry and market (demand, trends, competition, '
          'regulation, seasonality, technology), using the research when it is given.\n'
          'Ask only what the existing questions do not already ask. Keep each question short and specific. Never state '
          'facts or figures in a question. Return ONLY JSON: {"company": ["..."], "industry": ["..."]}')


def parse_questions(text):
    """{section title: [question strings]} from {"company": [...], "industry": [...]}, {"questions": [...]} or a bare
    JSON array (both company-specific). Raises ValueError otherwise."""
    data = extract_json(text)
    if isinstance(data, list) or (isinstance(data, dict) and 'questions' in data):
        data = {'company': data if isinstance(data, list) else data['questions']}
    if not isinstance(data, dict) or not any(kind in data for kind in KINDS.values()):
        raise ValueError('expected {"company": [...], "industry": [...]}')
    found = {}
    for section, kind in KINDS.items():
        rows = data.get(kind) or []
        if not isinstance(rows, list) or not all(isinstance(x, str) and x.strip() for x in rows):
            raise ValueError(f'expected "{kind}" to be a JSON list of question strings')
        found[section] = [' '.join(x.split()) for x in rows]
    return found


def validate_questions(text):
    try:
        parse_questions(text)
    except ValueError as exc:
        return str(exc) or 'not valid JSON'
    return None


def tailor_interview(interview, job, material):
    """Add company- and industry-specific questions until each section holds its LIMITS. Returns {section title:
    how many were added} (no new version: the caller makes one). Raises AiBlocked when no AI result is available."""
    deal = interview.deal
    existing = list(interview.questions.all())
    room = {section: limit - sum(1 for q in existing if q.section_title == section) for section, limit in LIMITS.items()}
    if all(count <= 0 for count in room.values()):
        return {section: 0 for section in AI_SECTIONS}
    payload = {'industry': deal.industry, 'website': deal.website or '',
               'description': material.get('description', ''), 'broker_notes': material.get('broker_notes', ''),
               'first_call': material.get('first_call', ''), 'research': all_facts(deal),
               'existing_questions': [q.prompt[:150] for q in existing[:120]]}
    wanted = ' and '.join(f'up to {room[section]} {KINDS[section]}-specific' for section in AI_SECTIONS
                          if room[section] > 0)
    prompt = f'Suggest {wanted} seller interview questions.\n' + json.dumps(payload)
    text = ai_complete('interview_tailoring', prompt, system=SYSTEM, deal=deal, job=job, agent='interview',
                       confidential=True, validate=validate_questions)
    seen = {normalize_prompt(q.prompt) for q in existing}
    new = {section: [] for section in AI_SECTIONS}
    for section, questions in parse_questions(text).items():
        for question in questions:
            norm = normalize_prompt(question)
            if norm and norm not in seen and len(new[section]) < room[section]:
                seen.add(norm)
                new[section].append(question[:500])
    with transaction.atomic():
        locked = Interview.objects.select_for_update().get(id=interview.id)
        if locked.status not in OPEN_STATUSES or not any(new.values()):
            return {section: 0 for section in AI_SECTIONS}
        # The AI sections come last, company before industry, after every other section.
        top = locked.questions.exclude(section_title__in=AI_SECTIONS).aggregate(top=Max('section_position'))['top']
        first = 0 if top is None else top + 1
        position = (locked.questions.aggregate(top=Max('position'))['top'] or 0) + 1
        for offset, section in enumerate(AI_SECTIONS):
            locked.questions.filter(section_title=section).update(section_position=first + offset)
            for prompt_text in new[section]:
                Question.objects.create(interview=locked, section_title=section, section_position=first + offset,
                                        position=position, prompt=prompt_text, prefill_source=None, is_required=False)
                position += 1
    return {section: len(new[section]) for section in AI_SECTIONS}


@handler('interview_tailoring')
def tailor(job):
    """Older single-step job: tailoring only."""
    from .context import deal_material

    interview = Interview.objects.select_related('deal').get(id=job.checkpoint['interview_id'])
    if interview.status not in OPEN_STATUSES:
        return {**job.checkpoint, 'skipped': 'interview already approved or sent'}
    try:
        added = sum(tailor_interview(interview, job, deal_material(interview.deal)).values())
    except AiBlocked as exc:
        raise JobBlocked(str(exc))
    if added:
        with transaction.atomic():
            bump(Interview.objects.select_for_update().get(id=interview.id), note='Company-specific questions added')
    return {**job.checkpoint, 'added': added}
