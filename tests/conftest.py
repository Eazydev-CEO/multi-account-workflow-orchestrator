"""Shared fixtures: an org with one user per role, accounts, workflows, and a
clean Redis (fakeredis) between tests."""
import pytest
from django.test import Client

from apps.accounts.models import User
from apps.connected.models import ConnectedAccount
from apps.core.rbac import Role
from apps.orgs.models import Membership, Organization
from apps.workflows.models import TriggerType, WorkflowTemplate
from apps.workflows.services import publish_workflow

PASSWORD = "Str0ng-Passw0rd-For-Tests!"


@pytest.fixture(autouse=True)
def _clean_redis():
    from apps.core.redis import get_redis

    get_redis().flushall()
    yield
    get_redis().flushall()


class OrgContext:
    def __init__(self, org, users):
        self.org = org
        self.users = users

    def __getattr__(self, item):
        if item in self.users:
            return self.users[item]
        raise AttributeError(item)

    def client_for(self, role: str) -> Client:
        client = Client()
        assert client.login(username=self.users[role].email, password=PASSWORD)
        return client


def make_org(name="Test Org", roles=(Role.OWNER, Role.ADMIN, Role.OPERATOR, Role.VIEWER)):
    org = Organization.objects.create(name=name)
    users = {}
    safe = name.lower().replace(" ", "-")
    for role in roles:
        user = User.objects.create_user(
            email=f"{role}@{safe}.test", password=PASSWORD,
            display_name=role.title(), email_verified=True,
        )
        Membership.objects.create(organization=org, user=user, role=role)
        users[role] = user
    return OrgContext(org, users)


@pytest.fixture
def org_ctx(db):
    return make_org()


@pytest.fixture
def other_org(db):
    return make_org(name="Other Org")


def make_account(org, *, name="Acct", external_id=None, status="active", token="tok-123456789",
                 tags=None):
    account = ConnectedAccount(
        organization=org,
        name=name,
        provider="demo",
        external_id=external_id or f"{name.lower()}-{ConnectedAccount.objects.count() + 1}",
        status=status,
        tags=tags or [],
    )
    account.set_credentials({"api_token": token})
    account.save()
    return account


@pytest.fixture
def account(org_ctx):
    return make_account(org_ctx.org, name="Primary")


DEFAULT_STEPS = [
    {"id": "s1", "name": "Do work", "type": "provider_action",
     "config": {"action": "noop", "simulate": {"latency_ms": 1}}},
]


def make_workflow(org, user, *, steps=None, publish=True, **overrides):
    fields = dict(
        organization=org,
        name=f"WF {WorkflowTemplate.objects.count() + 1}",
        provider="demo",
        trigger_type=TriggerType.MANUAL,
        max_retries=3,
        backoff_base_seconds=0.01,
        backoff_max_seconds=0.1,
        per_account_concurrency=1,
        global_concurrency=10,
        jitter_seconds=0,
        created_by=user,
        draft_definition={"steps": steps or DEFAULT_STEPS},
    )
    fields.update(overrides)
    template = WorkflowTemplate.objects.create(**fields)
    if publish:
        publish_workflow(template, user)
        template.refresh_from_db()
    return template


@pytest.fixture
def workflow(org_ctx):
    return make_workflow(org_ctx.org, org_ctx.users[Role.ADMIN])
