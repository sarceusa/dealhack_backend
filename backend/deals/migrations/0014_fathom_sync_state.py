from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('deals', '0013_fathom_team_domains')]

    operations = [
        migrations.AddField(model_name='fathomconnection', name='sync_state',
                            field=models.JSONField(blank=True, default=dict)),
    ]
