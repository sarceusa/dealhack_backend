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

def _mock_page(data):
    """A CIM page made only of its own facts (collateral.writer's request): the answers and research, or for the
    Executive Summary the company description and the headlines of the pages before it, within the word limit. The
    headline is the first sentence. Nothing is invented, so the writer's checks pass."""
    texts = [f['answer'] for f in data.get('facts', [])] + [r['text'] for r in data.get('research', [])]
    if not texts:
        texts = [data.get('company', {}).get('description', '')] + [p['headline'] for p in data.get('pages', [])]
    words, paragraphs = data['page'].get('maxWords', 200), []
    for text in (' '.join(str(t).split()) for t in texts):
        left = words - sum(len(p.split()) for p in paragraphs)
        if text and left > 0:
            paragraphs.append(' '.join(text.split()[:left]))
    title = data['page']['title']
    first = re.split(r'(?<=[.!?])\s', paragraphs[0])[0].rstrip('.!?') if paragraphs else title
    headline = first if len(first) <= 100 else first[:100].rsplit(' ', 1)[0]
    return {'headline': headline or title, 'paragraphs': paragraphs or [title], 'bullets': [],
            'sources': [r['id'] for r in data.get('research', [])]}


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


IMAGE_TOKENS = 2048  # what one image counts as (Groq's vision models), for routing, limits and cost estimates


def groq_name(model):
    """The Groq model a row calls: GROQ_MODEL renames the text model; a vision row always keeps its own name."""
    return model.name if model.supports_images else (settings.GROQ_MODEL or model.name)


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
        elif task_type == 'cim_revision':
            data = json.loads(prompt.split('\n', 1)[1])
            text = json.dumps({'pages': [{'page': p['page'], 'body': f"{p['body']}\n\n[Mock revision applied: {data['instruction']}]"}
                                         for p in data['pages']]})
        elif task_type == 'cim_write':
            text = json.dumps(_mock_page(json.loads(prompt.split('\n', 1)[1])))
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


RATE_LIMITED = ("The free AI plan's rate limit was reached. Try again in a few minutes "
                "(or tomorrow if today's limit is used up).")
# Tasks that search the web (Groq's browser search, GPT-OSS models only). Their reply text is a JSON envelope
# {"reply": the model's text, "pages": [{"url", "text"}]} holding the pages it opened, so quotes can be checked.
WEB_SEARCH_TASKS = {'research_industry'}


def opened_pages(message):
    """[{url, text}] of the pages a browser-search reply opened. Search result lists carry no page text; a page
    opened in several parts is joined."""
    pages = {}
    for tool in message.get('executed_tools') or []:
        results = (tool.get('search_results') or {}).get('results') or [] if isinstance(tool, dict) else []
        for result in results:
            url, content = str(result.get('url') or ''), str(result.get('content') or '').strip()
            if url.startswith(('http://', 'https://')) and content:
                pages[url] = f'{pages[url]}\n{content}' if url in pages else content
    return [{'url': url, 'text': text} for url, text in pages.items()]
# Groq's firewall (Cloudflare) refuses Python's default "Python-urllib" user agent with 403 "error code: 1010".
USER_AGENT = 'DealHack/1.0'


def _retry_after(error):
    """Seconds to wait before retrying a 429/503: Retry-After, else Groq's reset headers ("7.66s", "2m59.5s")."""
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


class OpenAICompatibleProvider:
    """Chat Completions adapter for OpenAI-compatible APIs (Groq). Every task asks for a JSON object.

    Free-tier limits are small, so in a background job a 429/503 is waited out (Retry-After, at most 60 s, at most 3
    times) before the call is blocked with a clear message; inside a web request (quick_calls) it blocks at once.
    Key, model and request-size problems block at once: retrying them cannot help. A reply cut off at the token
    limit raises TruncatedReply.
    """
    MAX_WAITS = 3
    MAX_TOKENS = {'interview_tailoring': 1200, 'interview_prefill': 3000, 'cim_revision': 6000, 'cim_revision_scope': 400,
                  'research_website': 2500, 'research_industry': 3000, 'cim_write': 3000, 'interview_edit': 3000,
                  'cim_editor_review': 2500, 'cim_editor_fix': 3500, 'listing_write': 4000, 'listing_edit': 2500,
                  'qa_draft': 3000, 'financial_extract': 2500,
                  'interview_editor_review': 2000, 'cim_image_review': 2000}

    def complete(self, model, system, prompt, task_type, images=None):
        if not settings.GROQ_API_KEY:
            raise AiBlocked('GROQ_API_KEY is not configured. Add the Groq API key to the server settings.')
        _check_images(model, images)
        name = groq_name(model)
        web = task_type in WEB_SEARCH_TASKS
        if web and not name.startswith('openai/gpt-oss'):
            raise AiBlocked(f'Industry research needs web search, which Groq offers only for its GPT-OSS models; '
                            f'"{name}" cannot search the web.')
        payload = {
            'model': name, 'temperature': 0.2, 'max_tokens': self.MAX_TOKENS.get(task_type, 2000),
            'response_format': {'type': 'json_object'},
            'messages': [{'role': 'system', 'content': system or 'You are a careful M&A analyst. Reply with JSON only.'},
                         {'role': 'user', 'content': prompt}],
        }
        if images:
            # Groq's vision examples send one user message; the instructions go first in its text, then the images.
            text = f'{system}\n\n{prompt}' if system else prompt
            payload['messages'] = [{'role': 'user', 'content': [{'type': 'text', 'text': text}] + [
                {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + base64.b64encode(image).decode()}}
                for image in images]}]
        if name.startswith('openai/gpt-oss'):
            # Reasoning tokens count against max_tokens and the per-minute limit; "low" keeps the same answers.
            payload['reasoning_effort'] = 'low'
        if web:  # browser search: Groq runs the searches and page visits itself; it does not work with JSON mode
            del payload['response_format']
            payload.update(tools=[{'type': 'browser_search'}], tool_choice='required')
        body = json.dumps(payload).encode()
        for wait in range(self.MAX_WAITS + 1):
            request = urllib.request.Request(f'{settings.GROQ_API_BASE}/chat/completions', data=body, method='POST',
                                             headers={'Authorization': f'Bearer {settings.GROQ_API_KEY}',
                                                      'Content-Type': 'application/json', 'User-Agent': USER_AGENT})
            try:
                with urllib.request.urlopen(request, timeout=150 if web else 60) as response:
                    data = json.loads(response.read())
                break
            except urllib.error.HTTPError as error:
                if error.code in (429, 503) and wait < self.MAX_WAITS and not _QUICK.get():
                    _alive(_JOB.get())
                    time.sleep(_retry_after(error))
                    continue
                code, message = _error_detail(error)
                if error.code in (429, 503):
                    raise AiBlocked(RATE_LIMITED) from error
                if error.code == 401:
                    raise AiBlocked('Groq refused the API key. Check GROQ_API_KEY in the server settings.') from error
                if error.code == 403:
                    raise AiBlocked(f'Groq refused the request (HTTP 403{": " + message if message else ""}). '
                                    'Check that this server may reach Groq (region or firewall).') from error
                if error.code == 404 or code == 'model_not_found':
                    raise AiBlocked(f'Groq has no model "{name}". Set GROQ_MODEL to a model listed by '
                                    '`manage.py ai_check`.') from error
                if error.code == 413:
                    raise AiBlocked('The request is larger than the free AI plan allows at once.') from error
                raise RuntimeError(f'Groq error {error.code}: {message or code or error.reason}') from error
        choice = (data.get('choices') or [{}])[0]
        if choice.get('finish_reason') == 'length':
            raise TruncatedReply('the reply was cut off at the token limit')
        message = choice.get('message') or {}
        text = message.get('content') or ''
        if web:
            text = json.dumps({'reply': text, 'pages': opened_pages(message)})
        usage = data.get('usage') or {}
        return text, usage.get('prompt_tokens', 0), usage.get('completion_tokens', 0)


