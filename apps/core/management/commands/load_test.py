"""Local load test using the Demo Provider and the real AsyncIO engine.

    python manage.py load_test                       # 1,000 accounts, 10,000 jobs
    python manage.py load_test --accounts 200 --jobs 1000 --concurrency 100

What it does:
1. Seeds a dedicated 'Load Test Org' with N demo accounts.
2. Publishes a 1-provider-step workflow and creates jobs/accounts runs until
   --jobs jobs exist (multiple runs; (run, account) stays unique).
3. Drives every job through apps.runs.engine.execute_jobs_batch — the same
   coroutine production workers run — at the requested concurrency.
4. Verifies NO duplicate side effects executed (Demo Provider idempotency
   ledger + unique idempotency keys + step-attempt audit).
5. Reports throughput, failures, retries, requeues, and queue depth.

Use PostgreSQL + real Redis (docker compose up -d db redis) for meaningful
numbers; SQLite serialises writers and will be much slower.
"""
import asyncio
import time
from concurrent.futures import ThreadPoolExecutor

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count, Sum
from django.test import override_settings

from apps.accounts.models import User
from apps.connected.models import ConnectedAccount
from apps.core.rbac import Role
from apps.core.redis import get_redis
from apps.orgs.models import Membership, Organization
from apps.providers.demo import DemoProvider
from apps.runs.models import AccountJob, JobStatus, StepExecution, WorkflowRun
from apps.runs.services import create_run
from apps.workflows.models import TriggerType, WorkflowTemplate
from apps.workflows.services import publish_workflow

ORG_SLUG = "load-test-org"


