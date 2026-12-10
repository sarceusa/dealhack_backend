"""Groq's free tier (OpenAI-compatible API) as an approved model for deal data.

Groq keeps no inference data by default, offers Zero Data Retention to every account and states that customer
data is not used to train models (https://console.groq.com/docs/your-data, https://trust.groq.com/faq). The client
approved a free model for interview inputs; this records owner decision Q7 for Groq. It is used only when
AI_PROVIDERS_ENABLED includes "groq" and GROQ_API_KEY is set.
"""
from django.db import migrations

POLICY_URL = 'https://console.groq.com/docs/your-data'


def seed(apps, schema_editor):
    AiModel = apps.get_model('operations', 'AiModel')
    AiModel.objects.get_or_create(
        provider='groq', name='llama-3.3-70b-versatile',
        defaults={'tier': 'free', 'allows_confidential': True, 'is_active': True, 'benchmarks': {'*': 0.8},
                  'policy_url': POLICY_URL},
    )


class Migration(migrations.Migration):
    dependencies = [('operations', '0009_phase4_brand_proposals')]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
