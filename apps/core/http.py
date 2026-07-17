"""Small HTTP helpers."""


def get_client_ip(request) -> str:
    """Best-effort client IP; trusts X-Forwarded-For only for the first hop
    (populated by our own reverse proxy in production)."""
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    return (request.META.get("REMOTE_ADDR") or "")[:64]
