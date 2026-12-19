"""In-app notifications (prototype renderNotifications), created from audit events.

Each rule says who is told about an event: the deal's broker, the brand's administrators, the platform owners, or a
mix. The person who
caused the event is not notified of their own action. Users whose preference is "none" get no in-app notices.
"""
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import AuditEvent, Notification

BROKER, ADMINS, OWNERS = 'broker', 'admins', 'owners'
# action -> (title, tone, audience, step)
RULES = {
    'cim.ready_for_review': ('The CIM is ready for your review', 'good', (BROKER,), 3),
    'interview.ai_ready': ('The seller interview is ready to review', 'good', (BROKER,), 2),
    'interview.ai_stopped': ('AI suggestions for the seller interview stopped', 'amber', (BROKER,), 2),
    'seller.opened': ('The seller opened the interview', 'info', (BROKER,), 2),
    'seller.submitted': ('The seller submitted the interview', 'good', (BROKER,), 2),
    'seller.suggestion_added': ('The seller suggested an additional question', 'info', (BROKER,), 2),
    'cim.approved': ('CIM approved', 'good', (ADMINS,), 3),
    'listing.approved': ('Listing content approved: the launch can be scheduled', 'good', (ADMINS,), 5),
    'launch.saved': ('Launch scheduled and admin package prepared', 'info', (BROKER, ADMINS), 5),
    'launch.admin_ack': ('The administrator acknowledged the admin package', 'good', (BROKER,), 5),
    'launch.published': ('The listing was confirmed as published', 'good', (BROKER,), 5),
    'listing.tier_override': ('The BBS tier was set by an administrator', 'amber', (BROKER,), 5),
    'deal.relaunched': ('A relaunch was started', 'amber', (BROKER, ADMINS), 6),
    'qa.approved': ('Buyer Q&A pack approved', 'good', (ADMINS,), None),
    'ai.budget_soft_exceeded': ("AI spend passed the deal's soft limit", 'amber', (BROKER, ADMINS, OWNERS), None),
    'ai.budget_hard_reached': ('AI work stopped: the deal reached its AI budget', 'amber', (BROKER, ADMINS, OWNERS), None),
}


def recipients(event, audience):
    from accounts.models import Membership

    deal = event.deal
    people = {}
    if BROKER in audience and deal is not None:
        people[deal.broker_id] = deal.broker
    if ADMINS in audience and event.organization_id:
        for m in Membership.objects.filter(organization_id=event.organization_id, role=Membership.Role.ADMIN,
                                           is_active=True).select_related('user'):
            people[m.user_id] = m.user
    if OWNERS in audience:
        from accounts.models import User
        from django.db.models import Q

        for u in User.objects.filter(Q(is_owner=True) | Q(is_superuser=True), is_active=True):
            people[u.id] = u
    return [u for uid, u in people.items() if uid != event.actor_id and u.is_active and u.notify_pref != 'none']


def detail_for(event):
    deal = event.deal
    name = f'{deal.code} {deal.company_name}' if deal else ''
    if event.action.startswith('ai.budget_'):
        return f"{name} · ${event.data.get('spent')} spent, limit ${event.data.get('limit')}"
    if event.action == 'cim.ready_for_review':
        counts = event.data.get('counts') or {}
        open_ = ', '.join(f"{counts[k]} {k}" for k in ('critical', 'major', 'minor') if counts.get(k))
        return f"{name} · v{event.data.get('version')} · " + (f'findings to check: {open_}' if open_ else 'no findings')
    if event.actor_id is None and not event.action.startswith('seller.'):
        return name  # DealHack's own background work, not a person
    who = 'the seller' if event.actor_id is None else (event.actor.full_name or event.actor.email)
    return f'{name} · by {who}'


@receiver(post_save, sender=AuditEvent)
def notify(sender, instance, created, **kwargs):
    if not created or instance.action not in RULES:
        return
    title, tone, audience, step = RULES[instance.action]
    link = f'/deals/{instance.deal_id}' + (f'?step={step}' if step else '') if instance.deal_id else ''
    Notification.objects.bulk_create([
        Notification(user=user, deal=instance.deal, event=instance, title=title, detail=detail_for(instance), tone=tone, link=link)
        for user in recipients(instance, audience)])


def serialize(n):
    return {'_id': str(n.id), 'title': n.title, 'detail': n.detail, 'tone': n.tone, 'link': n.link,
            'read': bool(n.read_at), 'createdAt': n.created_at.isoformat()}