def groq_models():
    """Model ids the configured Groq key can use (manage.py ai_check)."""
    request = urllib.request.Request(f'{settings.GROQ_API_BASE}/models',
                                     headers={'Authorization': f'Bearer {settings.GROQ_API_KEY}', 'User-Agent': USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        data = json.loads(response.read())
    return sorted(item.get('id', '') for item in data.get('data', []) if item.get('id'))


PROVIDERS = {'mock': MockProvider, 'anthropic': AnthropicProvider, 'groq': OpenAICompatibleProvider}


# ---- routing -----------------------------------------------------------------------------------

PROVIDER_KEYS = {'groq': 'GROQ_API_KEY', 'anthropic': 'ANTHROPIC_API_KEY'}


def integration_status():
    """{configured, provider, model} for the UI: configured is True only when a real (non-mock) provider is enabled,
    has its API key and an active approved model row."""
    for provider in settings.AI_PROVIDERS_ENABLED:
        if provider == 'mock' or provider not in PROVIDERS or not getattr(settings, PROVIDER_KEYS.get(provider, ''), ''):
            continue
        model = AiModel.objects.filter(provider=provider, is_active=True).order_by('created_at').first()
        if model is not None:
            name = groq_name(model) if provider == 'groq' else model.name
            return {'configured': True, 'provider': provider, 'model': name}
    return {'configured': False, 'provider': 'mock' if 'mock' in settings.AI_PROVIDERS_ENABLED else '', 'model': ''}


def estimate_cost(model, input_tokens, output_tokens):
    return (model.input_usd_per_mtok * input_tokens + model.output_usd_per_mtok * output_tokens) / Decimal(1_000_000)


def candidates(task_type, confidential, min_tier, max_tier, prompt_tokens, images=False):
    low, high = TIER_ORDER.index(min_tier), TIER_ORDER.index(max_tier)
    rows = []
    found = AiModel.objects.filter(is_active=True, provider__in=settings.AI_PROVIDERS_ENABLED)
    for model in found.filter(supports_images=True) if images else found:
        if model.provider not in PROVIDERS or not low <= TIER_ORDER.index(model.tier) <= high:
            continue  # a row for a provider without an adapter can never be called
        score = model.benchmarks.get(task_type, model.benchmarks.get('*'))
        rows.append({
            'model': model, 'approved': True, 'benchmarks': {task_type: score} if score is not None else {},
            # allows_confidential means the contract forbids training on inputs and retention is approved.
            'contract_prohibits_training_on_inputs': model.allows_confidential, 'data_retention_approved': model.allows_confidential,
            'estimated_task_cost': (TIER_ORDER.index(model.tier), estimate_cost(model, prompt_tokens, prompt_tokens)),
        })
    return rows


def ordered_models(task_type, confidential, min_score, min_tier, max_tier, prompt_tokens, images=False):
    """All compliant models, cheapest tier first (escalation order); with images, only models that can see them."""
    pool = candidates(task_type, confidential, min_tier, max_tier, prompt_tokens, images)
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
                images=None):
    """Return the text of the first acceptable result. validate(text) -> error string or None. images: PNG bytes
    the model looks at with the prompt; only models that support images are used (vision_available)."""
    images = list(images or [])
    prompt_tokens = max(1, (len(prompt) + len(system)) // 4) + IMAGE_TOKENS * len(images)
    models = ordered_models(task_type, confidential, min_score, min_tier, max_tier, prompt_tokens, images=bool(images))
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