class Command(BaseCommand):
    help = "Load-test the engine with the Demo Provider (safe, local-only)."

    def add_arguments(self, parser):
        parser.add_argument("--accounts", type=int, default=1000)
        parser.add_argument("--jobs", type=int, default=10000)
        parser.add_argument("--concurrency", type=int, default=200)
        parser.add_argument("--latency-ms", type=int, nargs=2, default=[1, 5],
                            metavar=("MIN", "MAX"))
        parser.add_argument("--fail-rate", type=float, default=0.0,
                            help="Random transient failure rate injected per provider call.")
        parser.add_argument("--keep", action="store_true",
                            help="Keep the load-test org and data afterwards.")

    def handle(self, *args, **options):
        n_accounts = options["accounts"]
        n_jobs = options["jobs"]
        concurrency = options["concurrency"]
        if n_accounts < 1 or n_jobs < 1:
            raise CommandError("--accounts and --jobs must be positive")
        try:
            get_redis().ping()
        except Exception as exc:
            raise CommandError(f"Redis unavailable ({exc}). Start it: docker compose up -d redis") from exc

        jobs_per_account = (n_jobs + n_accounts - 1) // n_accounts
        self.stdout.write(
            f"Load test: {n_accounts} accounts x {jobs_per_account} run(s) "
            f"~= {n_jobs} jobs @ concurrency {concurrency}"
        )

        # ------------------------------------------------------------ setup
        self._cleanup()
        DemoProvider.reset_side_effects()

        org = Organization.objects.create(
            name="Load Test Org", slug=ORG_SLUG, max_concurrent_jobs=concurrency
        )
        user, _ = User.objects.get_or_create(
            email="loadtest@local.test",
            defaults={"display_name": "Load Tester", "email_verified": True},
        )
        Membership.objects.get_or_create(organization=org, user=user, defaults={"role": Role.OWNER})

        self.stdout.write("Seeding accounts…")
        accounts = [
            ConnectedAccount(
                organization=org,
                name=f"LT Account {index:05d}",
                provider="demo",
                external_id=f"lt-{index:05d}",
                capabilities=DemoProvider.CAPABILITIES,
                created_by=user,
            )
            for index in range(n_accounts)
        ]
        for index, account in enumerate(accounts):
            account.set_credentials({"api_token": f"lt-token-{index:05d}"})
        ConnectedAccount.objects.bulk_create(accounts, batch_size=500)
        accounts = list(ConnectedAccount.objects.filter(organization=org))

        template = WorkflowTemplate.objects.create(
            organization=org, name="Load Test Workflow", created_by=user,
            provider="demo", trigger_type=TriggerType.MANUAL,
            max_retries=3, backoff_base_seconds=0.05, backoff_max_seconds=1.0,
            per_account_concurrency=max(1, min(10, jobs_per_account)),
            global_concurrency=concurrency,
            jitter_seconds=0,
            draft_definition={
                "steps": [
                    {"id": "s1", "name": "Load op", "type": "provider_action",
                     "config": {"action": "noop",
                                "simulate": {"latency_ms": options["latency_ms"],
                                             "fail_rate": options["fail_rate"]}}},
                ]
            },
        )
        publish_workflow(template, user)

        self.stdout.write("Creating runs and jobs…")
        job_ids: list[int] = []
        created_jobs = 0
        wave = 0
        while created_jobs < n_jobs:
            wave += 1
            remaining = n_jobs - created_jobs
            targets = accounts if remaining >= len(accounts) else accounts[:remaining]
            run = create_run(
                template=template, organization=org, accounts=targets,
                user=user, trigger="manual", idempotency_key=f"loadtest-w{wave}-{int(time.time())}",
            )
            ids = list(run.jobs.values_list("id", flat=True))
            job_ids.extend(ids)
            created_jobs += len(ids)
        self.stdout.write(f"  {created_jobs} jobs across {wave} run(s).")

        # ------------------------------------------------------------ execute
        from apps.runs import engine

        async def drive():
            loop = asyncio.get_running_loop()
            loop.set_default_executor(ThreadPoolExecutor(max_workers=min(64, concurrency)))
            return await engine.execute_jobs_batch(job_ids, concurrency=concurrency)

        queue_depth_before = self._queue_depth()
        self.stdout.write("Executing through the async engine…")
        started = time.monotonic()
        with override_settings(
            MAX_CONCURRENCY_PER_ORG=concurrency,
            MAX_CONCURRENCY_PER_PROVIDER=max(concurrency, 200),
        ):
            stats = asyncio.run(drive())
        elapsed = time.monotonic() - started

        # ------------------------------------------------------------- verify
        duplicates = DemoProvider.duplicate_side_effects()
        side_effects = DemoProvider.total_side_effects()
        job_rows = AccountJob.objects.filter(run__organization=org)
        status_counts = dict(job_rows.values_list("status").annotate(c=Count("id")).order_by())
        step_agg = StepExecution.objects.filter(job__run__organization=org).aggregate(
            executions=Count("id"), attempts=Sum("attempts"),
        )
        retries = (step_agg["attempts"] or 0) - (step_agg["executions"] or 0)
        completed = status_counts.get(JobStatus.COMPLETED, 0)
        failed = status_counts.get(JobStatus.FAILED, 0)
        distinct_keys = job_rows.values("idempotency_key").distinct().count()

        report = [
            "",
            "================ LOAD TEST REPORT ================",
            f" jobs created            {created_jobs}",
            f" jobs completed          {completed}",
            f" jobs failed             {failed}",
            f" other job states        {created_jobs - completed - failed}",
            f" wall time               {elapsed:.1f}s",
            f" throughput              {completed / elapsed if elapsed else 0:.1f} jobs/s",
            f" provider side effects   {side_effects}",
            " duplicate side effects  "
            f"{len(duplicates)}  "
            f"{'OK - none' if not duplicates else 'DUPLICATES: ' + str(list(duplicates.items())[:5])}",
            f" unique idempotency keys {distinct_keys} (of {created_jobs} jobs)",
            f" step retries            {retries}",
            f" engine requeues         {stats.get('requeues', 0)}",
            f" queue depth (redis)     before={queue_depth_before} after={self._queue_depth()}",
            "==================================================",
        ]
        self.stdout.write("\n".join(report))

        problems = []
        if duplicates:
            problems.append(f"{len(duplicates)} idempotency keys executed more than once")
        if distinct_keys != created_jobs:
            problems.append("idempotency keys are not unique across jobs")
        if completed + failed != created_jobs:
            problems.append("some jobs did not reach a terminal state")
        if options["fail_rate"] == 0 and failed:
            problems.append(f"{failed} jobs failed with no injected failures")

        if not options["keep"]:
            self.stdout.write("Cleaning up load-test data…")
            self._cleanup()
            DemoProvider.reset_side_effects()

        if problems:
            raise CommandError("Load test FAILED: " + "; ".join(problems))
        self.stdout.write(self.style.SUCCESS("Load test passed: no duplicate executions detected."))

    # ------------------------------------------------------------------ utils
    def _cleanup(self):
        org = Organization.objects.filter(slug=ORG_SLUG).first()
        if org:
            # Runs protect their version FK; delete runs first, then the org.
            WorkflowRun.objects.filter(organization=org).delete()
            org.delete()

    @staticmethod
    def _queue_depth() -> int:
        try:
            client = get_redis()
            return sum(int(client.llen(queue) or 0) for queue in ("default", "jobs", "webhooks"))
        except Exception:
            return -1
