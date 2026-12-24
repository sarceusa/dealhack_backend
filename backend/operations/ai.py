"""Model routing, budgets, caching and the cost ledger (OPS-01, COST-01..08).

Every AI call goes through ai_complete(). It picks the cheapest active model that is allowed for the
data's sensitivity and meets the task's measured score, refuses to exceed a deal's hard budget, reuses
cached output, escalates to a stronger tier when a result fails validation, and writes one AiCall row
per attempt. Providers are adapters; "mock" runs locally for development and tests.
"""
import base64
import contextvars
import hashlib
import json
import logging
import re
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from decimal import Decimal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.conf import settings
from django.db.models import Sum
from django.utils import timezone

from dealhack.services.model_policy import NoCompliantModel, choose_model

from .models import AiCacheEntry, AiCall, AiModel, Job

logger = logging.getLogger(__name__)

TIER_ORDER = ['local', 'free', 'economy', 'premium']


class AiBlocked(Exception):
    """No compliant model, budget exhausted, or every attempt failed. Never silently degrade quality."""


class AiRejected(AiBlocked):
    """Every attempt returned a reply that could not be used (invalid or cut off, a provider or network error).
    Unlike a rate limit or a set-up problem, a smaller request may succeed."""


class TruncatedReply(RuntimeError):
    """The model stopped at the token limit: the same request would be cut off again."""


_QUICK = contextvars.ContextVar('ai_quick_calls', default=False)
_JOB = contextvars.ContextVar('ai_job', default=None)  # the job an AI call runs for (signs of life while waiting)


def _alive(job):
    """A running job's sign of life (Job.updated_at). The editor treats a job without one for a few minutes as
    stopped, so a sign is recorded before every attempt and every rate-limit wait (at most ~2 minutes apart)."""
    if job is not None:
        Job.objects.filter(id=job.id).update(updated_at=timezone.now())


@contextmanager
def quick_calls():
    """Inside a web request: a rate limit blocks at once instead of being waited out, and an unusable reply is not
    tried again, so the request ends well within the server's timeout. Background jobs wait and retry."""
    token = _QUICK.set(True)
    try:
        yield
    finally:
        _QUICK.reset(token)


def _mock_chat(request):
    """Deal chat stand-in: quotes the best source and cites it; a change request becomes a CIM suggestion."""
    sources = request.get('sources') or []
    first = sources[0] if sources else None
    answer = f"From {first['label']}: {first['text'][:160]} [{first['n']}]" if first else 'The deal has no sources on this yet.'
    question = request.get('question') or ''
    change = re.search(r'\b(change|rewrite|update|revise|edit)\b', question, re.I)
    return {'answer': answer, 'citations': [first['n']] if first else [],
            'revision': {'target': 'cim', 'instruction': question} if change else None}


def extract_json(text):
    """The JSON object or array in a model reply. Tolerates ```json fences and a short preamble or epilogue;
    raises ValueError when there is no JSON."""
    cleaned = (text or '').strip()
    fenced = re.search(r'```(?:json)?\s*(.*?)```', cleaned, re.S)
    if fenced:
        cleaned = fenced.group(1).strip()
    try:
        return json.loads(cleaned)
    except ValueError:
        pass
    starts = [i for i in (cleaned.find('{'), cleaned.find('[')) if i >= 0]
    end = max(cleaned.rfind('}'), cleaned.rfind(']'))
    if not starts or end <= min(starts):
        raise ValueError('the reply contains no JSON')
    return json.loads(cleaned[min(starts):end + 1])


# ---- providers ---------------------------------------------------------------------------------

def _mock_story(data):
    """A storyline made only of the request's own facts: the first facts as the thesis and highlights, and one fact per
    page as its message."""
    facts = data.get('facts') or []
    lines = [' '.join(str(f['answer']).split()) for f in facts] or [str(data.get('company', {}).get('description') or '')]
    first = [re.split(r'(?<=[.!?])\s+', line)[0].rstrip('.!?') for line in lines]
    first = [' '.join(f.split()[:25]) for f in first if f.strip()] or [str(data.get('company', {}).get('name') or 'The company')]
    messages = {}
    for page in data.get('pages') or []:
        own = next((f for f, line in zip(facts, first) if f['page'] == page['key']), None)
        if own is not None:
            messages[page['key']] = ' '.join(first[facts.index(own)].split()[:14])
    chosen = (first * 5)[:5]
    return {'thesis': f"{'. '.join(first[:2])}.",
            'highlights': [{'title': ' '.join(f.split()[:5]), 'evidence': f} for f in chosen], 'messages': messages}


