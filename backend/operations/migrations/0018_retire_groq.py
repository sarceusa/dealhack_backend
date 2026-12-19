"""OpenAI is the only AI service (D77, client decision 2026-12-19: "use only openai"). The Groq model rows are switched
off rather than deleted: past AiCall rows keep their model for the cost history."""
from django.db import migrations


def retire(apps, schema_editor):
    apps.get_model('operations', 'AiModel').objects.filter(provider='groq').update(is_active=False)


def restore(apps, schema_editor):
    apps.get_model('operations', 'AiModel').objects.filter(provider='groq').update(is_active=True)


class Migration(migrations.Migration):
    dependencies = [('operations', '0017_qa_runs_incidents')]
    operations = [migrations.RunPython(retire, restore)]
