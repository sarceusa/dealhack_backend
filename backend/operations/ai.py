"""Model routing, budgets, caching and the cost ledger (OPS-01, COST-01..08).

Every AI call goes through ai_complete(). It picks the cheapest active model that is allowed for the
data's sensitivity and meets the task's measured score, refuses to exceed a deal's hard budget, reuses
cached output, escalates to a stronger tier when a result fails validation, and writes one AiCall row
per attempt. Providers are adapters; "mock" runs locally for development and tests.
"""
import hashlib
import json
import urllib.request
from decimal import Decimal

from django.conf import settings
from django.db.models import Sum

from dealhack.services.model_policy import NoCompliantModel, choose_model

from .models import AiCacheEntry, AiCall, AiModel

TIER_ORDER = ['local', 'free', 'economy', 'premium']


class AiBlocked(Exception):
    """No compliant model, budget exhausted, or every attempt failed. Never silently degrade quality."""


# ---- providers ---------------------------------------------------------------------------------

class MockProvider:
    """Deterministic local stand-in. Produces predictable output shaped like the real task results."""

    def complete(self, model, system, prompt, task_type):
        if task_type == 'interview_tailoring':
            data = json.loads(prompt.split('\n', 1)[1]) if '\n' in prompt else {}
            industry = data.get('industry') or 'this industry'
            text = json.dumps([
                f'What sets your {industry} business apart from its closest competitors, in your own words?',
                f'Which three metrics do you watch most closely to run the {industry} business, and what are they today?',
                'Which customer, supplier or platform relationships would a buyer most need to keep after closing?',
                'What would you invest in first if you were staying for another three years?',
            ])
        elif task_type == 'cim_revision':
            data = json.loads(prompt.split('\n', 1)[1])
            text = json.dumps({'page': data['page'],
                               'body': f"{data['body']}\n\n[Mock revision applied: {data['instruction']}]"})
        else:
            text = f'[mock {task_type}] ' + ' '.join(prompt.split())[:400]
        return text, max(1, len(prompt) // 4), max(1, len(text) // 4)


class AnthropicProvider:
    """Messages API adapter. Used only when 'anthropic' is enabled, a key is set and an AiModel row is approved."""
    URL = 'https://api.anthropic.com/v1/messages'

    def complete(self, model, system, prompt, task_type):
        if not settings.ANTHROPIC_API_KEY:
            raise AiBlocked('ANTHROPIC_API_KEY is not configured')
        body = json.dumps({'model': model.name, 'max_tokens': 4096, 'system': system or 'You are a careful M&A analyst.',
                           'messages': [{'role': 'user', 'content': prompt}]}).encode()
        request = urllib.request.Request(self.URL, data=body, method='POST', headers={
            'x-api-key': settings.ANTHROPIC_API_KEY, 'anthropic-version': '2023-06-01', 'content-type': 'application/json'})
        with urllib.request.urlopen(request, timeout=120) as response:
            data = json.loads(response.read())
        text = ''.join(block.get('text', '') for block in data.get('content', []) if block.get('type') == 'text')
        usage = data.get('usage', {})
        return text, usage.get('input_tokens', 0), usage.get('output_tokens', 0)


PROVIDERS = {'mock': MockProvider, 'anthropic': AnthropicProvider}


# ---- routing -----------------------------------------------------------------------------------

def estimate_cost(model, input_tokens, output_tokens):
    return (model.input_usd_per_mtok * input_tokens + model.output_usd_per_mtok * output_tokens) / Decimal(1_000_000)


def candidates(task_type, confidential, min_tier, max_tier, prompt_tokens):
    low, high = TIER_ORDER.index(min_tier), TIER_ORDER.index(max_tier)
    rows = []
    for model in AiModel.objects.filter(is_active=True, provider__in=settings.AI_PROVIDERS_ENABLED):
        if not low <= TIER_ORDER.index(model.tier) <= high:
            continue
        score = model.benchmarks.get(task_type, model.benchmarks.get('*'))
        rows.append({
            'model': model, 'approved': True, 'benchmarks': {task_type: score} if score is not None else {},
            # allows_confidential means the contract forbids training on inputs and retention is approved.
            'contract_prohibits_training_on_inputs': model.allows_confidential, 'data_retention_approved': model.allows_confidential,
            'estimated_task_cost': (TIER_ORDER.index(model.tier), estimate_cost(model, prompt_tokens, prompt_tokens)),
        })
    return rows


def ordered_models(task_type, confidential, min_score, min_tier, max_tier, prompt_tokens):
    """All compliant models, cheapest tier first (escalation order)."""
    pool = candidates(task_type, confidential, min_tier, max_tier, prompt_tokens)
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
    return ordered


def hard_limit(deal):
    """The deal's own hard limit, else the brand default (Organization.budget_rules['dealHardUsd'], owner console)."""
    if deal.ai_hard_limit_usd is not None:
        return deal.ai_hard_limit_usd
    value = (deal.organization.budget_rules or {}).get('dealHardUsd')
    return Decimal(str(value)) if value not in (None, '') else None


def deal_spend(deal):
    total = AiCall.objects.filter(deal=deal, is_development=False).aggregate(total=Sum('cost_usd'))['total']
    return total or Decimal('0')


def ai_complete(task_type, prompt, *, system='', deal=None, job=None, agent='production', confidential=True,
                min_score=0.0, min_tier='local', max_tier='premium', validate=None, use_cache=True, is_development=False):
    """Return the text of the first acceptable result. validate(text) -> error string or None."""
    prompt_tokens = max(1, (len(prompt) + len(system)) // 4)
    models = ordered_models(task_type, confidential, min_score, min_tier, max_tier, prompt_tokens)
    organization = deal.organization if deal else None
    errors = []
    for attempt, model in enumerate(models[:settings.AI_MAX_ATTEMPTS], start=1):
        reason = f'attempt {attempt}: tier={model.tier}, cheapest compliant model for {task_type}' + (
            f' after: {errors[-1]}' if errors else '')
        fingerprint = hashlib.sha256('\x1f'.join([task_type, str(model.id), system, prompt]).encode()).hexdigest()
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
                raise AiBlocked(f'Deal AI budget of ${limit} would be exceeded; an authorised override is required')

        provider = PROVIDERS[model.provider]()
        try:
            text, input_tokens, output_tokens = provider.complete(model, system, prompt, task_type)
            problem = validate(text) if validate else None
        except AiBlocked:
            raise
        except Exception as exc:  # provider/network error: record it and escalate
            text, input_tokens, output_tokens, problem = '', prompt_tokens, 0, f'{type(exc).__name__}: {exc}'
        AiCall.objects.create(job=job, deal=deal, organization=organization, model=model, agent=agent,
                              task_type=task_type, is_development=is_development, input_tokens=input_tokens,
                              output_tokens=output_tokens, cost_usd=estimate_cost(model, input_tokens, output_tokens),
                              succeeded=problem is None, routing_reason=reason + (f' | rejected: {problem}' if problem else ''))
        if problem is None:
            if use_cache:
                AiCacheEntry.objects.update_or_create(fingerprint=fingerprint, defaults={
                    'task_type': task_type, 'model': model, 'output': text})
            return text
        errors.append(problem)
    raise AiBlocked(f'No acceptable result for "{task_type}" after {len(errors)} attempt(s): {errors[-1] if errors else "none"}')
