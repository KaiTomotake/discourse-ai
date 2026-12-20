import dataclasses
import datetime
import email.utils
import typing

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


class Provider(typing.Protocol):
    def fire(self, text: str) -> FireResult: ...

    def close(self) -> None: ...


class ProviderBase:
    def close(self) -> None:
        return None
