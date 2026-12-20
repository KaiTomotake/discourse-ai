import dataclasses
import datetime
import email.utils
import typing

import requests
import urllib3.exceptions

from .. import __version__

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
    response_text: str | None = None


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


class Provider(typing.Protocol):
    def fire(self, text: str) -> FireResult: ...

    def close(self) -> None: ...


class ProviderBase:
    def __init__(
        self,
        *,
        timeout: float = 30.0,
        session: requests.Session | None = None,
        headers: dict[str, str] | None = None,
    ):
        self._timeout = timeout
        self._session = session or requests.Session()
        self._session.headers.update({
            "Accept": "application/json",
            "User-Agent": f"discourse-ai/{__version__}",
        })
        if headers:
            self._session.headers.update(headers)

    def close(self) -> None:
        self._session.close()

    def _post_json(self, url: str, payload: dict) -> requests.Response | FireResult:
        try:
            return self._session.post(url, json=payload, timeout=self._timeout)
        except (requests.ConnectionError, requests.Timeout) as exc:
            if _was_not_sent(exc):
                return FireResult(RETRY, error=f"Connection error: {type(exc).__name__}: {exc}")
            return FireResult(UNCERTAIN, error=f"No response after sending: {type(exc).__name__}: {exc}")
        except requests.RequestException as exc:
            return FireResult(FATAL, error=f"Request error: {type(exc).__name__}: {exc}")
