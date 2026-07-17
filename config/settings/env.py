"""Tiny typed environment-variable helpers (no extra dependency needed)."""
import os

# Fallback values used when .env still holds the placeholders from .env.example,
# so a fresh clone runs immediately. They are published in this repository and
# are therefore PUBLIC — config.settings.prod refuses to boot with any of them,
# which is what keeps the convenience of a one-command demo from becoming a
# production footgun.
#
# EXAMPLE_FIELD_ENCRYPTION_KEY base64-decodes to the literal ASCII string
# "example-key-do-not-use-in-prod!!".
EXAMPLE_FIELD_ENCRYPTION_KEY = "ZXhhbXBsZS1rZXktZG8tbm90LXVzZS1pbi1wcm9kISE="
EXAMPLE_SECRET_KEY = "example-secret-key-do-not-use-in-production"

PLACEHOLDER_VALUES = frozenset(
    {
        "",
        "change-me",
        "replace-me",
        "replace-with-a-secure-secret",
        "replace-with-a-generated-fernet-key",
        EXAMPLE_SECRET_KEY,
        EXAMPLE_FIELD_ENCRYPTION_KEY,
    }
)


def is_placeholder(value: str) -> bool:
    """True when *value* is unset or one of the published example values."""
    return (value or "").strip() in PLACEHOLDER_VALUES


def env_str(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def env_int(name: str, default: int = 0) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


def env_list(name: str, default: list[str] | None = None) -> list[str]:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default or []
    return [item.strip() for item in raw.split(",") if item.strip()]
