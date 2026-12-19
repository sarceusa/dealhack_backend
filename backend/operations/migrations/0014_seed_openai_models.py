"""OpenAI as an approved provider for deal data (client decision 2026-12: Jason supplied an OpenAI API key and asked for
the cheapest models wherever possible and the most capable one for the OM/CIM).

The OpenAI API does not train on inputs (https://developers.openai.com/api/docs/guides/your-data); Zero Data Retention
needs OpenAI's approval and is not assumed. Three rows, used only when AI_PROVIDERS_ENABLED includes "openai" and
OPENAI_API_KEY is set: the cheapest model for routine work, the mid model for reviews, the most capable for writing
the CIM (operations.ai.TASK_MIN_SCORE picks it through the benchmarks below). Prices are USD per 1M tokens as listed on
2026-12-18; names and prices can be changed in the Django admin when OpenAI renames or reprices a model.
"""
from decimal import Decimal

from django.db import migrations

POLICY_URL = 'https://developers.openai.com/api/docs/guides/your-data'
MODELS = [
    ('gpt-6-luna', 'economy', '0.10', '0.50', 0.8),
    ('gpt-6.2-sol', 'premium', '2.00', '10.00', 0.88),
    ('gpt-6.3-astra', 'premium', '8.00', '40.00', 0.95),
]


def seed(apps, schema_editor):
    AiModel = apps.get_model('operations', 'AiModel')
    for name, tier, price_in, price_out, score in MODELS:
        AiModel.objects.get_or_create(provider='openai', name=name, defaults={
            'tier': tier, 'allows_confidential': True, 'is_active': True, 'policy_url': POLICY_URL,
            'supports_images': True, 'input_usd_per_mtok': Decimal(price_in), 'output_usd_per_mtok': Decimal(price_out),
            'benchmarks': {'*': score}})


def unseed(apps, schema_editor):
    apps.get_model('operations', 'AiModel').objects.filter(provider='openai', name__in=[m[0] for m in MODELS]).delete()


class Migration(migrations.Migration):
    dependencies = [('operations', '0013_ai_model_supports_images')]
    operations = [migrations.RunPython(seed, unseed)]