def _mock_page(data):
    """A composed CIM page made only of its own facts (collateral.writer's request, D85): the answers and research, or
    for the introduction the company description and the pages before it. Figures for tiles come from the request's
    figures ("Revenue (2025): $1.2M"). The template is the first the page allows that the facts can fill. Nothing is
    invented, so the writer's checks pass."""
    texts = [f['answer'] for f in data.get('facts', [])] + [r['text'] for r in data.get('research', [])]
    if not texts:
        texts = [data.get('company', {}).get('description', '')] + [p['headline'] for p in data.get('pages', [])]
    sentences = [s for t in texts for s in re.split(r'(?<=[.!?])\s+', ' '.join(str(t).split())) if s.strip()]
    title = data['page']['title']
    sentences = sentences or [title]
    figures = []
    for line in data.get('figures', []):
        label, _, value = str(line).rpartition(': ')
        name, _, note = label.partition(' (')
        if value and len(value) <= 18:
            figures.append({'value': value, 'label': ' '.join(name.split()[:4]), 'note': note.rstrip(')')})
    templates, limits = data['page'].get('templates') or ['grid'], data['page'].get('limits') or {}

    whole = ' '.join(sentences)
    dated = [(m.group(0), s) for s in sentences for m in [re.search(r'\b(?:19|20)\d{2}\b', s)] if m]
    shares = re.findall(r'([A-Za-z][A-Za-z /-]{2,38}?)\s*[:,]?\s*(\d{1,3}(?:\.\d+)?%)', whole)
    columns = (data['page'].get('table') or {}).get('columns') or ['Area', 'Detail']

    def fits(template):
        need = limits.get(template, {})
        if template == 'stats-cards':
            return len(figures) >= (need.get('stats') or [0])[0]
        if template == 'timeline':
            return len({y for y, _ in dated}) >= 3
        if template == 'chart':
            return len(shares) >= 2
        return template != 'compare' or len(sentences) >= 2

    template = next((t for t in templates if fits(t)), templates[0])
    need = limits.get(template, {})
    words = need.get('wordsPerCard') or 30

    def cards(low_high):
        low, high = low_high
        chosen = (sentences * max(1, high))[:max(low, min(high, len(sentences)))]
        return [{'title': ' '.join(s.rstrip('.!?').split()[:5]), 'text': ' '.join(s.split()[:words])} for s in chosen]

    from collateral.writer import ATTRIBUTION

    lede = ' '.join(next((s for s in sentences if not ATTRIBUTION.search(s)), title).rstrip('.!?').split()[:12])
    reply = {'template': template, 'headline': '', 'lede': lede, 'paragraphs': [], 'cards': [], 'stats': [],
             'steps': [], 'timeline': [], 'chart': None, 'table': None, 'takeaway': None, 'sources': [r['id'] for r in data.get('research', [])]}
    if template == 'feature':
        paragraphs, left = [], 140
        for text in (' '.join(str(t).split()) for t in texts):
            if text and left > 0 and len(paragraphs) < (need.get('paragraphs') or [1, 3])[1]:
                paragraphs.append(' '.join(text.split()[:left]))
                left -= len(paragraphs[-1].split())
        presenter = data.get('presenter')
        if presenter and paragraphs:
            paragraphs[0] = f"{presenter} presents {data['company'].get('name', '')}. {paragraphs[0]}"
        reply.update(headline=' '.join(sentences[0].rstrip('.!?').split()[:12]), paragraphs=paragraphs or [title],
                     stats=figures[:4], cards=cards(need['cards']) if need.get('cards') else [])
    elif template == 'chain':
        reply['steps'] = [{'title': ' '.join(s.rstrip('.!?').split()[:2]), 'text': ' '.join(s.split()[:9])} for s in (sentences * 5)[:(need.get('steps') or [4, 5])[1]]]
    elif template == 'stats-cards':
        low, high = need.get('stats') or [3, 4]
        reply['stats'] = figures[:high]
        if (need.get('cards') or [0, 0])[1]:
            reply['cards'] = cards([max(1, (need.get('cards') or [2, 3])[0]), (need.get('cards') or [2, 3])[1]])
    elif template == 'highlights':
        reply['cards'] = cards(need.get('cards') or [5, 7])
        reply['stats'] = figures[:(need.get('stats') or [0, 0])[1]]
    elif template == 'timeline':
        seen, rows = set(), []
        for year, sentence in sorted(dated):
            if year not in seen:
                seen.add(year)
                rows.append({'title': year, 'text': ' '.join(sentence.split()[:20])})
        reply['timeline'] = rows[:7]
        reply['cards'] = cards(need.get('cards') or [2, 3])
    elif template == 'chart':
        reply['chart'] = {'title': title, 'items': [{'label': label.strip(' :,'), 'value': value} for label, value in shares[:6]]}
        reply['cards'] = cards(need.get('cards') or [2, 3])
    elif template == 'compare':
        width = max(0, len(columns) - 2)
        reply['table'] = {'columns': columns, 'rows': [[' '.join(s.rstrip('.!?').split()[:4]), ' '.join(s.split()[:14])] + [
            ' '.join(sentences[-1].split()[:14])] * width for s in (sentences * 4)[:4]]}
        if columns[-1] == 'When':  # the growth table's last column takes only these words
            for row, when in zip(reply['table']['rows'], ('Now', 'Now to next', 'Next', 'Later')):
                row[-1] = when
    elif template == 'flow':
        reply['steps'] = [{'title': c['title'], 'text': ' '.join(c['text'].split()[:20])}
                          for c in cards(need.get('steps') or [3, 5])]
    else:
        reply['cards'] = cards(need.get('cards') or [3, 6])
    return reply


def _mock_edit(data):
    """The interview editing box (interviews.ai_edit): one question at the end of the chosen (or last) section, asking
    what the instruction says."""
    sections = data.get('sections') or []
    section = next((s for s in sections if s['name'] == data.get('focusSection')), sections[-1] if sections else None)
    ask = ' '.join(str(data.get('instruction') or '').split()).rstrip('.?!') or 'Anything else a buyer should know'
    return {'summary': 'Added one question at the end of the section.', 'operations': [{
        'op': 'add', 'after': section['rows'][-1]['id'] if section and section['rows'] else None,
        'section': section['name'] if section else 'General Information', 'kind': 'question',
        'text': f'{ask[:1].upper()}{ask[1:]}?'}]}


def _request(prompt):
    """The JSON request after a prompt's first line (without the note ai_complete adds when it asks again)."""
    body = prompt.split('\n', 1)[1] if '\n' in prompt else '{}'
    return json.loads(body.split('\n\nYour previous reply could not be used')[0])


# One fixed sentence per Company Overview section: the mock cannot write from facts the way a model does, and these
# keep the Overview distinct from the Marketplace text, as the checks require.
MOCK_SECTIONS = {
    'intro': 'This {kind} business is offered to qualified buyers.',
    'businessModel': 'Revenue comes from the business\'s {kind} sales.',
    'sbaFinancing': 'The business is SBA pre-qualified.',
    'digitalMarketing': 'Customers reach the business through its established channels.',
    'operations': 'Daily operations follow documented processes.',
    'growthOpportunities': 'A new owner can build on the current channels and offering.',
    'brokerTakeaways': 'An established business with a documented handover.',
    'summary': 'Ready for its next owner, this {kind} business has a documented handover.',
}


