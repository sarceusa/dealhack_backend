from django.db import migrations, models


class Migration(migrations.Migration):
    """Private provenance of a picture DealHack fetched (free stock from Unsplash, D52)."""

    dependencies = [
        ('deals', '0010_cim_use_page_key'),
    ]

    operations = [
        migrations.AddField(
            model_name='storedfile',
            name='provenance',
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
