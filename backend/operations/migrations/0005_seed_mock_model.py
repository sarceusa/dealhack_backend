from django.db import migrations


def seed(apps, schema_editor):
    AiModel = apps.get_model('operations', 'AiModel')
    AiModel.objects.get_or_create(
        provider='mock', name='deterministic-mock',
        defaults={'tier': 'local', 'allows_confidential': True, 'is_active': True, 'benchmarks': {'*': 1.0},
                  'policy_url': 'local: no data leaves the server'},
    )


class Migration(migrations.Migration):
    dependencies = [('operations', '0004_ai_model_pricing')]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
