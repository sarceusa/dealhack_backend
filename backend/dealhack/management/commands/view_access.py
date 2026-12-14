"""Print every route with the access check its view makes (SEC-01 groundwork; api.access_inventory)."""
from django.core.management.base import BaseCommand

from api.access_inventory import OWN_ACCOUNT, PUBLIC, inventory


class Command(BaseCommand):
    help = 'List every route and how its view checks access; flagged views first.'

    def handle(self, *args, **options):
        rows = sorted(inventory(), key=lambda r: (not r['flag'], r['kind'], r['route']))
        for row in rows:
            note = row['flag'] or PUBLIC.get(row['name']) or OWN_ACCOUNT.get(row['name'], '')
            self.stdout.write(f"{row['kind']:16} {row['route']:62} {row['name']}" + (f'  [{note}]' if note else ''))
        flagged = sum(1 for r in rows if r['flag'])
        self.stdout.write(f'{len(rows)} routes, {flagged} flagged.')
