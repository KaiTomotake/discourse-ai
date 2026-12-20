import dataclasses
import datetime
import email.utils

import requests
import urllib3.exceptions

from . import __version__

OK = "ok"
RETRY = "retry"
FATAL = "fatal"
UNCERTAIN = "uncertain"

RETRYABLE_STATUSES = {408, 429, 500, 502, 503, 504, 529}

@dataclasses.dataclass(frozen=True)
class FireResult:
    outcome: str
    status: int | None = None
    session_id: str | None = None
    session_url: str | None = None
    retry_after: float | None = None
    error: str | None = None

def parse_retry_after(value: str | None, now: datetime.datetime | None = None) -> float | None:
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.UTC)
    now = now or datetime.datetime.now(datetime.UTC)
    return max(0.0, (when - now).total_seconds())

def _was_not_sent(exc: requests.RequestException) -> bool:
    if isinstance(exc, requests.ConnectTimeout):
        return True
    cause = exc.args[0] if exc.args else None
    return isinstance(cause, (urllib3.exceptions.MaxRetryError, urllib3.exceptions.ClosedPoolError))

def _error_message(resp: requests.Response) -> str:
    try:
        err = resp.json().get("error") or {}
        return f"{err.get('type', 'error')}: {err.get('message', '')}".strip()
    except (ValueError, AttributeError):
        return (resp.text or "")[:300]

class RoutineClient:
    def __init__(
        self,
        fire_url: str,
        token: str,
        *,
        anthropic_version: str = "2023-06-01",
        anthropic_beta: str | None = "experimental-cc-routine-2026-04-01",
        timeout: float = 30.0,
        session: requests.Session | None = None,
    ):
        self._fire_url = fire_url
        self._timeout = timeout
        self._session = session or requests.Session()
        self._session.headers.update({
            "Authorization": f"Bearer {token}",
            "anthropic-version": anthropic_version,
            "Accept": "application/json",
            "User-Agent": f"discourse-ai/{__version__}",
        })
        if anthropic_beta:
            self._session.headers["anthropic-beta"] = anthropic_beta

    def close(self) -> None:
        self._session.close()

    def fire(self, text: str) -> FireResult:
        try:
            resp = self._session.post(self._fire_url, json={"text": text}, timeout=self._timeout)
        except (requests.ConnectionError, requests.Timeout) as exc:
            if _was_not_sent(exc):
                return FireResult(RETRY, error=f"Connection error: {type(exc).__name__}: {exc}")
            return FireResult(UNCERTAIN, error=f"No response after sending: {type(exc).__name__}: {exc}")
        except requests.RequestException as exc:
            return FireResult(FATAL, error=f"Request error: {type(exc).__name__}: {exc}")

        status = resp.status_code
        if 200 <= status < 300:
            try:
                data = resp.json()
            except ValueError:
                data = {}
            if not isinstance(data, dict):
                data = {}
            return FireResult(
                OK,
                status=status,
                session_id=data.get("claude_code_session_id"),
                session_url=data.get("claude_code_session_url"),
            )

        message = f"HTTP {status} {_error_message(resp)}"
        if status in RETRYABLE_STATUSES:
            return FireResult(RETRY, status=status, error=message,
                              retry_after=parse_retry_after(resp.headers.get("Retry-After")))
        return FireResult(FATAL, status=status, error=message)
