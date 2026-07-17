"""Redaction helpers so secrets never reach logs, audit records, or API output."""
from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"

# Key names (lowercased, punctuation-insensitive) whose values are always masked.
SENSITIVE_KEY_PATTERN = re.compile(
    r"(secret|token|password|passwd|credential|api[_-]?key|authorization|"
    r"auth[_-]?header|private[_-]?key|refresh[_-]?token|access[_-]?token|cookie|signature)",
    re.IGNORECASE,
)

# Values that look like bearer tokens / long opaque secrets get masked even if
# the key name is innocent.
_TOKENLIKE_VALUE = re.compile(r"^(?:Bearer\s+\S+|[A-Za-z0-9_\-]{40,})$")


def is_sensitive_key(key: str) -> bool:
    return bool(SENSITIVE_KEY_PATTERN.search(str(key)))


def redact(data: Any, *, _depth: int = 0) -> Any:
    """Return a deep copy of *data* with sensitive values masked.

    Handles nested dicts/lists/tuples. Depth-limited to keep pathological
    payloads from recursing forever.
    """
    if _depth > 12:
        return REDACTED
    if isinstance(data, dict):
        return {
            key: (REDACTED if is_sensitive_key(key) else redact(value, _depth=_depth + 1))
            for key, value in data.items()
        }
    if isinstance(data, (list, tuple)):
        return [redact(item, _depth=_depth + 1) for item in data]
    if isinstance(data, str) and _TOKENLIKE_VALUE.match(data):
        return REDACTED
    return data


def mask_identifier(value: str, keep: int = 4) -> str:
    """Show only the last *keep* characters — for UI hints like ****1234."""
    if not value:
        return ""
    value = str(value)
    if len(value) <= keep:
        return "*" * len(value)
    return "*" * 4 + value[-keep:]
