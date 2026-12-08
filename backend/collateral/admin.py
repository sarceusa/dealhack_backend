from django.contrib import admin

from deals.admin import DealScopedAdmin

from .models import LOCKED_STATUSES, BuyerQaPack, CimVersion, Launch, ListingInfo, ListingVersion, ReviewItem, Slot


class LockedWhenApprovedAdmin(DealScopedAdmin):
    """Approved versions are read-only here; the database trigger enforces the same rule."""

    def get_readonly_fields(self, request, obj=None):
        if obj is not None and obj.status in LOCKED_STATUSES:
            return [f.name for f in self.model._meta.fields if f.name != 'status']
        return super().get_readonly_fields(request, obj)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.status in LOCKED_STATUSES:
            return False
        return super().has_delete_permission(request, obj)


@admin.register(CimVersion)
class CimVersionAdmin(LockedWhenApprovedAdmin):
    list_display = ('deal', 'number', 'status', 'template_key', 'approved_at')
    list_filter = ('status',)


class ListingInfoInline(admin.StackedInline):
    model = ListingInfo
    extra = 0


@admin.register(ListingVersion)
class ListingVersionAdmin(LockedWhenApprovedAdmin):
    list_display = ('deal', 'number', 'status', 'available_at', 'approved_at')
    list_filter = ('status',)
    inlines = [ListingInfoInline]


@admin.register(ReviewItem)
class ReviewItemAdmin(DealScopedAdmin):
    list_display = ('__str__', 'deal', 'kind', 'severity', 'status')
    list_filter = ('kind', 'severity', 'status')


@admin.register(BuyerQaPack)
class BuyerQaPackAdmin(DealScopedAdmin):
    list_display = ('deal', 'number', 'approved_at')


@admin.register(Launch)
class LaunchAdmin(DealScopedAdmin):
    list_display = ('deal', 'number', 'has_material_changes', 'created_at')


@admin.register(Slot)
class SlotAdmin(admin.ModelAdmin):
    list_display = ('organization', 'slot_date', 'period', 'status', 'launch')
    list_filter = ('status', 'organization')
