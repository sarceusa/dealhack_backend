from django.contrib import admin

from .models import Deal, FinancialLine, FinancialReview, ResearchItem, StoredFile
from .permissions import user_role, visible_deals_filter


class DealScopedAdmin(admin.ModelAdmin):
    """Limits rows to deals the logged-in user may see."""

    deal_path = 'deal__'

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if user_role(request.user) == 'owner':
            return qs
        return qs.filter(visible_deals_filter(request.user, self.deal_path))


@admin.register(Deal)
class DealAdmin(DealScopedAdmin):
    deal_path = ''
    list_display = ('code', 'company_name', 'organization', 'broker', 'stage', 'updated_at')
    list_filter = ('stage', 'organization')
    search_fields = ('code', 'company_name', 'owner_email')


@admin.register(StoredFile)
class StoredFileAdmin(DealScopedAdmin):
    list_display = ('__str__', 'deal', 'category', 'size_bytes', 'created_at')
    list_filter = ('category',)


@admin.register(ResearchItem)
class ResearchItemAdmin(DealScopedAdmin):
    list_display = ('__str__', 'deal', 'confidence', 'verified_at')
    list_filter = ('confidence',)


class FinancialLineInline(admin.TabularInline):
    model = FinancialLine
    extra = 0


@admin.register(FinancialReview)
class FinancialReviewAdmin(DealScopedAdmin):
    list_display = ('deal', 'version', 'status', 'approved_at')
    list_filter = ('status',)
    inlines = [FinancialLineInline]