def _mock_listing(data):
    """The listing writer (collateral.listing_writer). Marketplace: the opener, one sentence naming the business type,
    then each CIM page's text as a paragraph (its own words, so nothing is invented); titles from the business type.
    Overview: MOCK_SECTIONS for the sections asked for."""
    kind = data.get('business', {}).get('type') or 'online'
    if data.get('part') == 'overview':
        return {'sections': {s['key']: MOCK_SECTIONS.get(s['key'], '').format(kind=kind) for s in data.get('sections', [])}}
    opener = data.get('opener') or ''
    paragraphs = [f'{opener} an established {kind} business.' if opener else f'An established {kind} business.']
    for page in data.get('cim', []):
        lines = [re.sub(r'^\s*(?:[-*•▪●–]|\d+[.)])\s+', '', line).strip() for line in str(page.get('text') or '').splitlines()]
        text = ' '.join(' '.join(line for line in lines if line).split()[:80])
        if text and sum(len(p) for p in paragraphs) + len(text) < 3600:
            paragraphs.append(text if text[-1] in '.!?' else f'{text}.')
    title = f'Established {kind} Business | Turnkey Operations'
    return {'paragraphs': paragraphs, 'websiteTitle': title, 'bbsTitle': title,
            'bbsSubtitle': 'Documented Processes | Growth Potential'}


def _mock_qa(data):
    """Buyer Q&A drafting (collateral.qa_writer): for each question, the first sentence of the CIM page sharing the most
    words with it (the material's own words, so nothing is invented); empty when no page shares a word."""
    words = lambda text: {w for w in re.findall(r'[a-z]{4,}', str(text).lower())}  # noqa: E731
    pages = [(words(f"{p.get('title', '')} {p.get('text', '')}"), str(p.get('text') or '').strip())
             for p in data.get('facts', {}).get('cim', [])]
    answers = []
    for question in data.get('questions', []):
        asked = words(question.get('question'))
        shared, text = max(((len(asked & page_words), text) for page_words, text in pages), default=(0, ''))
        sentence = re.split(r'(?<=[.!?])\s+', text, maxsplit=1)[0] if shared and text else ''
        answers.append({'index': question.get('index'), 'answer': sentence})
    return {'answers': answers}


def _mock_listing_edit(data):
    """The listing's "Ask AI to change" box: the text as sent (the mock cannot follow an instruction)."""
    text = data.get('text')
    return text if data.get('part') == 'titles' else {'text': text}


# A reason or effect the facts rarely give (the writer is told not to add them); the mock Principal Editor flags these.
SPECULATIVE = re.compile(r',?\s*\b(?:reflecting|driven by|indicating)\b[^.;\n]*', re.I)


def _mock_review(data):
    """The Principal Editor's review (collateral.editor): a Major finding for each reason the facts do not give."""
    findings = []
    for page in data.get('pages', []):
        for match in SPECULATIVE.finditer(f"{page.get('headline') or ''}\n{page.get('body') or ''}"):
            phrase = match.group(0).strip(' ,')
            findings.append({'page': page['page'], 'severity': 'major',
                             'problem': f'States a reason the facts do not give: "{phrase}".',
                             'fix': f'Delete "{phrase}" and keep the facts of the sentence.'})
    return {'findings': findings}


def _mock_fix(data):
    """The Principal Editor's corrections: unsupported reasons dropped, and every sentence with a figure it was told to
    remove. Nothing is added."""
    pages = []
    for page in data.get('pages', []):
        remove = [str(token) for token in page.get('remove') or []]
        lines = []
        for line in SPECULATIVE.sub('', page.get('body') or '').split('\n'):
            kept = [s for s in re.split(r'(?<=[.!?])\s+', line) if not any(token in s for token in remove)]
            lines.append(' '.join(kept))
        fixed = {'page': page['page'], 'body': re.sub(r'\n{3,}', '\n\n', '\n'.join(lines)).strip()}
        if page.get('headline'):
            fixed['headline'] = SPECULATIVE.sub('', page['headline']).strip()
        pages.append(fixed)
    return {'pages': pages}


IMAGE_TOKENS = 2048  # what one image counts as, for routing, limits and cost estimates


def _check_images(model, images):
    if images and not model.supports_images:
        raise AiBlocked(f'The model "{model.name}" cannot see images.')


def vision_available(task_type='cim_image_review', confidential=True):
    """True when an approved, active model that can see images may be used for this task."""
    try:
        ordered_models(task_type, confidential, 0.0, 'local', 'premium', IMAGE_TOKENS, images=True)
    except AiBlocked:
        return False
    return True


