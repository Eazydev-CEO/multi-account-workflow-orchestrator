from django.contrib import admin

from apps.workflows.models import WorkflowTemplate, WorkflowVersion


class WorkflowVersionInline(admin.TabularInline):
    model = WorkflowVersion
    extra = 0
    can_delete = False
    readonly_fields = ("number", "definition", "checksum", "published_by", "published_at")

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(WorkflowTemplate)
class WorkflowTemplateAdmin(admin.ModelAdmin):
    list_display = ("name", "organization", "provider", "trigger_type", "status")
    list_filter = ("status", "trigger_type", "provider")
    search_fields = ("name",)
    inlines = [WorkflowVersionInline]
