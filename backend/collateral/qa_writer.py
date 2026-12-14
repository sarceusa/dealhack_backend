"""Buyer Q&A, "Draft answers with AI" (QNA-01): the AI answers the questions that have no answer yet, from the approved
CIM and the key figures (the listing writer's sources: identifiers already replaced by neutral phrases).

Only empty answers are filled; the broker's text is never overwritten. A drafted answer stays "Needs fact check" and
carries the "AI draft" label (qa.save) until the broker edits it, so the approval gate is unchanged. A reply is refused
when it answers a question it was not asked, uses a figure the material does not contain, uses internal wording, or
names the business. A question the material does not cover stays empty: nothing is invented.
"""
import json
import re

from operations.ai import AiBlocked, AiRejected, ai_complete, extract_json

from . import listing_rules, qa
from .listing_writer import _content_problem, _redactions, redact, sources
from .writer import _reason

KIND = 'qa_draft'
AGENT = 'qa_writer'
BATCH = 15  # questions per AI call
SOURCE = 'AI draft from: approved CIM'
YEAR_RE = re.compile(r'\b(?:19|20)\d{2}\b')

SYSTEM = (
    'You draft answers to the questions a buyer asks about a business for sale. A broker fact-checks every answer '
    'before buyers see it. Use only the facts given: an anonymised CIM and key figures.\n'
    'Rules:\n'
    '- Answer in one to four plain sentences. No headings, bullet points or markdown.\n'
    '- Never name the business, its website, owner, staff, customers or suppliers; write "the company", "the owner".\n'
    '- Use only figures that appear in the facts, written as they appear there. Do not estimate, project, round or '
    'add reasons the facts do not give.\n'
    '- If the facts do not answer a question, give an empty answer for it.\n'
    'Reply with JSON only: {"answers": [{"index": <the question\'s index>, "answer": "..."}]}'
)


def _parse(reply, asked):
    """{index: answer} for the questions of this batch. Raises ValueError."""
    data = extract_json(reply)
    answers = data.get('answers') if isinstance(data, dict) else None
    if not isinstance(answers, list):
        raise ValueError('expected {"answers": [{"index": 1, "answer": "..."}]}')
    found = {}
    for entry in answers:
        if not isinstance(entry, dict) or not isinstance(entry.get('answer', ''), str):
            raise ValueError('each answer must be {"index": <number>, "answer": "<text>"}')
        index = entry.get('index')
        if index not in asked:
            raise ValueError(f'it answers question {index}, which was not asked')
        found[index] = ' '.join(entry.get('answer', '').split())[:6000]
    return found


def _problem(deal, found, allowed):
    for index, answer in found.items():
        if not answer:
            continue
        leaks = listing_rules._leaks(deal, answer)
        if leaks:
            return f'the answer to question {index} is not anonymous: contains {", ".join(leaks)}'
        problem = _content_problem(answer, allowed)
        if problem:
            return f'the answer to question {index} has {problem}'
    return None


def _ask(deal, request, material, batch, rules):
    """{index: answer} for one batch of (index, question)."""
    asked = {index for index, _ in batch}
    questions = [{'index': index, 'question': redact(question, rules)} for index, question in batch]
    # Figures must come from the material; only the years a question names may be repeated in its answer.
    allowed = '\n'.join([material, *(year for q in questions for year in YEAR_RE.findall(q['question']))])

    def validate(reply):
        try:
            found = _parse(reply, asked)
        except ValueError as exc:
            return str(exc) or 'not valid JSON'
        return _problem(deal, found, allowed)

    prompt = 'Answer these buyer questions from the facts.\n' + json.dumps(
        {'facts': request, 'questions': questions}, ensure_ascii=False)
    reply = ai_complete(KIND, prompt, system=SYSTEM, deal=deal, agent=AGENT, confidential=True, use_cache=False,
                        validate=validate)
    return _parse(reply, asked)


def draft(deal):
    """Fill the empty answers of the latest pack. Returns {'pack', 'drafted', 'empty', 'problem'}. Raises qa.QaError."""
    from .listings import approved_cim

    if approved_cim(deal) is None:
        raise qa.QaError('Approve the CIM first: answers are drafted from the approved CIM.', status=409)
    pack = qa.latest(deal)
    items = list(pack.items) if pack else []
    empty = [(n, item['question']) for n, item in enumerate(items, start=1) if not item['answer']]
    if not empty:
        raise qa.QaError('Every question already has an answer.' if items else 'Add the buyer questions first.',
                         status=409)
    request, material = sources(deal)
    rules = _redactions(deal)
    drafted, problem = [], None  # [(question, answer)]
    for start in range(0, len(empty), BATCH):
        try:
            found = _ask(deal, request, material, empty[start:start + BATCH], rules)
        except AiRejected as exc:
            problem = f"The AI's answers could not be used ({_reason(exc)}). Try again."
            break
        except AiBlocked as exc:
            if not drafted:
                raise qa.QaError(str(exc), status=503)
            problem = str(exc)
            break
        drafted += [(items[index - 1]['question'], answer) for index, answer in found.items() if answer]
    if not drafted and problem:
        raise qa.QaError(problem, status=409)
    filled = 0
    if drafted:  # merged into the pack as it is now, under a lock (qa.fill_answers)
        pack, filled = qa.fill_answers(deal, drafted, SOURCE)
    return {'pack': pack, 'drafted': filled, 'empty': len(empty) - filled, 'problem': problem}
