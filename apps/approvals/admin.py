from django.contrib import admin

from apps.approvals.models import ApprovalRequest


@admin.register(ApprovalRequest)
class ApprovalRequestAdmin(admin.ModelAdmin):
    list_display = ("id", "organization", "kind", "run", "status", "requested_by", "decided_by", "decided_at")
    list_filter = ("status", "kind")
