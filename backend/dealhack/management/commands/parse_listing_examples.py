import json
import re
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from dealhack.reference_parsing import parse_listing_info


class Command(BaseCommand):
    help = ('Parse the client\'s "Listing Info" Word emails into the JSON read by import_listing_examples. '
            'Write the output outside the repository (default: private_media/reference/).')

    def add_arguments(self, parser):
        parser.add_argument('folder')
        parser.add_argument('output', nargs='?')

    def handle(self, *args, folder, output=None, **options):
        source = Path(folder)
        files = sorted(p for p in source.glob('*.docx') if not p.name.startswith('~$'))
        if not files:
            raise CommandError(f'No .docx files in {source}')
        rows = []
        for index, path in enumerate(files, start=1):
            prefix = re.match(r'^(\d+)_', path.name)
            rows.append(parse_listing_info(path, int(prefix.group(1)) if prefix else index))
        numbers = [r['exampleNumber'] for r in rows]
        if len(set(numbers)) != len(numbers):
            raise CommandError('Duplicate example numbers in file names')
        hashes = {}
        for row in rows:
            other = hashes.setdefault(row['sourceSha256'], row['referenceId'])
            if other != row['referenceId']:
                row['validationFlags'].append({'code': 'duplicate_source', 'severity': 'info',
                                               'detail': f'Same file content as {other}'})
        target = Path(output) if output else Path(settings.PRIVATE_MEDIA_ROOT) / 'reference' / 'listing_examples.json'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding='utf-8')
        flagged = sum(1 for r in rows if r['validationFlags'])
        self.stdout.write(self.style.SUCCESS(f'Parsed {len(rows)} examples ({flagged} with flags) -> {target}'))