class MockProvider:
    """Deterministic local stand-in. Produces predictable output shaped like the real task results."""

    def complete(self, model, system, prompt, task_type, images=None):
        if task_type == 'interview_tailoring':
            data = json.loads(prompt.split('\n', 1)[1]) if '\n' in prompt else {}
            industry = data.get('industry') or 'this industry'
            text = json.dumps([
                f'What sets your {industry} business apart from its closest competitors, in your own words?',
                f'Which three metrics do you watch most closely to run the {industry} business, and what are they today?',
                'Which customer, supplier or platform relationships would a buyer most need to keep after closing?',
                'What would you invest in first if you were staying for another three years?',
            ])
        elif task_type == 'interview_prefill':
            text = json.dumps({'answers': []})  # never invents seller answers, not even in development
        elif task_type == 'cim_revision_scope':  # every page is in scope
            data = json.loads(prompt.split('\n', 1)[1])
            text = json.dumps({'pages': [p['page'] for p in data['pages']]})
        elif task_type == 'cim_revision_plan':  # the page's wording (a one-page request) or every page's
            data = json.loads(prompt.split('\n', 1)[1].split('\n\nYour previous reply')[0])
            text = json.dumps({'actions': [{'type': 'text', 'pages': [data['page']] if data.get('page') else [p['page'] for p in data['pages']]}]})
        elif task_type == 'cim_revision':
            data = json.loads(prompt.split('\n', 1)[1])
            text = json.dumps({'pages': [{'page': p['page'], 'body': f"{p['body']}\n\n(Mock revision applied: {data['instruction']})"}
                                         for p in data['pages']]})
        elif task_type in ('cim_write', 'cim_write_key'):
            text = json.dumps(_mock_page(json.loads(prompt.split('\n', 1)[1])))
        elif task_type == 'cim_storyline':
            text = json.dumps(_mock_story(json.loads(prompt.split('\n', 1)[1])))
        elif task_type == 'interview_edit':
            text = json.dumps(_mock_edit(json.loads(prompt.split('\n', 1)[1])))
        elif task_type == 'listing_write':
            text = json.dumps(_mock_listing(_request(prompt)))
        elif task_type == 'listing_edit':
            text = json.dumps(_mock_listing_edit(_request(prompt)))
        elif task_type == 'qa_draft':
            text = json.dumps(_mock_qa(_request(prompt)))
        elif task_type == 'financial_extract':
            text = json.dumps({'rows': []})  # never invents figures, not even in development
        elif task_type == 'interview_editor_review':
            text = json.dumps({'findings': []})  # the code checks still run; the mock finds nothing more
        elif task_type == 'cim_image_review':
            text = json.dumps({'findings': []})  # a stand-in cannot judge a picture
        elif task_type == 'cim_editor_review':
            text = json.dumps(_mock_review(json.loads(prompt.split('\n', 1)[1])))
        elif task_type == 'cim_editor_fix':
            text = json.dumps(_mock_fix(json.loads(prompt.split('\n', 1)[1])))
        elif task_type == 'dev_diagnosis':
            text = json.dumps({'cause': 'int() is given text that is not a number.', 'reproduce': 'Run the job with a non-numeric value.',
                               'patch': 'Validate the value before int() and fail with a plain message.', 'test': 'A job given "abc" fails with that message.',
                               'risk': 'Low.'})
        elif task_type == 'deal_chat':
            text = json.dumps(_mock_chat(json.loads(prompt.split('\n', 1)[1])))
        elif task_type == 'research_website':
            text = json.dumps({'findings': [], 'topics': []})  # never invents research
        elif task_type in WEB_SEARCH_TASKS:
            text = json.dumps({'reply': json.dumps({'findings': []}), 'pages': []})
        else:
            text = f'[mock {task_type}] ' + ' '.join(prompt.split())[:400]
        return text, max(1, len(prompt) // 4), max(1, len(text) // 4)


class AnthropicProvider:
    """Messages API adapter. Used only when 'anthropic' is enabled, a key is set and an AiModel row is approved."""
    URL = 'https://api.anthropic.com/v1/messages'

    def complete(self, model, system, prompt, task_type, images=None):
        if not settings.ANTHROPIC_API_KEY:
            raise AiBlocked('ANTHROPIC_API_KEY is not configured')
        _check_images(model, images)
        content = prompt
        if images:  # image blocks first, then the question about them
            content = [{'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png',
                                                    'data': base64.b64encode(image).decode()}} for image in images]
            content.append({'type': 'text', 'text': prompt})
        body = json.dumps({'model': model.name, 'max_tokens': 4096, 'system': system or 'You are a careful M&A analyst.',
                           'messages': [{'role': 'user', 'content': content}]}).encode()
        request = urllib.request.Request(self.URL, data=body, method='POST', headers={
            'x-api-key': settings.ANTHROPIC_API_KEY, 'anthropic-version': '2023-06-01', 'content-type': 'application/json'})
        with urllib.request.urlopen(request, timeout=120) as response:
            data = json.loads(response.read())
        text = ''.join(block.get('text', '') for block in data.get('content', []) if block.get('type') == 'text')
        usage = data.get('usage', {})
        return text, usage.get('input_tokens', 0), usage.get('output_tokens', 0)


# Tasks that search the web (OpenAI's web_search tool, Responses API). Their reply text is a JSON envelope
# {"reply": the model's text, "pages": [{"url", "text": ""}]} naming the pages the search found and cited; the server
# reads the cited pages itself to check quotes (deals.auto_research).
WEB_SEARCH_TASKS = {'research_industry'}
USER_AGENT = 'DealHack/1.0'


def _retry_after(error):
    """Seconds to wait before retrying a 429/503: Retry-After, else the rate-limit reset headers ("7.66s", "2m59.5s")."""
    headers = error.headers or {}
    for name in ('retry-after', 'x-ratelimit-reset-tokens', 'x-ratelimit-reset-requests'):
        value = str(headers.get(name) or '').strip()
        if not value:
            continue
        try:
            seconds = float(value)
        except ValueError:
            match = re.fullmatch(r'(?:(\d+)m)?([\d.]+)s', value)
            if not match:
                continue
            seconds = int(match.group(1) or 0) * 60 + float(match.group(2))
        return min(max(seconds, 1.0), 60.0)
    return 10.0


def _error_detail(error):
    try:
        data = json.loads(error.read() or b'{}')
    except ValueError:
        return '', ''
    detail = data.get('error') if isinstance(data, dict) else None
    if not isinstance(detail, dict):
        return '', ''
    return str(detail.get('code') or ''), str(detail.get('message') or '')


