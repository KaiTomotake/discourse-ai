import requests

from ._base import FATAL, OK, RETRY, RETRYABLE_STATUSES, FireResult, ProviderBase, parse_retry_after


def _error_message(resp: requests.Response) -> str:
    try:
        err = resp.json().get("error") or {}
        return f"{err.get('type', 'error')}: {err.get('message', '')}".strip()
    except (ValueError, AttributeError):
        return (resp.text or "")[:300]


class ClaudeProvider(ProviderBase):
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
        headers = {
            "Authorization": f"Bearer {token}",
            "anthropic-version": anthropic_version,
        }
        if anthropic_beta:
            headers["anthropic-beta"] = anthropic_beta
        super().__init__(timeout=timeout, session=session, headers=headers)
        self._fire_url = fire_url

    def fire(self, text: str) -> FireResult:
        resp = self._post_json(self._fire_url, {"text": text})
        if isinstance(resp, FireResult):
            return resp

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
