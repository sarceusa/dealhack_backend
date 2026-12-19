"""Check the AI set-up on this server: OpenAI (the only AI service, D77), its key, the models it offers and one tiny
completion per configured model.

Run after setting OPENAI_API_KEY (locally or in the Railway shell): `python manage.py ai_check`.
Sends only the fixed test prompt below; no deal data.
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from operations.ai import PROVIDERS, AiBlocked, OpenAIProvider, extract_json, openai_models
from operations.models import AiModel


class Command(BaseCommand):
    help = 'Check the OpenAI set-up (key, models, one tiny test completion per model).'

    def handle(self, *args, **options):
        enabled = settings.AI_PROVIDERS_ENABLED
        self.stdout.write(f'AI providers enabled: {", ".join(enabled) or "none"}')
        ignored = [p for p in enabled if p not in PROVIDERS]
        if ignored:
            self.stdout.write(f'Ignored (not used by DealHack): {", ".join(ignored)}. Set AI_PROVIDERS_ENABLED=openai.')
        if 'openai' not in enabled:
            raise CommandError('OpenAI is not enabled: set AI_PROVIDERS_ENABLED=openai.')
        self.check_openai()

    def check_openai(self):
        if not settings.OPENAI_API_KEY:
            raise CommandError('OPENAI_API_KEY is not set.')
        try:
            available = openai_models()
        except Exception as exc:  # network, key or service problem: report it plainly
            raise CommandError(f'Could not list OpenAI models: {exc}')
        self.stdout.write(f'OpenAI models available to this key: {len(available)}')
        for row in AiModel.objects.filter(provider='openai', is_active=True).order_by('output_usd_per_mtok'):
            state = 'available' if row.name in available else 'NOT available: correct the name in the Django admin'
            self.stdout.write(f'  {row.name} ({row.tier}, ${row.input_usd_per_mtok}/${row.output_usd_per_mtok} per 1M tokens): {state}')
            if row.name not in available:
                continue
            try:
                text, tokens_in, tokens_out = OpenAIProvider().complete(
                    row, 'Reply with JSON only.', 'Return the JSON object {"ok": true}.', 'ai_check')
                reply = extract_json(text)
            except (AiBlocked, ValueError, RuntimeError) as exc:
                raise CommandError(f'Test completion with {row.name} failed: {exc}')
            self.stdout.write(f'    test completion OK {reply} ({tokens_in} input / {tokens_out} output tokens)')
