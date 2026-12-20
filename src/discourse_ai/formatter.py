import collections.abc
import json
import typing

TRUNCATION_NOTE = "\n... (truncated to fit the length limit)"
MAX_COMMITS = 20
MAX_BODY_CHARS = 2000
METADATA_NOTE = "Content is not included. Fetch it from GitHub if needed."
METADATA_OBJECTS = (
    "discussion", "issue", "pull_request", "comment", "review", "release", "workflow_run", "check_run",
)
METADATA_FIELDS = (
    "number", "id", "node_id", "html_url", "state", "draft", "merged", "status", "conclusion",
    "tag_name", "head_branch", "head_sha", "parent_id", "created_at", "updated_at",
)
PUSH_METADATA_FIELDS = ("ref", "before", "after", "created", "deleted", "forced", "compare")

def text_length(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2

def truncate_to(s: str, limit: int) -> str:
    if text_length(s) <= limit:
        return s
    cut = s[:limit]
    while text_length(cut) > limit:
        overflow = text_length(cut) - limit
        cut = cut[: len(cut) - max(1, overflow // 2)]
    return cut

def _g(d: typing.Any, *keys: str, default: typing.Any = None) -> typing.Any:
    for key in keys:
        if not isinstance(d, dict):
            return default
        d = d.get(key)
    return default if d is None else d

def _short(text: typing.Any, limit: int = MAX_BODY_CHARS) -> str:
    s = "" if text is None else str(text)
    return s if len(s) <= limit else s[:limit] + "…"

def _first_line(text: typing.Any) -> str:
    return ("" if text is None else str(text)).splitlines()[0] if text else ""

def _summ_push(p: dict) -> list[str]:
    lines = [
        f"ref: {_g(p, 'ref', default='')}",
        f"before: {_g(p, 'before', default='')}",
        f"after: {_g(p, 'after', default='')}",
        f"pusher: {_g(p, 'pusher', 'name', default='')}",
    ]
    if p.get("created"):
        lines.append("created: true")
    if p.get("deleted"):
        lines.append("deleted: true")
    if p.get("forced"):
        lines.append("forced: true")
    if p.get("compare"):
        lines.append(f"compare: {p['compare']}")
    commits = p.get("commits") or []
    if isinstance(commits, list) and commits:
        lines.append(f"commits ({len(commits)}):")
        for c in commits[:MAX_COMMITS]:
            sha = str(_g(c, "id", default=""))[:7]
            author = _g(c, "author", "username") or _g(c, "author", "name", default="")
            lines.append(f"  - {sha} {_first_line(_g(c, 'message'))} ({author})")
        if len(commits) > MAX_COMMITS:
            lines.append(f"  - ... and {len(commits) - MAX_COMMITS} more")
    return lines

def _summ_pull_request(p: dict) -> list[str]:
    pr = p.get("pull_request") or {}
    return [
        f"pull request: #{_g(pr, 'number', default=p.get('number', ''))} {_g(pr, 'title', default='')}",
        f"url: {_g(pr, 'html_url', default='')}",
        f"author: {_g(pr, 'user', 'login', default='')}",
        f"state: {_g(pr, 'state', default='')} (draft: {bool(pr.get('draft'))}, merged: {bool(pr.get('merged'))})",
        f"branches: {_g(pr, 'base', 'ref', default='')} <- {_g(pr, 'head', 'ref', default='')}",
        f"body: {_short(pr.get('body'))}",
    ]

def _summ_issues(p: dict) -> list[str]:
    issue = p.get("issue") or {}
    labels = ", ".join(str(_g(l, "name", default="")) for l in issue.get("labels") or [])
    return [
        f"issue: #{_g(issue, 'number', default='')} {_g(issue, 'title', default='')}",
        f"url: {_g(issue, 'html_url', default='')}",
        f"author: {_g(issue, 'user', 'login', default='')}",
        f"state: {_g(issue, 'state', default='')}",
        f"labels: {labels}",
        f"body: {_short(issue.get('body'))}",
    ]

def _summ_issue_comment(p: dict) -> list[str]:
    issue = p.get("issue") or {}
    kind = "pull request" if issue.get("pull_request") else "issue"
    comment = p.get("comment") or {}
    return [
        f"{kind}: #{_g(issue, 'number', default='')} {_g(issue, 'title', default='')}",
        f"comment url: {_g(comment, 'html_url', default='')}",
        f"comment author: {_g(comment, 'user', 'login', default='')}",
        f"comment: {_short(comment.get('body'))}",
    ]

def _summ_pr_review(p: dict) -> list[str]:
    pr = p.get("pull_request") or {}
    review = p.get("review") or {}
    return [
        f"pull request: #{_g(pr, 'number', default='')} {_g(pr, 'title', default='')}",
        f"review state: {_g(review, 'state', default='')}",
        f"reviewer: {_g(review, 'user', 'login', default='')}",
        f"url: {_g(review, 'html_url', default='')}",
        f"review: {_short(review.get('body'))}",
    ]

def _summ_pr_review_comment(p: dict) -> list[str]:
    pr = p.get("pull_request") or {}
    comment = p.get("comment") or {}
    return [
        f"pull request: #{_g(pr, 'number', default='')} {_g(pr, 'title', default='')}",
        f"file: {_g(comment, 'path', default='')}",
        f"comment author: {_g(comment, 'user', 'login', default='')}",
        f"url: {_g(comment, 'html_url', default='')}",
        f"comment: {_short(comment.get('body'))}",
    ]

def _summ_release(p: dict) -> list[str]:
    r = p.get("release") or {}
    return [
        f"release: {_g(r, 'tag_name', default='')} {_g(r, 'name', default='')}",
        f"url: {_g(r, 'html_url', default='')}",
        f"prerelease: {bool(r.get('prerelease'))}, draft: {bool(r.get('draft'))}",
        f"body: {_short(r.get('body'))}",
    ]

def _summ_workflow_run(p: dict) -> list[str]:
    w = p.get("workflow_run") or {}
    return [
        f"workflow: {_g(w, 'name', default='')}",
        f"status: {_g(w, 'status', default='')}, conclusion: {_g(w, 'conclusion', default='')}",
        f"branch: {_g(w, 'head_branch', default='')}, commit: {str(_g(w, 'head_sha', default=''))[:7]}",
        f"url: {_g(w, 'html_url', default='')}",
    ]

def _summ_check_run(p: dict) -> list[str]:
    c = p.get("check_run") or {}
    return [
        f"check: {_g(c, 'name', default='')}",
        f"status: {_g(c, 'status', default='')}, conclusion: {_g(c, 'conclusion', default='')}",
        f"commit: {str(_g(c, 'head_sha', default=''))[:7]}",
        f"url: {_g(c, 'html_url', default='')}",
    ]

SUMMARIZERS: dict[str, collections.abc.Callable[[dict], list[str]]] = {
    "push": _summ_push,
    "pull_request": _summ_pull_request,
    "issues": _summ_issues,
    "issue_comment": _summ_issue_comment,
    "pull_request_review": _summ_pr_review,
    "pull_request_review_comment": _summ_pr_review_comment,
    "release": _summ_release,
    "workflow_run": _summ_workflow_run,
    "check_run": _summ_check_run,
}

def _metadata_lines(event: str, p: dict) -> list[str]:
    lines: list[str] = []
    if event == "push":
        for field in PUSH_METADATA_FIELDS:
            if p.get(field) not in (None, ""):
                lines.append(f"{field}: {p[field]}")
        if _g(p, "pusher", "name"):
            lines.append(f"pusher: {_g(p, 'pusher', 'name')}")
        commits = p.get("commits")
        if isinstance(commits, list) and commits:
            ids = [str(_g(c, "id", default="")) for c in commits[:MAX_COMMITS]]
            lines.append(f"commits ({len(commits)}): {', '.join(ids)}")
    for name in METADATA_OBJECTS:
        obj = p.get(name)
        if not isinstance(obj, dict):
            continue
        for field in METADATA_FIELDS:
            value = obj.get(field)
            if value is not None and not isinstance(value, (dict, list)):
                lines.append(f"{name}.{field}: {value}")
        author = _g(obj, "user", "login")
        if author:
            lines.append(f"{name}.author: {author}")
        if name == "issue" and obj.get("pull_request"):
            lines.append("issue.is_pull_request: True")
    return lines

def build_text(
    event: str,
    delivery_id: str,
    payload: typing.Any,
    *,
    include_payload: bool = True,
    metadata_only: bool = False,
    limit: int = 65_536,
) -> str:
    p = payload if isinstance(payload, dict) else {}
    header = [
        "GitHub webhook event",
        f"event: {event}",
    ]
    if p.get("action"):
        header.append(f"action: {p['action']}")
    header += [
        f"delivery: {delivery_id}",
        f"repository: {_g(p, 'repository', 'full_name', default='')}",
        f"sender: {_g(p, 'sender', 'login', default='')}",
    ]

    if metadata_only:
        text = "\n".join(header)
        metadata = _metadata_lines(event, p)
        if metadata:
            text += "\n\nMetadata:\n" + "\n".join(metadata)
        text += "\n\n" + METADATA_NOTE
        if text_length(text) > limit:
            text = truncate_to(text, limit - text_length(TRUNCATION_NOTE)) + TRUNCATION_NOTE
        return text

    summary: list[str] = []
    summarizer = SUMMARIZERS.get(event)
    if summarizer is not None:
        try:
            summary = summarizer(p)
        except Exception as exc:
            summary = [f"(failed to summarize: {type(exc).__name__})"]

    text = "\n".join(header)
    if summary:
        text += "\n\nSummary:\n" + "\n".join(summary)

    if include_payload:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        section = "\n\nPayload (JSON):\n"
        room = limit - text_length(text) - text_length(section)
        if text_length(body) <= room:
            text += section + body
        elif room > text_length(TRUNCATION_NOTE) + 100:
            text += section + truncate_to(body, room - text_length(TRUNCATION_NOTE)) + TRUNCATION_NOTE

    if text_length(text) > limit:
        text = truncate_to(text, limit - text_length(TRUNCATION_NOTE)) + TRUNCATION_NOTE
    return text
