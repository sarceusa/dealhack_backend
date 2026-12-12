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


def deal_role(user, deal):
    """The user's role for one deal: admin only in the deal's own brand. user_role() is 'admin' for an admin of any
    brand, so a deal-scoped power (tier override, package events) checks this instead."""
    if user.is_superuser or user.is_owner:
        return 'owner'
    if user.memberships.filter(is_active=True, role=Membership.Role.ADMIN, organization_id=deal.organization_id).exists():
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


def usable_brands(user):
    """Active brands this user may create deals in: every active brand for the owner, otherwise the active
    brands where the user has an active membership (the same rule as can_use_brand)."""
    from accounts.models import Organization

    brands = Organization.objects.filter(is_active=True)
    if user_role(user) != 'owner':
        brands = brands.filter(memberships__user=user, memberships__is_active=True).distinct()
    return brands.order_by('name')