class OpenAIProvider:
    """OpenAI, the only AI service (the client's key, D53/D77). Every task asks Chat Completions for a JSON object,
    except web research (WEB_SEARCH_TASKS), which uses the Responses API with the web_search tool. The models are
    reasoning models: they take a token limit and a reasoning effort instead of a temperature; the CIM tasks reason
    more (EFFORT). A 429/503 in a background job is waited out (Retry-After, at most MAX_WAITS times); inside a web
    request (quick_calls) it blocks at once. Key and model problems block at once. A reply cut off at the token limit
    raises TruncatedReply."""
    MAX_WAITS = 3
    # Output tokens per task; reasoning counts against them too.
    MAX_TOKENS = {'interview_tailoring': 3600, 'interview_prefill': 9000, 'cim_revision': 18000, 'cim_revision_scope': 1200, 'cim_revision_plan': 2000,
                  'research_website': 7500, 'research_industry': 9000, 'cim_write': 9000, 'cim_write_key': 9000,
                  'cim_storyline': 6000, 'interview_edit': 9000,
                  'cim_editor_review': 7500, 'cim_editor_fix': 10500, 'listing_write': 12000, 'listing_edit': 7500,
                  'qa_draft': 9000, 'financial_extract': 7500,
                  'interview_editor_review': 6000, 'cim_image_review': 6000}
    EFFORT = {'cim_storyline': 'medium', 'cim_write_key': 'medium', 'cim_write': 'medium', 'cim_editor_fix': 'medium', 'cim_revision': 'medium'}

    def complete(self, model, system, prompt, task_type, images=None):
        if not settings.OPENAI_API_KEY:
            raise AiBlocked('OPENAI_API_KEY is not configured. Add the OpenAI API key to the server settings.')
        _check_images(model, images)
        if task_type in WEB_SEARCH_TASKS:
            return self.search(model, system, prompt, task_type)
        content = prompt
        if images:
            content = [{'type': 'text', 'text': prompt}] + [
                {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + base64.b64encode(image).decode()}}
                for image in images]
        body = json.dumps({
            'model': model.name, 'response_format': {'type': 'json_object'},
            'max_completion_tokens': self.MAX_TOKENS.get(task_type, 6000),
            'reasoning_effort': self.EFFORT.get(task_type, 'low'),
            'messages': [{'role': 'system', 'content': system or 'You are a careful M&A analyst. Reply with JSON only.'},
                         {'role': 'user', 'content': content}],
        }).encode()
        data = self.post('chat/completions', body, model, timeout=180)
        choice = (data.get('choices') or [{}])[0]
        if choice.get('finish_reason') == 'length':
            raise TruncatedReply('the reply was cut off at the token limit')
        usage = data.get('usage') or {}
        return ((choice.get('message') or {}).get('content') or ''), usage.get('prompt_tokens', 0), \
            usage.get('completion_tokens', 0)


    def search(self, model, system, prompt, task_type):
        """Web research through the Responses API: the model searches and cites pages. Returns the envelope
        {"reply", "pages"}; pages are the cited and found addresses (tracking parameters removed), without text."""
        body = json.dumps({
            'model': model.name, 'instructions': system or 'You are a careful M&A analyst.', 'input': prompt,
            'tools': [{'type': 'web_search'}], 'include': ['web_search_call.action.sources'],
            'max_output_tokens': self.MAX_TOKENS.get(task_type, 9000),
            'reasoning': {'effort': self.EFFORT.get(task_type, 'low')},
        }).encode()
        data = self.post('responses', body, model, timeout=300)
        if data.get('status') == 'incomplete' and (data.get('incomplete_details') or {}).get('reason') == 'max_output_tokens':
            raise TruncatedReply('the reply was cut off at the token limit')
        texts, urls = [], []
        for item in data.get('output') or []:
            if not isinstance(item, dict):
                continue
            if item.get('type') == 'message':
                for part in item.get('content') or []:
                    if isinstance(part, dict) and part.get('type') == 'output_text':
                        texts.append(part.get('text') or '')
                        urls += [a.get('url') for a in part.get('annotations') or []
                                 if isinstance(a, dict) and a.get('type') == 'url_citation']
            elif item.get('type') == 'web_search_call':
                action = item.get('action') or {}
                urls += [source.get('url') for source in action.get('sources') or [] if isinstance(source, dict)]
                urls.append(action.get('url'))  # a page the search opened
        pages, seen = [], set()
        for url in urls:
            url = clean_url(url)
            if url and url not in seen:
                seen.add(url)
                pages.append({'url': url, 'text': ''})
        usage = data.get('usage') or {}
        return (json.dumps({'reply': ''.join(texts), 'pages': pages}), usage.get('input_tokens', 0),
                usage.get('output_tokens', 0))

    def post(self, path, body, model, timeout):
        """The JSON answer of one OpenAI API call; a busy service is waited out in background jobs."""
        for wait in range(self.MAX_WAITS + 1):
            request = urllib.request.Request(f'{settings.OPENAI_API_BASE}/{path}', data=body, method='POST',
                                             headers={'Authorization': f'Bearer {settings.OPENAI_API_KEY}',
                                                      'Content-Type': 'application/json', 'User-Agent': USER_AGENT})
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    return json.loads(response.read())
            except urllib.error.HTTPError as error:
                if error.code in (429, 503) and wait < self.MAX_WAITS and not _QUICK.get():
                    _alive(_JOB.get())
                    time.sleep(_retry_after(error))
                    continue
                code, message = _error_detail(error)
                if error.code in (429, 503):
                    raise AiBlocked('OpenAI is busy or the account reached its rate or spending limit. Try again in '
                                    'a few minutes, or check the limits in the OpenAI dashboard.') from error
                if error.code in (401, 403):
                    raise AiBlocked('OpenAI refused the API key. Check OPENAI_API_KEY in the server settings.') from error
                if error.code == 404 or code == 'model_not_found':
                    raise AiBlocked(f'OpenAI has no model "{model.name}" for this key. Run `manage.py ai_check` and '
                                    'correct the model name in the Django admin (AI models).') from error
                if error.code == 413:
                    raise AiBlocked('The request is larger than OpenAI accepts at once.') from error
                raise RuntimeError(f'OpenAI error {error.code}: {message or code or error.reason}') from error
        raise AiBlocked('OpenAI stayed busy. Try again in a few minutes.')


