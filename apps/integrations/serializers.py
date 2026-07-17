"""REST API serializers. Secrets never serialize: credentials expose only a
masked hint; API keys only their masked prefix; webhook secrets never at all."""
from __future__ import annotations

from rest_framework import serializers

from apps.approvals.models import ApprovalRequest
from apps.connected.models import AccountGroup, AccountStatus, ConnectedAccount
from apps.providers.registry import all_adapters
from apps.runs.models import AccountJob, WorkflowRun
from apps.workflows.models import WorkflowTemplate


class ConnectedAccountSerializer(serializers.ModelSerializer):
    credential_hint = serializers.CharField(read_only=True)
    api_token = serializers.CharField(write_only=True, required=False, allow_blank=True)

    class Meta:
        model = ConnectedAccount
        fields = [
            "id", "name", "provider", "external_id", "status", "health",
            "capabilities", "tags", "credential_hint", "api_token",
            "last_synced_at", "last_failure_at", "last_error", "notes",
            "created_at", "updated_at",
        ]
        read_only_fields = [
            "id", "health", "capabilities", "credential_hint",
            "last_synced_at", "last_failure_at", "last_error", "created_at", "updated_at",
        ]

    def validate_provider(self, value):
        if value not in all_adapters():
            raise serializers.ValidationError(f"Unknown provider '{value}'.")
        return value

    def validate_status(self, value):
        if value not in AccountStatus.values:
            raise serializers.ValidationError("Invalid status.")
        return value

    def create(self, validated_data):
        token = validated_data.pop("api_token", "")
        account = ConnectedAccount(**validated_data)
        if token:
            account.set_credentials({"api_token": token})
        account.save()
        return account

    def update(self, instance, validated_data):
        token = validated_data.pop("api_token", "")
        validated_data.pop("provider", None)  # provider is immutable
        for field, value in validated_data.items():
            setattr(instance, field, value)
        if token:
            credentials = instance.get_credentials()
            credentials["api_token"] = token
            instance.set_credentials(credentials)
        instance.save()
        return instance


class AccountGroupSerializer(serializers.ModelSerializer):
    account_ids = serializers.PrimaryKeyRelatedField(
        source="accounts", many=True, required=False,
        queryset=ConnectedAccount.objects.none(),
    )
    member_count = serializers.SerializerMethodField()

    class Meta:
        model = AccountGroup
        fields = ["id", "name", "description", "is_dynamic", "filters",
                  "account_ids", "member_count", "created_at"]
        read_only_fields = ["id", "member_count", "created_at"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        organization = getattr(request._request, "organization", None) if request else None
        if organization is not None:
            self.fields["account_ids"].child_relation.queryset = ConnectedAccount.objects.filter(
                organization=organization
            )

    def get_member_count(self, obj) -> int:
        return obj.resolve_accounts().count()


class WorkflowTemplateSerializer(serializers.ModelSerializer):
    current_version_number = serializers.IntegerField(
        source="current_version.number", read_only=True, default=None
    )

    class Meta:
        model = WorkflowTemplate
        fields = [
            "id", "name", "description", "provider", "trigger_type", "status",
            "requires_approval", "max_retries", "backoff_base_seconds",
            "backoff_max_seconds", "per_account_concurrency", "global_concurrency",
            "jitter_seconds", "draft_definition", "current_version_number",
            "created_at", "updated_at",
        ]
        read_only_fields = ["id", "status", "current_version_number", "created_at", "updated_at"]

    def validate_provider(self, value):
        if value not in all_adapters():
            raise serializers.ValidationError(f"Unknown provider '{value}'.")
        return value


class AccountJobSerializer(serializers.ModelSerializer):
    account_name = serializers.CharField(source="account.name", read_only=True)
    account_external_id = serializers.CharField(source="account.external_id", read_only=True)

    class Meta:
        model = AccountJob
        fields = [
            "id", "account", "account_name", "account_external_id", "status",
            "current_step_index", "attempt", "step_retries", "error",
            "started_at", "finished_at",
        ]


class WorkflowRunSerializer(serializers.ModelSerializer):
    workflow_name = serializers.CharField(source="template.name", read_only=True)
    version_number = serializers.IntegerField(source="version.number", read_only=True)
    egress_profile_name = serializers.CharField(
        source="egress_profile.name", read_only=True, default=None
    )
    progress_percent = serializers.IntegerField(read_only=True)

    class Meta:
        model = WorkflowRun
        fields = [
            "id", "template", "workflow_name", "version_number", "trigger", "status",
            "idempotency_key", "variables", "scheduled_for", "jitter_seconds",
            "egress_profile_name", "total_jobs", "completed_jobs", "failed_jobs",
            "cancelled_jobs", "progress_percent", "error",
            "started_at", "finished_at", "created_at",
        ]
        read_only_fields = fields


class StartRunSerializer(serializers.Serializer):
    workflow_id = serializers.IntegerField()
    account_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, allow_empty=True
    )
    group_id = serializers.IntegerField(required=False, allow_null=True)
    variables = serializers.DictField(required=False)
    idempotency_key = serializers.CharField(required=False, max_length=64)
    scheduled_for = serializers.DateTimeField(required=False, allow_null=True)

    def validate(self, attrs):
        if not attrs.get("account_ids") and not attrs.get("group_id"):
            raise serializers.ValidationError("Provide account_ids or group_id.")
        return attrs


class ApprovalSerializer(serializers.ModelSerializer):
    workflow_name = serializers.CharField(source="run.template.name", read_only=True)
    requested_by_email = serializers.EmailField(
        source="requested_by.email", read_only=True, default=None
    )
    decided_by_email = serializers.EmailField(
        source="decided_by.email", read_only=True, default=None
    )

    class Meta:
        model = ApprovalRequest
        fields = [
            "id", "kind", "run", "job", "step_index", "step_id", "message", "status",
            "workflow_name", "requested_by_email", "decided_by_email",
            "reason", "decided_at", "created_at",
        ]
        read_only_fields = fields


class DecideApprovalSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=["approve", "reject", "request_changes"])
    reason = serializers.CharField(required=False, allow_blank=True, max_length=500)
