from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('operations', '0014_seed_openai_models')]

    operations = [
        migrations.AddField(model_name='chatmessage', name='suggestion', field=models.JSONField(blank=True, default=dict)),
    ]
