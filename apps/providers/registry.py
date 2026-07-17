"""Adapter registry. Adapters self-register at import time (see apps.py)."""
from __future__ import annotations

from apps.providers.base import ProviderAdapter

_registry: dict[str, ProviderAdapter] = {}


class UnknownProviderError(KeyError):
    pass


def register(adapter_cls: type[ProviderAdapter]) -> type[ProviderAdapter]:
    """Class decorator: @register above a ProviderAdapter subclass."""
    if not adapter_cls.key:
        raise ValueError(f"{adapter_cls.__name__} must define a non-empty key")
    _registry[adapter_cls.key] = adapter_cls()
    return adapter_cls


def get_adapter(key: str) -> ProviderAdapter:
    try:
        return _registry[key]
    except KeyError as exc:
        raise UnknownProviderError(f"No provider adapter registered for '{key}'") from exc


def all_adapters() -> dict[str, ProviderAdapter]:
    return dict(_registry)


def provider_choices() -> list[tuple[str, str]]:
    return [(key, adapter.name) for key, adapter in sorted(_registry.items())]
