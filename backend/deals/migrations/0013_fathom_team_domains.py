from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('deals', '0012_fathom_calls')]

    operations = [
        migrations.AddField(model_name='fathomconnection', name='team_domains',
                            field=models.JSONField(blank=True, default=list)),
    ]
