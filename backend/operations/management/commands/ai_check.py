"""Check the AI set-up on this server: enabled providers, the Groq key, its models and one tiny completion.

Run after setting GROQ_API_KEY (locally or in the Railway shell): `python manage.py ai_check`.
Sends only the fixed test prompt below; no deal data.
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from operations.ai import AiBlocked, OpenAICompatibleProvider, extract_json, groq_models
from operations.models import AiModel


class Command(BaseCommand):
    help = 'Check the AI provider set-up (Groq key, model, one tiny test completion).'

    def handle(self, *args, **options):
        enabled = settings.AI_PROVIDERS_ENABLED
        self.stdout.write(f'AI providers enabled: {", ".join(enabled) or "none"}')
        if 'groq' not in enabled:
            self.stdout.write('Groq is not enabled: set AI_PROVIDERS_ENABLED=groq to use it.')
            return
        if not settings.GROQ_API_KEY:
            raise CommandError('GROQ_API_KEY is not set.')
        row = AiModel.objects.filter(provider='groq', is_active=True).first()
        if row is None:
            raise CommandError('There is no active Groq model row (run manage.py migrate).')
        name = settings.GROQ_MODEL or row.name
        try:
            available = groq_models()
        except Exception as exc:  # network, key or service problem: report it plainly
            raise CommandError(f'Could not list Groq models: {exc}')
        self.stdout.write(f'Models available to this key: {", ".join(available) or "none"}')
        self.stdout.write(f'Configured model: {name} ({"available" if name in available else "NOT available"})')
        try:
            text, tokens_in, tokens_out = OpenAICompatibleProvider().complete(
                row, 'Reply with JSON only.', 'Return the JSON object {"ok": true}.', 'ai_check')
            reply = extract_json(text)
        except (AiBlocked, ValueError, RuntimeError) as exc:
            raise CommandError(f'Test completion failed: {exc}')
        self.stdout.write(f'Test completion: OK {reply} ({tokens_in} input / {tokens_out} output tokens)')
