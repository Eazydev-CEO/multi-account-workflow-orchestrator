"""Token encryption at rest + redaction guarantees."""
import pytest
from django.db import connection

from apps.core.encryption import decrypt_value, encrypt_value
from apps.core.redaction import mask_identifier, redact
from tests.conftest import make_account

pytestmark = pytest.mark.django_db


def test_encrypt_decrypt_roundtrip():
    ciphertext = encrypt_value("super-secret-token")
    assert ciphertext.startswith("enc:v1:")
    assert "super-secret-token" not in ciphertext
    assert decrypt_value(ciphertext) == "super-secret-token"


def test_credentials_encrypted_at_rest(org_ctx):
    account = make_account(org_ctx.org, token="raw-token-abcdef-123456")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT credentials FROM connected_connectedaccount WHERE id = %s", [account.pk]
        )
        stored = cursor.fetchone()[0]
    assert stored.startswith("enc:v1:")
    assert "raw-token" not in stored
    # Python side sees plaintext again
    account.refresh_from_db()
    assert account.get_credentials()["api_token"] == "raw-token-abcdef-123456"


def test_credential_hint_masks_token(org_ctx):
    account = make_account(org_ctx.org, token="raw-token-abcdef-7890")
    assert account.credential_hint == "****7890"
    assert "raw-token" not in account.credential_hint


def test_redact_masks_sensitive_keys_and_tokenlike_values():
    payload = {
        "api_token": "abc123",
        "nested": {"refresh_token": "xyz", "note": "fine"},
        "items": [{"password": "p"}, "plain"],
        "authorization": "Bearer abcdef",
        "long_opaque": "A" * 45,
        "safe": "hello",
    }
    cleaned = redact(payload)
    assert cleaned["api_token"] == "[REDACTED]"
    assert cleaned["nested"]["refresh_token"] == "[REDACTED]"
    assert cleaned["nested"]["note"] == "fine"
    assert cleaned["items"][0]["password"] == "[REDACTED]"
    assert cleaned["authorization"] == "[REDACTED]"
    assert cleaned["long_opaque"] == "[REDACTED]"
    assert cleaned["safe"] == "hello"


def test_audit_metadata_is_redacted(org_ctx):
    from apps.audits.services import record_audit

    entry = record_audit(
        actor=org_ctx.owner, organization=org_ctx.org, action="test.secret",
        metadata={"api_key": "should-hide", "count": 3},
    )
    assert entry.metadata["api_key"] == "[REDACTED]"
    assert entry.metadata["count"] == 3


def test_mask_identifier():
    assert mask_identifier("1234567890") == "****7890"
    assert mask_identifier("ab") == "**"
    assert mask_identifier("") == ""
