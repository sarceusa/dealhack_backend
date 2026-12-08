"""Create one test account per role so the client can try every workflow.

    python manage.py seed_test_accounts                # create missing accounts, random passwords
    python manage.py seed_test_accounts --reset        # also give existing test accounts new passwords
    python manage.py seed_test_accounts --password X   # use one shared password (min. 12 characters)

Accounts (domain set with --domain, default dealhack.test):
    owner@          owner: every brand, every deal, Django admin (/admin/)
    admin.<brand>@  brand admin: all deals of that brand, listing examples; receives that brand's
                    "Listing Info for Admin" emails unless the brand already has an admin address
    broker1.<brand>@, broker2.<brand>@   brokers: only their own deals (two, to show the separation)

The seller needs no account: the broker's invite produces the seller link.
Passwords are printed once and written to private_media/test_accounts.csv (git-ignored).
"""
import csv
import secrets

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import Membership, Organization, User


class Command(BaseCommand):
    help = 'Create or refresh test accounts for every role (owner, brand admins, brokers).'

    def add_arguments(self, parser):
        parser.add_argument('--domain', default='dealhack.test')
        parser.add_argument('--password', help='One shared password instead of random ones (min. 12 characters).')
        parser.add_argument('--reset', action='store_true', help='Set new passwords on accounts that already exist.')

    def handle(self, *args, domain, password, reset, **options):
        if password is not None and len(password) < 12:
            raise CommandError('--password must be at least 12 characters')
        organizations = list(Organization.objects.order_by('name'))
        if not organizations:
            raise CommandError('No brands found; run migrate first')

        plan = [('owner', None, f'owner@{domain}', 'Test Owner')]
        for org in organizations:
            short = org.slug.split('-')[0]
            plan.append(('admin', org, f'admin.{short}@{domain}', f'{org.name} Admin'))
            plan.append(('broker', org, f'broker1.{short}@{domain}', f'{org.name} Broker One'))
            plan.append(('broker', org, f'broker2.{short}@{domain}', f'{org.name} Broker Two'))

        rows = []
        with transaction.atomic():
            for role, org, email, name in plan:
                user = User.objects.filter(email__iexact=email).first()
                created = user is None
                if created:
                    user = User(email=email, full_name=name)
                if role == 'owner':
                    user.is_owner = user.is_staff = user.is_superuser = True
                user.is_active = True
                new_password = None
                if created or reset:
                    new_password = password or secrets.token_urlsafe(12)
                    user.set_password(new_password)
                user.save()
                if org is not None:
                    membership, _ = Membership.objects.get_or_create(user=user, organization=org, defaults={'role': role})
                    if membership.role != role or not membership.is_active:
                        membership.role, membership.is_active = role, True
                        membership.save()
                    if role == 'admin' and not (org.email_recipients or {}).get('admin'):
                        org.email_recipients = {**(org.email_recipients or {}), 'admin': [email]}
                        org.save(update_fields=['email_recipients', 'updated_at'])
                rows.append((role, org.name if org else 'All brands', email,
                             new_password or '(unchanged — use --reset for a new one)', 'created' if created else 'existing'))

        width = max(len(r[2]) for r in rows)
        self.stdout.write(f"{'ROLE':7} {'BRAND':16} {'EMAIL':{width}}  PASSWORD")
        for role, brand, email, pw, state in rows:
            self.stdout.write(f'{role:7} {brand:16} {email:{width}}  {pw}  [{state}]')

        target = settings.PRIVATE_MEDIA_ROOT / 'test_accounts.csv'
        target.parent.mkdir(parents=True, exist_ok=True)
        known = {}
        if target.exists():
            with target.open(newline='', encoding='utf-8') as f:
                known = {r['email']: r for r in csv.DictReader(f)}
        for role, brand, email, pw, _ in rows:
            if not pw.startswith('(') or email not in known:
                known[email] = {'role': role, 'brand': brand, 'email': email, 'password': pw}
        with target.open('w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=['role', 'brand', 'email', 'password'])
            writer.writeheader()
            writer.writerows(known.values())
        self.stdout.write(self.style.SUCCESS(f'\n{len(rows)} accounts ready. Saved to {target} (not in git).'))
