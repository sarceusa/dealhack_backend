"""Who may see which deals. Used by the admin and the API."""
from django.db.models import Q

from accounts.models import Membership


def user_role(user):
    """owner > admin > broker, matching the roles the front end understands."""
    if user.is_superuser or user.is_owner:
        return 'owner'
    if user.memberships.filter(is_active=True, role=Membership.Role.ADMIN).exists():
        return 'admin'
    return 'broker'


def visible_deals_filter(user, prefix=''):
    """Deals the user brokers, plus deals of brands where the user is an admin."""
    admin_orgs = Membership.objects.filter(user=user, is_active=True, role=Membership.Role.ADMIN).values('organization')
    return Q(**{f'{prefix}broker': user}) | Q(**{f'{prefix}organization__in': admin_orgs})


def visible_deals(user, queryset):
    if user_role(user) == 'owner':
        return queryset
    return queryset.filter(visible_deals_filter(user))


def can_use_brand(user, organization):
    if not organization.is_active:  # a brand switched off by the owner takes no new deals
        return False
    if user_role(user) == 'owner':
        return True
    return user.memberships.filter(is_active=True, organization=organization).exists()
