"""API-layer helpers shared across apps."""
import logging

from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

logger = logging.getLogger("orchestrator.api")


def safe_exception_handler(exc, context):
    """DRF exception handler that never leaks internals.

    Known API exceptions pass through DRF's handler; anything unexpected is
    logged server-side (structured) and returned as an opaque 500 payload.
    """
    response = drf_exception_handler(exc, context)
    if response is not None:
        return response
    logger.exception("Unhandled API error in %s", context.get("view"))
    return Response({"detail": "Internal server error."}, status=500)
