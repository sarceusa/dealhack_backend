from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from dealhack.models import ApprovedCopyExample
from dealhack.reference_parsing import parse_approved_copy


class Command(BaseCommand):
    help = 'Idempotently import owner-approved Marketplace Content and Company Overview examples (read-only references).'

    def add_arguments(self, parser):
        parser.add_argument('folder')

    @transaction.atomic
    def handle(self, *args, folder, **options):
        files = sorted(p for p in Path(folder).glob('*.docx') if not p.name.startswith('~$'))
        if not files:
            raise CommandError(f'No .docx files in {folder}')
        created = problems = 0
        for path in files:
            row = parse_approved_copy(path)
            if not row['marketplace'] or not row['overview']:
                problems += 1
                self.stderr.write(f'  {path.name}: marketplace or overview not found')
            _, new = ApprovedCopyExample.objects.update_or_create(source_file=row.pop('source_file'), defaults=row)
            created += new
        self.stdout.write(self.style.SUCCESS(
            f'Imported {len(files)} approved copy examples ({created} new, {problems} with missing parts).'))
