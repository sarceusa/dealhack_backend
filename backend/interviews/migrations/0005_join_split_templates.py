"""Join library questions that an earlier import stored in two parts.

The legacy parser joined a question broken over two paragraphs only when the second part started in lower case, so
'Do you utilize third contractors ... (i.e., SEO, PPC management,' + 'Content Development, fulfillment, inventory
management, etc.)' became two questions. interviews.library now joins a bracket closed on the next line; this
applies the same rule to libraries already stored. Interviews already generated are not changed.
"""
from django.db import migrations


def join_split_templates(apps, schema_editor):
    QuestionTemplate = apps.get_model('interviews', 'QuestionTemplate')
    keys = list(QuestionTemplate.objects.order_by().values_list('industry_key', flat=True).distinct())
    for key in keys:
        rows = list(QuestionTemplate.objects.filter(industry_key=key).order_by('section_position', 'position', 'id'))
        joined_tails = set()
        for head, tail in zip(rows, rows[1:]):
            if head.id in joined_tails or head.section_title != tail.section_title:
                continue
            if not (head.prompt.count('(') > head.prompt.count(')') and tail.prompt.count(')') > tail.prompt.count('(')):
                continue
            prompt = f'{head.prompt} {tail.prompt}'
            joined_tails.add(tail.id)
            tail.delete()
            if QuestionTemplate.objects.filter(industry_key=key, section_title=head.section_title, prompt=prompt).exists():
                head.delete()  # the library already holds the whole question
            else:
                head.prompt = prompt
                head.save(update_fields=['prompt'])


class Migration(migrations.Migration):
    dependencies = [('interviews', '0004_phase4_blocks_versions')]

    operations = [migrations.RunPython(join_split_templates, migrations.RunPython.noop)]
