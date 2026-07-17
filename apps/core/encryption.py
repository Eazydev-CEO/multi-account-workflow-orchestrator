"""Field-level encryption for secrets at rest.

Provider tokens and other sensitive configuration are encrypted with Fernet
(AES-128-CBC + HMAC-SHA256) using FIELD_ENCRYPTION_KEY from the environment.
Values are stored as ``enc:v1:<token>`` so a future key/algorithm rotation can
introduce ``enc:v2:`` alongside without a big-bang migration.
"""
from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import models

_PREFIX_V1 = "enc:v1:"


def _fernet() -> Fernet:
    key = settings.FIELD_ENCRYPTION_KEY
    if not key:
        raise ImproperlyConfigured("FIELD_ENCRYPTION_KEY is not configured.")
    try:
        return Fernet(key.encode() if isinstance(key, str) else key)
    except Exception as exc:  # invalid base64 / wrong length
        raise ImproperlyConfigured("FIELD_ENCRYPTION_KEY is not a valid Fernet key.") from exc


def encrypt_value(plaintext: str) -> str:
    if plaintext is None:
        return plaintext
    token = _fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")
    return f"{_PREFIX_V1}{token}"


def decrypt_value(stored: str) -> str:
    if stored is None or stored == "":
        return stored
    if not stored.startswith(_PREFIX_V1):
        # Legacy/plaintext value — refuse to guess. Treat as opaque.
        raise ValueError("Value is not in a recognised encrypted format.")
    token = stored[len(_PREFIX_V1):]
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Could not decrypt value (wrong FIELD_ENCRYPTION_KEY?).") from exc


class EncryptedTextField(models.TextField):
    """TextField whose value is transparently encrypted at rest.

    Python side sees plaintext; the database only ever stores ciphertext.
    Do NOT add db_index or use in lookups — ciphertext is not comparable.
    """

    description = "Text encrypted at rest with Fernet"

    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        if value is None or value == "":
            return value
        if isinstance(value, str) and value.startswith(_PREFIX_V1):
            return value  # already encrypted (e.g. re-saving unchanged instance)
        return encrypt_value(str(value))

    def from_db_value(self, value, expression, connection):
        if value is None or value == "":
            return value
        return decrypt_value(value)

    def to_python(self, value):
        if value is None or value == "":
            return value
        if isinstance(value, str) and value.startswith(_PREFIX_V1):
            return decrypt_value(value)
        return value
