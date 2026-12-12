from django.db import migrations, models


class Migration(migrations.Migration):
    """A CIM picture is placed by page key ('key:<key>', up to 64 characters) so it follows its page."""

    dependencies = [
        ('deals', '0009_deal_auto_research'),
    ]

    operations = [
        migrations.AlterField(
            model_name='storedfile',
            name='cim_use',
            field=models.CharField(blank=True, max_length=80, null=True),
        ),
    ]
