"""Seed a demo organization with fictional, public-safe data.

    python manage.py seed_demo [--flush]

Everything created here is invented for demonstration: the organization,
people, connected accounts, credentials and history are not real and refer to
no real customer or provider. Emails use the reserved example.com domain.
Never run this against a production database.
"""
import random
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.approvals.models import ApprovalKind, ApprovalRequest, ApprovalStatus
from apps.audits.services import record_audit
from apps.connected.models import AccountGroup, AccountHealth, AccountStatus, ConnectedAccount
from apps.core.rbac import Role
from apps.egress.models import EgressHealth, EgressProfile, RouteType
from apps.integrations.models import ApiKey, WebhookEndpoint
from apps.notifications.models import Notification, NotificationEvent
from apps.orgs.models import Membership, Organization
from apps.runs.models import AccountJob, JobStatus, RunStatus, StepExecution, StepStatus, WorkflowRun
from apps.schedules.models import Schedule, ScheduleKind
from apps.workflows.models import TriggerType, WorkflowStatus, WorkflowTemplate
from apps.workflows.services import publish_workflow

ORG_NAME = "Northstar Operations"
ORG_SLUG = "northstar-operations"
EMAIL_DOMAIN = "northstar.example.com"  # example.com is reserved for documentation

DEMO_USERS = [
    (Role.OWNER, f"owner@{EMAIL_DOMAIN}", "Demo Owner"),
    (Role.ADMIN, f"admin@{EMAIL_DOMAIN}", "Operations Admin"),
    (Role.OPERATOR, f"operator@{EMAIL_DOMAIN}", "Workflow Operator"),
    (Role.VIEWER, f"viewer@{EMAIL_DOMAIN}", "Read-Only Analyst"),
]

# (account family, tags) — purely fictional service names.
ACCOUNT_FAMILIES = [
    ("Retail API Account", ["retail", "priority"]),
    ("Customer Support Account", ["support"]),
    ("Sandbox Integration", ["sandbox"]),
    ("Logistics API Account", ["logistics", "priority"]),
    ("Billing Integration", ["billing"]),
    ("Marketing API Account", ["marketing"]),
    ("Inventory Service", ["inventory", "priority"]),
]


