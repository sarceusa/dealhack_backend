from django.contrib import admin

from .models import ListingReference


@admin.register(ListingReference)
class ListingReferenceAdmin(admin.ModelAdmin):
    list_display = ('reference_id', 'example_number', 'email_subject', 'source_file')
    search_fields = ('reference_id', 'email_subject', 'source_file')
    readonly_fields = ('reference_id', 'example_number', 'email_subject', 'source_file', 'source_sha256', 'data', 'imported_at')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
