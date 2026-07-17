from django.contrib import admin

from apps.runs.models import AccountJob, StepExecution, WorkflowRun


class AccountJobInline(admin.TabularInline):
    model = AccountJob
    extra = 0
    readonly_fields = ("account", "status", "current_step_index", "attempt", "error")
    fields = readonly_fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(WorkflowRun)
class WorkflowRunAdmin(admin.ModelAdmin):
    list_display = ("id", "template", "organization", "status", "trigger",
                    "total_jobs", "completed_jobs", "failed_jobs", "created_at")
    list_filter = ("status", "trigger")
    inlines = [AccountJobInline]


@admin.register(StepExecution)
class StepExecutionAdmin(admin.ModelAdmin):
    list_display = ("job", "step_index", "step_id", "step_type", "status", "attempts", "duration_ms")
    list_filter = ("status", "step_type")