class Command(BaseCommand):
    help = "Seed a demo organization with fictional data (safe to re-run with --flush)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--flush", action="store_true", help="Delete a previously seeded demo org first."
        )

    @transaction.atomic
    def handle(self, *args, **options):
        password = settings.DEMO_SEED_PASSWORD
        existing = Organization.objects.filter(slug=ORG_SLUG).first()
        if existing:
            if not options["flush"]:
                self.stdout.write(
                    self.style.WARNING(
                        "Demo organization already exists. Re-run with --flush to rebuild it."
                    )
                )
                return
            WorkflowRun.objects.filter(organization=existing).delete()
            existing.delete()
            User.objects.filter(email__endswith=f"@{EMAIL_DOMAIN}").delete()

        org = Organization.objects.create(name=ORG_NAME, slug=ORG_SLUG, max_concurrent_jobs=60)

        users = {}
        for role, email, display_name in DEMO_USERS:
            user = User.objects.create_user(
                email=email,
                password=password,
                display_name=display_name,
                email_verified=True,
                email_verified_at=timezone.now(),
            )
            Membership.objects.create(organization=org, user=user, role=role)
            users[role] = user
        owner, admin, operator = users[Role.OWNER], users[Role.ADMIN], users[Role.OPERATOR]

        # ------------------------------------------------------------ accounts
        accounts = []
        for index in range(28):
            family, tags = ACCOUNT_FAMILIES[index % len(ACCOUNT_FAMILIES)]
            number = index + 1
            status_roll = index % 10
            if status_roll < 7:
                status, health = AccountStatus.ACTIVE, AccountHealth.HEALTHY
            elif status_roll == 7:
                status, health = AccountStatus.PAUSED, AccountHealth.HEALTHY
            elif status_roll == 8:
                status, health = AccountStatus.NEEDS_ATTENTION, AccountHealth.DEGRADED
            else:
                status, health = AccountStatus.DISCONNECTED, AccountHealth.UNKNOWN

            account = ConnectedAccount(
                organization=org,
                name=f"{family} {number:02d}",
                provider="demo",
                external_id=f"northstar-{number:03d}",
                status=status,
                health=health,
                capabilities=["send_message", "fetch_metrics", "update_profile", "list_items", "noop"],
                tags=list(tags),
                created_by=admin,
                last_synced_at=(
                    timezone.now() - timedelta(hours=random.randint(1, 72))
                    if status == AccountStatus.ACTIVE
                    else None
                ),
                notes=f"Demonstration account for the {family.lower()} integration.",
            )
            # Placeholder credentials for the built-in demo provider — not a real secret.
            account.set_credentials({"api_token": f"demo-token-{number:03d}"})
            account.save()
            accounts.append(account)
        active_accounts = [a for a in accounts if a.status == AccountStatus.ACTIVE]

        # -------------------------------------------------------------- groups
        priority = AccountGroup.objects.create(
            organization=org,
            name="Priority Customers",
            created_by=admin,
            description="Active accounts tagged priority (membership resolves at run time).",
            is_dynamic=True,
            filters={"tags": ["priority"], "status": ["active"]},
        )
        AccountGroup.objects.create(
            organization=org,
            name="Retail Accounts",
            created_by=admin,
            description="Every connected account in the retail programme.",
            is_dynamic=True,
            filters={"tags": ["retail"]},
        )
        sandbox = AccountGroup.objects.create(
            organization=org,
            name="Sandbox Accounts",
            created_by=admin,
            description="Static list used for rehearsing workflow changes.",
        )
        sandbox.accounts.set([a for a in accounts if "sandbox" in a.tags])
        AccountGroup.objects.create(
            organization=org,
            name="Paused Accounts",
            created_by=admin,
            description="Accounts currently paused by an operator.",
            is_dynamic=True,
            filters={"status": ["paused"]},
        )

        # -------------------------------------------------------------- egress
        EgressProfile.objects.create(
            organization=org,
            name="Primary Company Gateway",
            region="eu-west-1",
            route_type=RouteType.COMPANY_GATEWAY,
            health_status=EgressHealth.HEALTHY,
            assigned_providers=["demo"],
            last_checked_at=timezone.now(),
            last_check_detail="HTTP 200",
            notes="Approved corporate gateway with a static, provider-allow-listed address.",
        )
        EgressProfile.objects.create(
            organization=org,
            name="Secondary Cloud NAT",
            region="us-east-1",
            route_type=RouteType.CLOUD_NAT,
            health_status=EgressHealth.UNKNOWN,
            assigned_providers=[],
            notes="Stand-by route, not currently assigned to a provider.",
        )

        # ------------------------------------------------------------ workflows
        health_check = WorkflowTemplate.objects.create(
            organization=org,
            name="Daily Account Health Check",
            created_by=admin,
            description="Fetches account metrics each morning and records a health summary.",
            provider="demo",
            trigger_type=TriggerType.SCHEDULED,
            per_account_concurrency=1,
            global_concurrency=12,
            jitter_seconds=120,
            draft_definition={
                "variables": {"window": "24h"},
                "steps": [
                    {
                        "id": "s1",
                        "name": "Fetch account metrics",
                        "type": "provider_action",
                        "config": {
                            "action": "fetch_metrics",
                            "params": {"window": "{{var.window}}"},
                            "simulate": {"latency_ms": [5, 30]},
                        },
                    },
                    {
                        "id": "s2",
                        "name": "Record health summary",
                        "type": "transform",
                        "config": {"set": {"checked": True, "window": "{{var.window}}"}},
                    },
                    {"id": "s3", "name": "Complete", "type": "mark", "config": {"result": "success"}},
                ],
            },
        )
        publish_workflow(health_check, admin)

        data_sync = WorkflowTemplate.objects.create(
            organization=org,
            name="Customer Data Synchronization",
            created_by=admin,
            description="Synchronizes customer records when an upstream system reports a change.",
            provider="demo",
            trigger_type=TriggerType.WEBHOOK,
            per_account_concurrency=1,
            global_concurrency=10,
            jitter_seconds=0,
            draft_definition={
                "variables": {"scope": "incremental"},
                "steps": [
                    {
                        "id": "s1",
                        "name": "Pull remote records",
                        "type": "provider_action",
                        "config": {
                            "action": "list_items",
                            "params": {"scope": "{{var.scope}}"},
                            "simulate": {"latency_ms": [8, 40]},
                        },
                    },
                    {
                        "id": "s2",
                        "name": "Apply record updates",
                        "type": "provider_action",
                        "config": {
                            "action": "update_profile",
                            "params": {"source": "{{account.name}}"},
                            "simulate": {"latency_ms": [8, 40]},
                        },
                    },
                    {"id": "s3", "name": "Complete", "type": "mark", "config": {"result": "success"}},
                ],
            },
        )
        publish_workflow(data_sync, admin)

        inventory = WorkflowTemplate.objects.create(
            organization=org,
            name="Scheduled Inventory Update",
            created_by=admin,
            description="Pushes nightly inventory levels to each connected storefront account.",
            provider="demo",
            trigger_type=TriggerType.SCHEDULED,
            per_account_concurrency=1,
            global_concurrency=8,
            jitter_seconds=300,
            draft_definition={
                "variables": {"batch": "nightly"},
                "steps": [
                    {
                        "id": "s1",
                        "name": "Send inventory levels",
                        "type": "provider_action",
                        "config": {
                            "action": "update_profile",
                            "params": {"batch": "{{var.batch}}"},
                            "simulate": {"latency_ms": [10, 50]},
                        },
                    },
                    {
                        "id": "s2",
                        "name": "Settle before verification",
                        "type": "delay",
                        "config": {"seconds": 5},
                    },
                    {
                        "id": "s3",
                        "name": "Verify applied levels",
                        "type": "provider_action",
                        "config": {"action": "fetch_metrics", "simulate": {"latency_ms": [5, 20]}},
                    },
                ],
            },
        )
        publish_workflow(inventory, admin)

        report_export = WorkflowTemplate.objects.create(
            organization=org,
            name="Approval-Based Report Export",
            created_by=admin,
            description="Exports a customer-facing report; an Admin or Owner must approve first.",
            provider="demo",
            trigger_type=TriggerType.MANUAL,
            requires_approval=True,
            per_account_concurrency=1,
            global_concurrency=6,
            jitter_seconds=180,
            draft_definition={
                "variables": {"report": "Quarterly account summary"},
                "steps": [
                    {
                        "id": "s1",
                        "name": "Compliance checkpoint",
                        "type": "approval",
                        "config": {"message": "Confirm this report may be shared with the account."},
                    },
                    {
                        "id": "s2",
                        "name": "Export report",
                        "type": "provider_action",
                        "config": {
                            "action": "send_message",
                            "params": {"report": "{{var.report}}", "account": "{{account.name}}"},
                            "simulate": {"latency_ms": [10, 60]},
                        },
                    },
                    {
                        "id": "s3",
                        "name": "Notify requester",
                        "type": "notification",
                        "config": {"title": "Report exported for {{account.name}}", "level": "success"},
                    },
                ],
            },
        )
        publish_workflow(report_export, admin)

        WorkflowTemplate.objects.create(
            organization=org,
            name="Regional Rollout Sweep",
            created_by=operator,
            description="Draft: revalidate accounts flagged as needing attention before a rollout.",
            provider="demo",
            trigger_type=TriggerType.MANUAL,
            status=WorkflowStatus.DRAFT,
            draft_definition={
                "steps": [
                    {"id": "s1", "name": "Probe account status", "type": "provider_action",
                     "config": {"action": "noop"}},
                ]
            },
        )

        # ------------------------------------------------------------ schedules
        for schedule in [
            Schedule(
                organization=org,
                template=health_check,
                name="Health check — priority customers",
                kind=ScheduleKind.CRON,
                cron_expr="0 7 * * *",
                timezone_name="UTC",
                target_group=priority,
                created_by=admin,
            ),
            Schedule(
                organization=org,
                template=health_check,
                name="Health check — every six hours",
                kind=ScheduleKind.INTERVAL,
                every_seconds=6 * 3600,
                target_group=priority,
                jitter_override_seconds=60,
                created_by=admin,
            ),
            Schedule(
                organization=org,
                template=inventory,
                name="Nightly inventory update",
                kind=ScheduleKind.CRON,
                cron_expr="30 2 * * *",
                timezone_name="UTC",
                target_group=priority,
                created_by=operator,
            ),
        ]:
            schedule.next_run_at = schedule.compute_next_run()
            schedule.save()

        # ------------------------------------------- historical runs (14 days)
        run_count = 0
        rotation = [health_check, data_sync, inventory]
        for day_offset in range(14, 0, -1):
            for slot in range(random.randint(2, 4)):
                run_count += 1
                template = rotation[(day_offset + slot) % len(rotation)]
                created = timezone.now() - timedelta(days=day_offset, hours=random.randint(0, 20))
                targets = random.sample(
                    active_accounts, k=min(len(active_accounts), random.randint(3, 9))
                )
                fail_some = random.random() < 0.22
                run = WorkflowRun.objects.create(
                    organization=org,
                    template=template,
                    version=template.current_version,
                    trigger=random.choice(["manual", "scheduled", "scheduled"]),
                    status=RunStatus.FAILED if fail_some else RunStatus.COMPLETED,
                    initiated_by=random.choice([admin, operator, None]),
                    total_jobs=len(targets),
                    jitter_seconds=template.jitter_seconds,
                    egress_profile=org.egress_profiles.first(),
                    started_at=created + timedelta(seconds=5),
                    finished_at=created + timedelta(minutes=random.randint(1, 6)),
                )
                steps = template.current_version.steps
                completed = failed = 0
                for account in targets:
                    job_failed = fail_some and random.random() < 0.4
                    job = AccountJob.objects.create(
                        run=run,
                        organization=org,
                        account=account,
                        status=JobStatus.FAILED if job_failed else JobStatus.COMPLETED,
                        current_step_index=len(steps),
                        idempotency_key=f"{run.idempotency_key}:{account.id}",
                        started_at=run.started_at,
                        finished_at=run.finished_at,
                        error="Provider reported a temporary failure." if job_failed else "",
                        context={"checked": not job_failed},
                    )
                    for step_index, step in enumerate(steps):
                        failed_here = job_failed and step_index == 0
                        StepExecution.objects.create(
                            job=job,
                            step_index=step_index,
                            step_id=step["id"],
                            step_type=step["type"],
                            name=step.get("name", ""),
                            status=StepStatus.FAILED if failed_here else StepStatus.COMPLETED,
                            attempts=4 if failed_here else 1,
                            duration_ms=random.randint(6, 90),
                            idempotency_key=f"{job.idempotency_key}:{step['id']}",
                            output={} if failed_here else {"ok": True},
                            error="Provider reported a temporary failure." if failed_here else "",
                            started_at=run.started_at,
                            finished_at=run.finished_at,
                        )
                        if failed_here:
                            break
                    if job_failed:
                        failed += 1
                    else:
                        completed += 1
                WorkflowRun.objects.filter(pk=run.pk).update(
                    completed_jobs=completed,
                    failed_jobs=failed,
                    error=f"{failed} job(s) failed." if failed else "",
                    created_at=created,
                )
                run.jobs.update(created_at=created)

        # ------------------------------------------------------------ approvals
        pending_targets = list(priority.resolve_accounts()[:6])
        pending_run = WorkflowRun.objects.create(
            organization=org,
            template=report_export,
            version=report_export.current_version,
            trigger="manual",
            status=RunStatus.WAITING_APPROVAL,
            initiated_by=operator,
            total_jobs=len(pending_targets),
            jitter_seconds=report_export.jitter_seconds,
        )
        for account in pending_targets:
            AccountJob.objects.create(
                run=pending_run,
                organization=org,
                account=account,
                status=JobStatus.WAITING_APPROVAL,
                idempotency_key=f"{pending_run.idempotency_key}:{account.id}",
            )
        ApprovalRequest.objects.create(
            organization=org,
            kind=ApprovalKind.RUN,
            run=pending_run,
            message=(
                f"Approve run of '{report_export.name}' across "
                f"{pending_run.total_jobs} account(s)."
            ),
            requested_by=operator,
        )

        completed_run = WorkflowRun.objects.filter(
            organization=org, status=RunStatus.COMPLETED
        ).first()
        if completed_run:
            ApprovalRequest.objects.create(
                organization=org,
                kind=ApprovalKind.RUN,
                run=completed_run,
                message="Approve weekly report export for priority customers.",
                requested_by=operator,
                status=ApprovalStatus.APPROVED,
                decided_by=admin,
                decided_at=timezone.now() - timedelta(days=2),
                reason="Content reviewed and approved by the operations team.",
            )
        failed_run = WorkflowRun.objects.filter(organization=org, status=RunStatus.FAILED).first()
        if failed_run:
            ApprovalRequest.objects.create(
                organization=org,
                kind=ApprovalKind.RUN,
                run=failed_run,
                message="Approve out-of-hours inventory rollout.",
                requested_by=operator,
                status=ApprovalStatus.REJECTED,
                decided_by=owner,
                decided_at=timezone.now() - timedelta(days=1),
                reason="Deferred until the maintenance window closes.",
            )

        # -------------------------------------------------------- notifications
        for user, event, level, title in [
            (owner, NotificationEvent.APPROVAL_REQUESTED, "warning",
             f"Approval requested — {report_export.name}"),
            (admin, NotificationEvent.RUN_FAILED, "error",
             f"Run failed — {inventory.name}"),
            (operator, NotificationEvent.APPROVAL_DECIDED, "warning",
             "Approval rejected — out-of-hours inventory rollout"),
            (admin, NotificationEvent.ACCOUNT_DISCONNECTED, "warning",
             f"Account disconnected — {accounts[-1].name}"),
        ]:
            Notification.objects.create(
                organization=org,
                user=user,
                event=event,
                level=level,
                title=title,
                body="Demonstration notification generated by the demo seed.",
                link="/runs/",
            )

        # ------------------------------------------------------ API key + hooks
        api_key, full_key = ApiKey.issue(
            organization=org,
            name="demo-integration",
            scopes=["read", "runs:write"],
            created_by=owner,
        )
        endpoint = WebhookEndpoint(
            organization=org,
            name="Operations bridge (example)",
            url="https://ops.example.com/hooks/orchestrator",
            events=["run.completed", "run.failed", "approval.required"],
            is_active=False,  # inactive so the demo never posts anywhere
            created_by=owner,
        )
        endpoint.secret = "example-webhook-signing-secret"
        endpoint.save()

        # ---------------------------------------------------------------- audit
        record_audit(actor=owner, organization=org, action="auth.login", target=owner,
                     ip="198.51.100.10")  # TEST-NET-2, reserved for documentation
        record_audit(actor=admin, organization=org, action="account.connected",
                     target=accounts[0], metadata={"provider": "demo", "validated": True})
        record_audit(actor=owner, organization=org, action="apikey.created", target=api_key,
                     metadata={"scopes": api_key.scopes})

        self.stdout.write(
            self.style.SUCCESS(
                f"\nDemo organization seeded: {ORG_NAME}"
                f"\n  Accounts: {len(accounts)} ({len(active_accounts)} active)"
                f"\n  Workflows: 5 (4 published) - Schedules: 3 - Historical runs: {run_count}"
                "\n\nSign in at http://localhost:8100/auth/login/"
                + "".join(
                    f"\n  {email:<34} {role.title()}" for role, email, _ in DEMO_USERS
                )
                + f"\n  Password for every demo user: {password}"
                f"\n\nDemo API key (shown once): {full_key}\n"
            )
        )
