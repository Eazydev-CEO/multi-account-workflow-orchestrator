"""REST API v1 viewsets. Every queryset is filtered by the request's bound
organization (session active-org or API-key org) — cross-org access is
impossible by construction (IDOR-safe)."""
from __future__ import annotations

from django.shortcuts import get_object_or_404
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.approvals import services as approval_services
from apps.approvals.models import ApprovalRequest
from apps.audits.services import record_audit
from apps.connected.models import AccountGroup, ConnectedAccount
from apps.core.health import health_summary
from apps.core.rbac import Perm
from apps.integrations.permissions import ScopedOrgPermission
from apps.integrations.serializers import (
    AccountGroupSerializer,
    AccountJobSerializer,
    ApprovalSerializer,
    ConnectedAccountSerializer,
    DecideApprovalSerializer,
    StartRunSerializer,
    WorkflowRunSerializer,
    WorkflowTemplateSerializer,
)
from apps.providers.health import provider_health
from apps.providers.registry import all_adapters
from apps.runs import services as run_services
from apps.runs.models import WorkflowRun
from apps.workflows.models import WorkflowTemplate


def _org(request):
    return getattr(request._request, "organization", None)


def _actor(request):
    user = getattr(request._request, "user", None)
    return user if getattr(user, "pk", None) else None


def _membership_role(request):
    membership = getattr(request._request, "membership", None)
    return membership.role if membership else None


class ConnectedAccountViewSet(viewsets.ModelViewSet):
    serializer_class = ConnectedAccountSerializer
    permission_classes = [
        ScopedOrgPermission(
            read_perm=Perm.VIEW_ACCOUNTS, write_perm=Perm.MANAGE_ACCOUNTS, write_scope="accounts:write"
        )
    ]

    def get_queryset(self):
        qs = ConnectedAccount.objects.filter(organization=_org(self.request)).order_by("name")
        provider = self.request.query_params.get("provider")
        account_status = self.request.query_params.get("status")
        if provider:
            qs = qs.filter(provider=provider)
        if account_status:
            qs = qs.filter(status=account_status)
        return qs

    def perform_create(self, serializer):
        account = serializer.save(organization=_org(self.request), created_by=_actor(self.request))
        record_audit(
            actor=_actor(self.request), organization=_org(self.request),
            action="account.connected", target=account, metadata={"via": "api"},
        )

    def perform_update(self, serializer):
        account = serializer.save()
        record_audit(
            actor=_actor(self.request), organization=_org(self.request),
            action="account.updated", target=account, metadata={"via": "api"},
        )

    def perform_destroy(self, instance):
        record_audit(
            actor=_actor(self.request), organization=_org(self.request),
            action="account.deleted", target=instance, metadata={"via": "api"},
        )
        instance.delete()


class AccountGroupViewSet(viewsets.ModelViewSet):
    serializer_class = AccountGroupSerializer
    permission_classes = [
        ScopedOrgPermission(
            read_perm=Perm.VIEW_ACCOUNTS, write_perm=Perm.MANAGE_GROUPS, write_scope="groups:write"
        )
    ]

    def get_queryset(self):
        return AccountGroup.objects.filter(organization=_org(self.request)).order_by("name")

    def perform_create(self, serializer):
        group = serializer.save(organization=_org(self.request), created_by=_actor(self.request))
        record_audit(
            actor=_actor(self.request), organization=_org(self.request),
            action="group.saved", target=group, metadata={"via": "api"},
        )


class WorkflowViewSet(viewsets.ModelViewSet):
    serializer_class = WorkflowTemplateSerializer
    permission_classes = [
        ScopedOrgPermission(
            read_perm=Perm.VIEW_WORKFLOWS, write_perm=Perm.MANAGE_WORKFLOWS, write_scope="runs:write"
        )
    ]

    def get_queryset(self):
        return (
            WorkflowTemplate.objects.filter(organization=_org(self.request))
            .select_related("current_version")
            .order_by("name")
        )

    def perform_create(self, serializer):
        template = serializer.save(organization=_org(self.request), created_by=_actor(self.request))
        record_audit(
            actor=_actor(self.request), organization=_org(self.request),
            action="workflow.saved", target=template, metadata={"via": "api"},
        )

    @action(detail=True, methods=["post"])
    def publish(self, request, pk=None):
        template = self.get_object()
        from apps.workflows.services import WorkflowStateError, publish_workflow
        from apps.workflows.steps import WorkflowValidationError

        try:
            version = publish_workflow(template, _actor(request))
        except WorkflowValidationError as exc:
            return Response({"detail": "Validation failed.", "problems": exc.problems}, status=400)
        except WorkflowStateError as exc:
            return Response({"detail": str(exc)}, status=409)
        return Response({"published_version": version.number})


