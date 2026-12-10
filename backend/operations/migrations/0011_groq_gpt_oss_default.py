"""Groq's default model: openai/gpt-oss-120b (llama-3.3-70b-versatile is no longer offered to new keys).

Checked with `manage.py ai_check` and a made-up interview task: valid JSON, answers only what the material
supports, in the seller's voice. Groq's data terms are the same for every model it hosts (see 0010).
"""
from django.db import migrations

OLD, NEW = 'llama-3.3-70b-versatile', 'openai/gpt-oss-120b'


def rename(apps, old, new):
    AiModel = apps.get_model('operations', 'AiModel')
    if not AiModel.objects.filter(provider='groq', name=new).exists():
        AiModel.objects.filter(provider='groq', name=old).update(name=new)


def forwards(apps, schema_editor):
    rename(apps, OLD, NEW)


def backwards(apps, schema_editor):
    rename(apps, NEW, OLD)


class Migration(migrations.Migration):
    dependencies = [('operations', '0010_seed_groq_model')]
    operations = [migrations.RunPython(forwards, backwards)]