def clean_url(url):
    """A web address without the tracking parameters a search adds (utm_source=openai) and without its fragment."""
    url = str(url or '').strip()
    if not url.startswith(('http://', 'https://')):
        return ''
    parts = urlsplit(url)
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.lower().startswith('utm_')])
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ''))

def generate_image(prompt, landscape=True, deal=None, job=None, task_type='image_generate'):
    """JPEG bytes of an image OpenAI generates from `prompt` (OPENAI_IMAGE_MODEL), landscape or portrait, recorded as
    an AiCall at OPENAI_IMAGE_USD against an inactive AiModel row naming the image model. AiBlocked when OpenAI is not
    set up."""
    import io
    from types import SimpleNamespace

    from PIL import Image

    if 'openai' not in settings.AI_PROVIDERS_ENABLED or not settings.OPENAI_API_KEY:
        raise AiBlocked('Image generation needs OpenAI (AI_PROVIDERS_ENABLED=openai and OPENAI_API_KEY).')
    name = settings.OPENAI_IMAGE_MODEL
    body = json.dumps({'model': name, 'prompt': prompt, 'size': '1536x1024' if landscape else '1024x1536', 'n': 1}).encode()
    data = OpenAIProvider().post('images/generations', body, SimpleNamespace(name=name), timeout=300)
    item = (data.get('data') or [{}])[0]
    if item.get('b64_json'):
        raw = base64.b64decode(item['b64_json'])
    elif item.get('url'):
        with urllib.request.urlopen(urllib.request.Request(item['url'], headers={'User-Agent': USER_AGENT}), timeout=60) as response:
            raw = response.read(20 * 1024 * 1024)
    else:
        raise RuntimeError('OpenAI returned no image')
    with Image.open(io.BytesIO(raw)) as image:
        out = io.BytesIO()
        image.convert('RGB').save(out, 'JPEG', quality=90)
    model, _ = AiModel.objects.get_or_create(provider='openai', name=name, defaults={
        'tier': 'premium', 'allows_confidential': True, 'is_active': False,  # never routed to for text tasks
        'benchmarks': {'image_generation': True}})
    AiCall.objects.create(job=job, deal=deal, organization=deal.organization if deal else None, model=model,
                          agent='pictures', task_type=task_type, input_tokens=max(1, len(prompt) // 4), output_tokens=0,
                          cost_usd=Decimal(str(settings.OPENAI_IMAGE_USD)), succeeded=True,
                          routing_reason=f'image generation with {name}')
    return out.getvalue()


def openai_models():
    """Model ids the configured OpenAI key can use (manage.py ai_check)."""
    request = urllib.request.Request(f'{settings.OPENAI_API_BASE}/models',
                                     headers={'Authorization': f'Bearer {settings.OPENAI_API_KEY}', 'User-Agent': USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        data = json.loads(response.read())
    return sorted(item.get('id', '') for item in data.get('data', []) if item.get('id'))


# OpenAI is the only AI service (D77); a provider named in AI_PROVIDERS_ENABLED without an adapter here (such as the
# retired "groq") is never called.
PROVIDERS = {'mock': MockProvider, 'anthropic': AnthropicProvider, 'openai': OpenAIProvider}
# Providers that can run a task needing web search (WEB_SEARCH_TASKS): OpenAI's web_search tool.
WEB_SEARCH_PROVIDERS = {'openai', 'mock'}
# The quality a task asks for (AiModel.benchmarks scores): writing and fixing the CIM take the most capable model, its
# reviews the mid one; everything else the cheapest. When no enabled model reaches it, the best there is runs the task.
TASK_MIN_SCORE = {'deal_chat': 0.88, 'cim_storyline': 0.95, 'cim_write_key': 0.95, 'cim_write': 0.88, 'cim_editor_fix': 0.95,
                  'cim_revision': 0.95, 'cim_editor_review': 0.88, 'cim_image_review': 0.88}


# ---- routing -----------------------------------------------------------------------------------

PROVIDER_KEYS = {'anthropic': 'ANTHROPIC_API_KEY', 'openai': 'OPENAI_API_KEY'}


def integration_status():
    """{configured, provider, model} for the UI: configured is True only when a real (non-mock) provider is enabled,
    has its API key and an active approved model row."""
    for provider in settings.AI_PROVIDERS_ENABLED:
        if provider == 'mock' or provider not in PROVIDERS or not getattr(settings, PROVIDER_KEYS.get(provider, ''), ''):
            continue
        model = AiModel.objects.filter(provider=provider, is_active=True).order_by('created_at').first()
        if model is not None:
            name = model.name
            if provider == 'openai':  # the cheapest model is what most work runs on; name the CIM model too
                top = AiModel.objects.filter(provider=provider, is_active=True).order_by('-output_usd_per_mtok').first()
                name = model.name if top is None or top.id == model.id else f'{name}; CIM: {top.name}'
            return {'configured': True, 'provider': provider, 'model': name}
    return {'configured': False, 'provider': 'mock' if 'mock' in settings.AI_PROVIDERS_ENABLED else '', 'model': ''}


def estimate_cost(model, input_tokens, output_tokens):
    return (model.input_usd_per_mtok * input_tokens + model.output_usd_per_mtok * output_tokens) / Decimal(1_000_000)


def candidates(task_type, confidential, min_tier, max_tier, prompt_tokens, images=False):
    low, high = TIER_ORDER.index(min_tier), TIER_ORDER.index(max_tier)
    rows = []
    found = AiModel.objects.filter(is_active=True, provider__in=settings.AI_PROVIDERS_ENABLED)
    enabled = list(settings.AI_PROVIDERS_ENABLED)
    for model in found.filter(supports_images=True) if images else found:
        if model.provider not in PROVIDERS or not low <= TIER_ORDER.index(model.tier) <= high:
            continue  # a row for a provider without an adapter can never be called
        if task_type in WEB_SEARCH_TASKS and model.provider not in WEB_SEARCH_PROVIDERS:
            continue  # this provider cannot search the web here
        score = model.benchmarks.get(task_type, model.benchmarks.get('*'))
        rows.append({
            'model': model, 'approved': True, 'benchmarks': {task_type: score} if score is not None else {},
            # allows_confidential means the contract forbids training on inputs and retention is approved.
            'contract_prohibits_training_on_inputs': model.allows_confidential, 'data_retention_approved': model.allows_confidential,
            # Providers in the order AI_PROVIDERS_ENABLED lists them, then the cheapest tier, then the cheapest model.
            'estimated_task_cost': (enabled.index(model.provider), TIER_ORDER.index(model.tier),
                                    estimate_cost(model, prompt_tokens, prompt_tokens)),
        })
    return rows


def ordered_models(task_type, confidential, min_score, min_tier, max_tier, prompt_tokens, images=False):
    """All compliant models, cheapest tier first (escalation order); with images, only models that can see them."""
    pool = candidates(task_type, confidential, min_tier, max_tier, prompt_tokens, images)
    if not any(p in PROVIDERS for p in settings.AI_PROVIDERS_ENABLED):
        seen = ','.join(settings.AI_PROVIDERS_ENABLED) or 'empty'
        raise AiBlocked(f"No AI service is set up on this server: its AI_PROVIDERS_ENABLED is '{seen}'. Set "
                        'AI_PROVIDERS_ENABLED=openai (with OPENAI_API_KEY) and restart the server from a new terminal: '
                        'a value set in the terminal that started it overrides .env.')
    wanted = max(min_score, TASK_MIN_SCORE.get(task_type, 0.0))
    if wanted > min_score:
        try:
            choose_model(task_type, pool, minimum_score=wanted, confidential=confidential)
            min_score = wanted  # a model good enough for this task is enabled: use it (and better ones only)
        except NoCompliantModel:  # none is: the best model there is runs the task
            scores = [c['benchmarks'][task_type] for c in pool if task_type in c['benchmarks']]
            min_score = max([min_score] + [s for s in scores if s < wanted])
    ordered = []
    while pool:
        try:
            best = choose_model(task_type, pool, minimum_score=min_score, confidential=confidential)
        except NoCompliantModel:
            break
        ordered.append(best['model'])
        pool = [c for c in pool if c is not best]
    if not ordered:
        raise AiBlocked(f'No approved model meets the quality and data-protection rules for "{task_type}"')
    # The mock is a development stand-in: when a real model qualifies, never use it (not even as a fallback),
    # so placeholder text cannot reach a deal's documents.
    real = [model for model in ordered if model.provider != 'mock']
    return real or ordered


def hard_limit(deal):
    """The deal's own hard limit, else the brand default (Organization.budget_rules['dealHardUsd'], owner console)."""
    if deal.ai_hard_limit_usd is not None:
        return deal.ai_hard_limit_usd
    value = (deal.organization.budget_rules or {}).get('dealHardUsd')
    return Decimal(str(value)) if value not in (None, '') else None


def deal_spend(deal):
    total = AiCall.objects.filter(deal=deal, is_development=False).aggregate(total=Sum('cost_usd'))['total']
    return total or Decimal('0')


def soft_limit(deal):
    """The deal's own soft limit, else the brand default (Organization.budget_rules['dealSoftUsd'], owner console)."""
    if deal.ai_soft_limit_usd is not None:
        return deal.ai_soft_limit_usd
    value = (deal.organization.budget_rules or {}).get('dealSoftUsd')
    return Decimal(str(value)) if value not in (None, '') else None


# ---- reporting (COST-07/08): computed from the call ledger, so older rows are covered too ----------------------------

WORKFLOWS = (('interview', 'Seller Interview'), ('cim', 'CIM'), ('listing', 'Listing content'), ('qa', 'Buyer Q&A'),
             ('research', 'Research'), ('financial', 'Financials'))
AGENT_LABELS = {'production': 'General', 'writer': 'CIM writer', 'editor': 'Principal Editor',
                'interview': 'Interview writer', 'interview_editor': 'Interview editor', 'listing_writer': 'Listing writer',
                'qa_writer': 'Buyer Q&A writer', 'research': 'Research', 'financial_reader': 'Financial statement reader'}


def workflow_for(task_type):
    task = task_type or ''
    return next((label for prefix, label in WORKFLOWS if task == prefix or task.startswith(prefix + '_')), 'Other')


def agent_label(agent):
    key = (agent or 'production').replace('-', '_')
    return AGENT_LABELS.get(key) or key.replace('_', ' ').capitalize()


# ---- budget alerts (OWN-04): once per deal, kind and limit; a new limit re-arms the alert -------------------------------

BUDGET_ACTIONS = {'soft': 'ai.budget_soft_exceeded', 'hard': 'ai.budget_hard_reached'}


def budget_alert(deal, kind, limit, spend):
    """Record the alert (in-app notices follow from the audit event: operations.notifications) and queue one email to
    the brand's alert addresses. Returns False when this limit was already alerted."""
    from interviews.invites import step_url

    from .email import queue_email
    from .models import AuditEvent

    action, cent = BUDGET_ACTIONS[kind], Decimal('0.01')
    limit, spend = Decimal(limit).quantize(cent), Decimal(spend).quantize(cent)
    if AuditEvent.objects.filter(deal=deal, action=action, data__limit=str(limit)).exists():
        return False
    AuditEvent.objects.create(actor=None, organization=deal.organization, deal=deal, action=action, object_type='deal',
                              object_id=str(deal.id), data={'limit': str(limit), 'spent': str(spend)})
    emails = [e for e in (deal.organization.budget_rules or {}).get('alertEmails') or [] if e]
    if emails:
        what = 'reached its AI budget' if kind == 'hard' else 'passed its AI soft limit'
        queue_email(kind='budget_alert', deal=deal, to=emails, subject=f'AI budget: {deal.code} {what}',
                    template='budget_alert', dedupe_key=f'budget-{kind}-{deal.id}-{limit}',
                    context={'brand': deal.organization.name, 'kind': kind, 'deal_code': deal.code,
                             'company_name': deal.company_name, 'limit': limit, 'spent': spend,
                             'hard': hard_limit(deal), 'link': step_url(deal, 1)})
    return True


def _alert_safely(deal, kind, limit, spend):
    """An alert must never stop the AI work it reports on."""
    try:
        budget_alert(deal, kind, limit, spend)
    except Exception:  # noqa: BLE001
        logger.exception('AI budget alert failed for deal %s', deal.id)


def _check_soft_limit(deal):
    limit = soft_limit(deal)
    if limit is not None:
        spend = deal_spend(deal)
        if spend >= limit:
            _alert_safely(deal, 'soft', limit, spend)


def ai_complete(task_type, prompt, *, system='', deal=None, job=None, agent='production', confidential=True,
                min_score=0.0, min_tier='local', max_tier='premium', validate=None, use_cache=True, is_development=False,
                images=None, avoid=()):
    """Return the text of the first acceptable result. validate(text) -> error string or None. images: PNG bytes
    the model looks at with the prompt; only models that support images are used (vision_available). avoid: ids of models
    used only when no other compliant one is left (a reviewer other than the model that wrote the text)."""
    images = list(images or [])
    prompt_tokens = max(1, (len(prompt) + len(system)) // 4) + IMAGE_TOKENS * len(images)
    models = ordered_models(task_type, confidential, min_score, min_tier, max_tier, prompt_tokens, images=bool(images))
    models = [m for m in models if m.id not in avoid] + [m for m in models if m.id in avoid]
    seen = ''.join(hashlib.sha256(image).hexdigest() for image in images)  # a different picture is a different request
    organization = deal.organization if deal else None
    errors = []
    plan = models[:settings.AI_MAX_ATTEMPTS]
    if len(plan) < settings.AI_MAX_ATTEMPTS and not _QUICK.get():
        plan.append(plan[-1])  # a reply can be unusable by chance: one more try on the strongest model
    refused = None  # why the last reply was refused: the next attempt says so (the same prompt brings the same mistake)
    for attempt, model in enumerate(plan, start=1):
        reason = f'attempt {attempt}: tier={model.tier}, cheapest compliant model for {task_type}' + (
            f' after: {errors[-1]}' if errors else '')
        sent = prompt if refused is None else (f'{prompt}\n\nYour previous reply could not be used: {refused}. '
                                               'Reply again in the same format and fix this.')
        fingerprint = hashlib.sha256('\x1f'.join([task_type, str(model.id), system, prompt] + ([seen] if seen else []))
                                     .encode()).hexdigest()
        cached = AiCacheEntry.objects.filter(fingerprint=fingerprint).first() if use_cache else None
        if cached and not (validate and validate(cached.output)):
            AiCacheEntry.objects.filter(id=cached.id).update(hits=cached.hits + 1)
            AiCall.objects.create(job=job, deal=deal, organization=organization, model=model, agent=agent,
                                  task_type=task_type, is_development=is_development, cached_tokens=prompt_tokens,
                                  cost_usd=0, succeeded=True, routing_reason=reason + ' (cache hit)')
            return cached.output

        limit = hard_limit(deal) if deal is not None else None
        if limit is not None:
            projected = deal_spend(deal) + estimate_cost(model, prompt_tokens, prompt_tokens)
            if projected > limit:
                _alert_safely(deal, 'hard', limit, deal_spend(deal))
                raise AiBlocked(f'Deal AI budget of ${limit} would be exceeded; an authorised override is required')

        provider = PROVIDERS[model.provider]()
        truncated = False
        _alive(job)
        running_for = _JOB.set(job)
        try:
            # Images are passed only when there are some, so a provider stand-in without the argument keeps working.
            text, input_tokens, output_tokens = provider.complete(model, system, sent, task_type,
                                                                  **({'images': images} if images else {}))
            problem = validate(text) if validate else None
            refused = str(problem)[:500] if problem else refused
        except AiBlocked:
            raise
        except Exception as exc:  # provider/network error: record it and escalate
            text, input_tokens, output_tokens, problem = '', prompt_tokens, 0, f'{type(exc).__name__}: {exc}'
            truncated = isinstance(exc, TruncatedReply)
        finally:
            _JOB.reset(running_for)
        AiCall.objects.create(job=job, deal=deal, organization=organization, model=model, agent=agent,
                              task_type=task_type, is_development=is_development, input_tokens=input_tokens,
                              output_tokens=output_tokens, cost_usd=estimate_cost(model, input_tokens, output_tokens),
                              succeeded=problem is None, routing_reason=reason + (f' | rejected: {problem}' if problem else ''))
        if deal is not None and not is_development:
            _check_soft_limit(deal)
        if problem is None:
            if use_cache:
                AiCacheEntry.objects.update_or_create(fingerprint=fingerprint, defaults={
                    'task_type': task_type, 'model': model, 'output': text})
            return text
        errors.append(problem)
        if truncated:
            break  # the same request would be cut off again; the caller may send a smaller one
    raise AiRejected(f'No acceptable result for "{task_type}" after {len(errors)} attempt(s): {errors[-1] if errors else "none"}')
