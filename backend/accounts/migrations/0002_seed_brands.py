from django.db import migrations

BRANDS = [
    ('Website Closers', 'website-closers'),
    ('SellerForce', 'sellerforce'),
    ('DealPipe', 'dealpipe'),
]


def add_brands(apps, schema_editor):
    Organization = apps.get_model('accounts', 'Organization')
    for name, slug in BRANDS:
        Organization.objects.get_or_create(slug=slug, defaults={'name': name})


class Migration(migrations.Migration):
    dependencies = [('accounts', '0001_initial')]

    # Reversing leaves the brands in place: other rows may already point at them.
    operations = [migrations.RunPython(add_brands, migrations.RunPython.noop)]
