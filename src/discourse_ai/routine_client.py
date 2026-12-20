"""Backward-compatible shim. Prefer importing from discourse_ai.providers."""

from .providers._base import (
    FATAL,
    OK,
    RETRY,
    RETRYABLE_STATUSES,
    UNCERTAIN,
    FireResult,
    parse_retry_after,
)
from .providers.claude import ClaudeProvider as RoutineClient

__all__ = [
    "FATAL",
    "FireResult",
    "OK",
    "RETRY",
    "RETRYABLE_STATUSES",
    "RoutineClient",
    "UNCERTAIN",
    "parse_retry_after",
]
