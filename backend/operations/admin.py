from django.contrib import admin

from .models import AiCall, AiModel, AuditEvent, ChangeProposal, ChatMessage, EmailMessage, Job


@admin.register(Job)
class JobAdmin(admin.ModelAdmin):
    list_display = ('kind', 'status', 'attempts', 'max_attempts', 'deal', 'updated_at')
    list_filter = ('status', 'kind')


@admin.register(AiModel)
class AiModelAdmin(admin.ModelAdmin):
    list_display = ('provider', 'name', 'tier', 'allows_confidential', 'supports_images', 'is_active')
    list_filter = ('tier', 'allows_confidential', 'supports_images', 'is_active')


@admin.register(AiCall)
class AiCallAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'agent', 'task_type', 'model', 'deal', 'cost_usd', 'succeeded')
    list_filter = ('is_development', 'succeeded', 'task_type')


@admin.register(EmailMessage)
class EmailMessageAdmin(admin.ModelAdmin):
    list_display = ('subject', 'kind', 'status', 'deal', 'accepted_at', 'delivered_at')
    list_filter = ('status', 'kind')


@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = ('__str__', 'deal', 'role', 'created_at')


@admin.register(ChangeProposal)
class ChangeProposalAdmin(admin.ModelAdmin):
    list_display = ('title', 'scope', 'status', 'occurrences', 'decided_at')
    list_filter = ('scope', 'status')


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    """Read-only: the audit log is append-only."""

    list_display = ('created_at', 'action', 'object_type', 'object_id', 'actor', 'deal')
    list_filter = ('action', 'object_type')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
