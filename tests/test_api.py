"""REST API: key auth, scopes, org binding, run control, redaction."""
import json

import pytest
from django.test import Client
from django.utils import timezone

from apps.core.rbac import Role
from apps.integrations.models import ApiKey
from tests.conftest import make_account, make_workflow

pytestmark = pytest.mark.django_db


def issue_key(org, scopes, user=None):
    api_key, full_key = ApiKey.issue(
        organization=org, name="test-key", scopes=scopes, created_by=user
    )
    return api_key, full_key


def api_client(full_key) -> Client:
    return Client(HTTP_AUTHORIZATION=f"Api-Key {full_key}")


def test_api_key_authenticates_and_binds_org(org_ctx, account):
    _, full_key = issue_key(org_ctx.org, ["read"])
    response = api_client(full_key).get("/api/v1/accounts/")
    assert response.status_code == 200
    names = [row["name"] for row in response.json()["results"]]
    assert account.name in names


def test_invalid_or_revoked_key_rejected(org_ctx):
    api_key, full_key = issue_key(org_ctx.org, ["read"])
    assert api_client(full_key + "x").get("/api/v1/accounts/").status_code == 401
    assert api_client("mao_bad_format").get("/api/v1/accounts/").status_code == 401

    api_key.revoked_at = timezone.now()
    api_key.save()
    assert api_client(full_key).get("/api/v1/accounts/").status_code == 401


def test_key_is_stored_hashed(org_ctx):
    api_key, full_key = issue_key(org_ctx.org, ["read"])
    assert full_key not in api_key.key_hash
    assert api_key.key_hash == ApiKey.hash_secret(full_key)
    assert len(api_key.key_hash) == 64  # sha256 hex


def test_scope_enforcement(org_ctx):
    _, read_key = issue_key(org_ctx.org, ["read"])
    client = api_client(read_key)
    response = client.post(
        "/api/v1/accounts/",
        data=json.dumps({"name": "New", "provider": "demo", "external_id": "x-1"}),
        content_type="application/json",
    )
    assert response.status_code == 403

    _, write_key = issue_key(org_ctx.org, ["read", "accounts:write"])
    response = api_client(write_key).post(
        "/api/v1/accounts/",
        data=json.dumps({"name": "New", "provider": "demo", "external_id": "x-1",
                         "api_token": "tok-abc123"}),
        content_type="application/json",
    )
    assert response.status_code == 201
    body = response.json()
    assert "api_token" not in body
    assert body["credential_hint"].startswith("****")


def test_cross_org_isolation_via_api(org_ctx, other_org):
    foreign_account = make_account(other_org.org, name="Foreign")
    _, full_key = issue_key(org_ctx.org, ["read", "accounts:write"])
    client = api_client(full_key)
    assert client.get(f"/api/v1/accounts/{foreign_account.pk}/").status_code == 404
    assert client.delete(f"/api/v1/accounts/{foreign_account.pk}/").status_code == 404
    listed = client.get("/api/v1/accounts/").json()["results"]
    assert all(row["name"] != "Foreign" for row in listed)


def test_start_and_control_run_via_api(org_ctx, workflow, account):
    _, full_key = issue_key(org_ctx.org, ["read", "runs:write"])
    client = api_client(full_key)
    response = client.post(
        "/api/v1/runs/",
        data=json.dumps({"workflow_id": workflow.pk, "account_ids": [account.pk],
                         "idempotency_key": "api-run-1"}),
        content_type="application/json",
    )
    assert response.status_code == 201, response.content
    run_id = response.json()["id"]

    # duplicate idempotency key → 400
    response = client.post(
        "/api/v1/runs/",
        data=json.dumps({"workflow_id": workflow.pk, "account_ids": [account.pk],
                         "idempotency_key": "api-run-1"}),
        content_type="application/json",
    )
    assert response.status_code == 400

    jobs = client.get(f"/api/v1/runs/{run_id}/jobs/").json()
    rows = jobs["results"] if isinstance(jobs, dict) and "results" in jobs else jobs
    assert len(rows) == 1

    # clone works and produces a fresh run
    response = client.post(f"/api/v1/runs/{run_id}/clone/")
    assert response.status_code == 201


def test_session_user_role_enforcement_on_api(org_ctx, workflow, account):
    viewer = org_ctx.client_for(Role.VIEWER)
    assert viewer.get("/api/v1/workflows/").status_code == 200
    response = viewer.post(
        "/api/v1/runs/",
        data=json.dumps({"workflow_id": workflow.pk, "account_ids": [account.pk]}),
        content_type="application/json",
    )
    assert response.status_code == 403

    operator = org_ctx.client_for(Role.OPERATOR)
    response = operator.post(
        "/api/v1/runs/",
        data=json.dumps({"workflow_id": workflow.pk, "account_ids": [account.pk]}),
        content_type="application/json",
    )
    assert response.status_code == 201


def test_approval_decide_via_api_requires_scope(org_ctx, account):
    gated = make_workflow(org_ctx.org, org_ctx.admin, requires_approval=True)
    from apps.runs.services import create_run

    run = create_run(template=gated, organization=org_ctx.org, accounts=[account],
                     user=org_ctx.operator, membership_role=Role.OPERATOR)
    approval = run.approvals.get()

    _, read_key = issue_key(org_ctx.org, ["read"])
    response = api_client(read_key).post(
        f"/api/v1/approvals/{approval.pk}/decide/",
        data=json.dumps({"action": "approve"}), content_type="application/json",
    )
    assert response.status_code == 403

    _, decide_key = issue_key(org_ctx.org, ["read", "approvals:write"])
    response = api_client(decide_key).post(
        f"/api/v1/approvals/{approval.pk}/decide/",
        data=json.dumps({"action": "approve"}), content_type="application/json",
    )
    assert response.status_code == 200
    assert response.json()["status"] == "approved"


def test_health_endpoint(org_ctx):
    _, full_key = issue_key(org_ctx.org, ["read"])
    response = api_client(full_key).get("/api/v1/health/")
    assert response.status_code == 200
    body = response.json()
    assert body["db_ok"] is True
    assert body["redis_ok"] is True
    assert any(p["provider"] == "demo" for p in body["providers"])


def test_api_key_rate_limit(org_ctx, settings):
    from freezegun import freeze_time

    settings.API_AUTH_RATE_LIMIT_PER_MINUTE = 3
    _, full_key = issue_key(org_ctx.org, ["read"])
    client = api_client(full_key)
    # Freeze the clock so all requests share one fixed-window bucket — without
    # this, slow environments can straddle a 60s boundary and reset the count.
    with freeze_time("2026-07-05 12:00:10"):
        for _ in range(3):
            assert client.get("/api/v1/health/").status_code == 200
        assert client.get("/api/v1/health/").status_code == 429


def test_unauthenticated_api_rejected(org_ctx):
    assert Client().get("/api/v1/accounts/").status_code in (401, 403)