class WorkflowRunViewSet(viewsets.ReadOnlyModelViewSet):
    """Runs are created via POST (StartRunSerializer) and controlled through
    explicit actions — never edited directly."""

    serializer_class = WorkflowRunSerializer
    permission_classes = [
        ScopedOrgPermission(
            read_perm=Perm.VIEW_WORKFLOWS, write_perm=Perm.RUN_WORKFLOWS, write_scope="runs:write"
        )
    ]

    def get_queryset(self):
        qs = (
            WorkflowRun.objects.filter(organization=_org(self.request))
            .select_related("template", "version", "egress_profile")
        )
        run_status = self.request.query_params.get("status")
        workflow_id = self.request.query_params.get("workflow")
        if run_status:
            qs = qs.filter(status=run_status)
        if workflow_id:
            qs = qs.filter(template_id=workflow_id)
        return qs

    def create(self, request):
        serializer = StartRunSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        organization = _org(request)
        template = get_object_or_404(
            WorkflowTemplate, pk=data["workflow_id"], organization=organization
        )
        if data.get("group_id"):
            group = get_object_or_404(AccountGroup, pk=data["group_id"], organization=organization)
            accounts = list(group.resolve_accounts())
        else:
            accounts = list(
                ConnectedAccount.objects.filter(
                    organization=organization, id__in=data.get("account_ids", [])
                )
            )
        try:
            run = run_services.start_run(
                template=template,
                organization=organization,
                accounts=accounts,
                user=_actor(request),
                trigger="manual",
                variables=data.get("variables") or {},
                scheduled_for=data.get("scheduled_for"),
                idempotency_key=data.get("idempotency_key"),
                membership_role=_membership_role(request),
            )
        except run_services.RunCreationError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(WorkflowRunSerializer(run).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"])
    def jobs(self, request, pk=None):
        run = self.get_object()
        jobs = run.jobs.select_related("account").order_by("id")
        page = self.paginate_queryset(jobs)
        serializer = AccountJobSerializer(page or jobs, many=True)
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)

    def _control(self, request, method, success_detail):
        run = self.get_object()
        try:
            method(run, _actor(request))
        except (run_services.RunActionError, run_services.RunCreationError) as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        run.refresh_from_db()
        return Response({"detail": success_detail, "status": run.status})

    @action(detail=True, methods=["post"])
    def pause(self, request, pk=None):
        return self._control(request, run_services.pause_run, "Run paused.")

    @action(detail=True, methods=["post"])
    def resume(self, request, pk=None):
        return self._control(request, run_services.resume_run, "Run resumed.")

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        return self._control(request, run_services.cancel_run, "Run cancelled.")

    @action(detail=True, methods=["post"])
    def retry(self, request, pk=None):
        run = self.get_object()
        try:
            count = run_services.retry_run(run, _actor(request))
        except run_services.RunActionError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        return Response({"detail": f"Retrying {count} failed job(s)."})

    @action(detail=True, methods=["post"])
    def clone(self, request, pk=None):
        run = self.get_object()
        try:
            new_run = run_services.clone_run(run, _actor(request), membership_role=_membership_role(request))
        except (run_services.RunActionError, run_services.RunCreationError) as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        return Response(WorkflowRunSerializer(new_run).data, status=status.HTTP_201_CREATED)


class ApprovalViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = ApprovalSerializer
    permission_classes = [
        ScopedOrgPermission(
            read_perm=Perm.VIEW_WORKFLOWS, write_perm=Perm.APPROVE_RUNS, write_scope="approvals:write"
        )
    ]

    def get_queryset(self):
        qs = ApprovalRequest.objects.filter(organization=_org(self.request)).select_related(
            "run", "run__template", "requested_by", "decided_by"
        )
        approval_status = self.request.query_params.get("status")
        if approval_status:
            qs = qs.filter(status=approval_status)
        return qs

    @action(detail=True, methods=["post"])
    def decide(self, request, pk=None):
        approval = self.get_object()
        serializer = DecideApprovalSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            approval_services.decide_approval(
                approval,
                _actor(request),
                approved=data["action"] == "approve",
                reason=data.get("reason", ""),
                request_changes=data["action"] == "request_changes",
            )
        except approval_services.ApprovalError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        approval.refresh_from_db()
        return Response(ApprovalSerializer(approval).data)


class HealthView(APIView):
    """Platform + provider health (read scope / any org member)."""

    permission_classes = [
        ScopedOrgPermission(
            read_perm=Perm.VIEW_DASHBOARD, write_perm=Perm.MANAGE_ORG, write_scope="read"
        )
    ]

    def get(self, request):
        summary = health_summary(include_workers=True)
        summary["providers"] = [provider_health(key) for key in all_adapters()]
        summary["status"] = "ok" if summary["db_ok"] and summary["redis_ok"] else "degraded"
        return Response(summary)
