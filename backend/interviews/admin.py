from django.contrib import admin

from deals.admin import DealScopedAdmin

from .models import Interview, InterviewVersion, Question


class QuestionInline(admin.TabularInline):
    model = Question
    extra = 0
    fields = ('section_position', 'section_title', 'position', 'prompt', 'answer', 'answer_state', 'is_required')


@admin.register(Interview)
class InterviewAdmin(DealScopedAdmin):
    list_display = ('deal', 'kind', 'sequence', 'status', 'submitted_at')
    list_filter = ('kind', 'status')
    inlines = [QuestionInline]


@admin.register(InterviewVersion)
class InterviewVersionAdmin(DealScopedAdmin):
    deal_path = 'interview__deal__'
    list_display = ('interview', 'number', 'created_at')
