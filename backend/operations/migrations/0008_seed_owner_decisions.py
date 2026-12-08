from django.db import migrations

DECISIONS = [
    ('OD-17', 'Relaunch eligibility: which deals may be relaunched, and how soon after the previous launch?', 'Relaunch start (step 6).'),
    ('OD-18', 'Relaunch similarity threshold: the new listing must be below 60% similar to the previous one (provisional).', 'Blocks relaunch listing approval.'),
    ('Q1', '5 of the 50 approved marketplace texts are over 4,000 characters. Is 4,000 a hard limit, or counted another way?', 'Listing approval is blocked above 4,000.'),
    ('Q2', '24 of the 50 example website titles are over 140 characters. Keep the 140 limit as a hard block?', 'Listing approval.'),
    ('Q3', 'Administrator email address(es) per brand for the Listing Info for Admin.', 'Without it the slot is reserved but no admin email is sent.'),
    ('Q4', 'Google Sheet ID, tab and a service account for the launch calendar; cell layout for AM/PM.', 'Replaces the local calendar.'),
    ('Q5', 'Representation line per business type: confirm the mapping taken from the 50 examples.', 'Printed on every admin form.'),
    ('Q6', 'Which roles must use MFA (owner, admin, broker)?', 'MFA_REQUIRED_ROLES is empty until decided.'),
    ('Q7', 'Approved AI providers and contracts (no training on inputs, retention), and API keys.', 'Interview tailoring, CIM drafting and editor review.'),
    ('Q8', 'Benchmark OM and brand CIM templates.', 'The generic 16:9 template is a placeholder.'),
    ('Q9', 'Per-deal AI budget figures and alert recipients.', 'Hard limit exists, figures do not.'),
    ('Q10', 'Email provider (SMTP host or API) and sending domain (SPF/DKIM).', 'Development writes .eml files to the outbox folder.'),
    ('Q11', 'Diamond renewal wording: now a fixed 3-option list (prototype); confirm.', 'Admin form content.'),
    ('Q12', 'Email blast date format: confirm the "PM - Dec 9th" style.', 'Admin form content.'),
    ('Q13', 'Relaunch similarity threshold and eligibility (see OD-17, OD-18).', 'Blocks relaunch listing approval.'),
]


def seed(apps, schema_editor):
    OwnerDecision = apps.get_model('operations', 'OwnerDecision')
    for code, question, impact in DECISIONS:
        OwnerDecision.objects.get_or_create(code=code, defaults={'question': question, 'impact': impact})


class Migration(migrations.Migration):
    dependencies = [('operations', '0007_owner_decision')]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
