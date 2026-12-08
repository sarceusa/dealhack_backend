import json,re
from pathlib import Path
from django.core.management.base import BaseCommand,CommandError
from dealhack.models import ListingReference
class Command(BaseCommand):
    help='Idempotently import the 50 client-supplied read-only listing reference documents'
    def add_arguments(self,parser):parser.add_argument('path')
    def handle(self,*args,**options):
        path=Path(options['path']);rows=json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(rows,list):raise CommandError('Expected list')
        seen=set();n=0
        for row in rows:
            rid=row.get('referenceId','')
            if not re.fullmatch(r'DH-LIST-\d{3}',rid) or rid in seen:raise CommandError(f'Invalid/duplicate reference id: {rid}')
            seen.add(rid)
            if not re.fullmatch('[0-9a-f]{64}',row.get('sourceSha256','')):raise CommandError('Missing SHA-256')
            ListingReference.objects.update_or_create(reference_id=rid,defaults={'example_number':row['exampleNumber'],'email_subject':row.get('emailSubject',''),'source_file':row['sourceFile'],'source_sha256':row['sourceSha256'],'data':row})
            n+=1
        self.stdout.write(self.style.SUCCESS(f'Upserted {n} reference examples (preserved original wording).'))
