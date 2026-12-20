import typing

import requests
import urllib3.exceptions

from .providers._base import FATAL, OK, RETRY, RETRYABLE_STATUSES, UNCERTAIN, FireResult, parse_retry_after


class GitHubPoster:
    def __init__(self, token: str, *, api_base: str = "https://api.github.com", timeout: float = 30.0,
                 session: requests.Session | None = None):
        self._timeout = timeout
        self._api_base = api_base.rstrip("/")
        self._session = session or requests.Session()
        self._session.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
            "User-Agent": "discourse-ai/github-poster",
        })

    def close(self) -> None:
        self._session.close()

    def post_comment(self, *, event: str, payload: dict, body: str) -> FireResult:
        target = _target_for_event(event, payload, api_base=self._api_base)
        if target is None:
            return FireResult(FATAL, error=f"Unsupported event for GitHub posting: {event}")
        kind, url, data = target
        try:
            if kind == "discussion_graphql":
                resp = post_discussion_comment(self._session, url,
                                               discussion_id=data["discussion_id"], body=body,
                                               reply_to_id=data.get("reply_to_id"), timeout=self._timeout)
            else:
                resp = self._session.post(url, json=data | {"body": body}, timeout=self._timeout)
        except (requests.ConnectionError, requests.Timeout) as exc:
            if isinstance(exc, requests.ConnectTimeout):
                return FireResult(RETRY, error=f"GitHub post connection error: {type(exc).__name__}: {exc}")
            cause = exc.args[0] if exc.args else None
            if isinstance(cause, (urllib3.exceptions.MaxRetryError, urllib3.exceptions.ClosedPoolError)):
                return FireResult(RETRY, error=f"GitHub post connection error: {type(exc).__name__}: {exc}")
            return FireResult(UNCERTAIN, error=f"GitHub post uncertain: {type(exc).__name__}: {exc}")
        except requests.RequestException as exc:
            return FireResult(FATAL, error=f"GitHub post request error: {type(exc).__name__}: {exc}")

        if 200 <= resp.status_code < 300:
            try:
                payload_json = resp.json()
            except ValueError:
                payload_json = {}
            if kind == "discussion_graphql":
                return _discussion_result(resp.status_code, payload_json)
            comment_url = payload_json.get("html_url") if isinstance(payload_json, dict) else None
            comment_id = payload_json.get("id") if isinstance(payload_json, dict) else None
            return FireResult(OK, status=resp.status_code,
                              session_id=str(comment_id) if comment_id is not None else None,
                              session_url=comment_url)

        message = f"HTTP {resp.status_code} {_error_message(resp)}"
        if resp.status_code in RETRYABLE_STATUSES:
            return FireResult(RETRY, status=resp.status_code, error=message,
                              retry_after=parse_retry_after(resp.headers.get("Retry-After")))
        return FireResult(FATAL, status=resp.status_code, error=message)


def _error_message(resp: requests.Response) -> str:
    try:
        data = resp.json()
    except (ValueError, AttributeError):
        return (resp.text or "")[:300]
    if isinstance(data, dict):
        msg = data.get("message")
        if isinstance(msg, str):
            return msg
    return (resp.text or "")[:300]


def _target_for_event(event: str, payload: dict, *, api_base: str) -> tuple[str, str, dict] | None:
    # Issues / PR conversation comments
    if event in ("issues", "issue_comment"):
        issue = payload.get("issue") or {}
        comments_url = issue.get("comments_url")
        if isinstance(comments_url, str) and comments_url:
            return ("issue_comment", comments_url, {})
    if event in ("pull_request", "pull_request_review"):
        pr = payload.get("pull_request") or {}
        comments_url = pr.get("comments_url")
        if isinstance(comments_url, str) and comments_url:
            return ("issue_comment", comments_url, {})
    # PR review comment replies
    if event == "pull_request_review_comment":
        comment = payload.get("comment") or {}
        repo = payload.get("repository") or {}
        full = repo.get("full_name")
        pr = payload.get("pull_request") or {}
        pr_number = pr.get("number") or payload.get("number")
        comment_id = comment.get("id")
        if isinstance(full, str) and isinstance(pr_number, int) and isinstance(comment_id, int):
            url = f"{api_base}/repos/{full}/pulls/{pr_number}/comments/{comment_id}/replies"
            return ("pr_review_reply", url, {})
    # Commit comments
    if event == "commit_comment":
        comment = payload.get("comment") or {}
        commit_id = comment.get("commit_id")
        repo = payload.get("repository") or {}
        full = repo.get("full_name")
        if isinstance(full, str) and isinstance(commit_id, str) and commit_id:
            url = f"{api_base}/repos/{full}/commits/{commit_id}/comments"
            return ("commit_comment", url, {})
    # Discussions via GraphQL
    if event in ("discussion", "discussion_comment"):
        discussion = payload.get("discussion") or {}
        discussion_id = discussion.get("node_id")
        if not isinstance(discussion_id, str) or not discussion_id:
            return None
        reply_to_id = None
        if event == "discussion_comment":
            comment = payload.get("comment") or {}
            node_id = comment.get("node_id")
            if isinstance(node_id, str) and node_id:
                reply_to_id = node_id
        graphql_url = "https://api.github.com/graphql" if api_base.rstrip("/") == "https://api.github.com" else f"{api_base.rstrip('/')}/graphql"
        return ("discussion_graphql", graphql_url, {
            "discussion_id": discussion_id,
            "reply_to_id": reply_to_id,
        })
    return None


def post_discussion_comment(session: requests.Session, graphql_url: str, *, discussion_id: str, body: str,
                            reply_to_id: str | None, timeout: float) -> requests.Response:
    if reply_to_id:
        query = (
            "mutation($discussionId:ID!,$replyToId:ID!,$body:String!){"
            "addDiscussionComment(input:{discussionId:$discussionId,replyToId:$replyToId,body:$body}){"
            "comment{id url}}}"
        )
        variables = {"discussionId": discussion_id, "replyToId": reply_to_id, "body": body}
    else:
        query = (
            "mutation($discussionId:ID!,$body:String!){"
            "addDiscussionComment(input:{discussionId:$discussionId,body:$body}){comment{id url}}}"
        )
        variables = {"discussionId": discussion_id, "body": body}
    return session.post(graphql_url, json={"query": query, "variables": variables}, timeout=timeout)


def _discussion_result(status: int, payload: dict) -> FireResult:
    if not isinstance(payload, dict):
        return FireResult(FATAL, status=status, error="GitHub GraphQL returned unexpected response")
    errors = payload.get("errors")
    if errors:
        return FireResult(FATAL, status=status, error=f"GitHub GraphQL error: {errors!r}"[:500])
    comment = (((payload.get("data") or {}).get("addDiscussionComment") or {}).get("comment") or {})
    if isinstance(comment, dict):
        return FireResult(OK, status=status,
                          session_id=comment.get("id") if isinstance(comment.get("id"), str) else None,
                          session_url=comment.get("url") if isinstance(comment.get("url"), str) else None)
    return FireResult(OK, status=status)
