import collections.abc
import contextlib
import json
import logging
import typing
import urllib.parse

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, State
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .config import Config
from .formatter import build_text
from .signature import verify_signature
from .store import DeliveryStore
from .worker import RelayWorker

log = logging.getLogger(__name__)

ACTIONS_BOT_LOGIN = "github-actions[bot]"
DISCUSSION_EVENTS = frozenset({"discussion", "discussion_comment"})

def create_app(config: Config, store: DeliveryStore, worker: RelayWorker) -> Starlette:
    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette) -> collections.abc.AsyncGenerator[None]:
        worker.start()
        try:
            yield
        finally:
            await run_in_threadpool(worker.stop)

    app = Starlette(
        routes=[
            Route("/healthz", healthz, methods=["GET"]),
            Route(config.webhook_path, receive_webhook, methods=["POST"]),
        ],
        exception_handlers={HTTPException: http_error},
        lifespan=lifespan,
    )
    app.state.config = config
    app.state.store = store
    app.state.worker = worker
    return app

def json_response(status: int, body: dict) -> JSONResponse:
    return JSONResponse(body, status_code=status)

async def http_error(_request: Request, exc: HTTPException) -> JSONResponse:
    return JSONResponse({"error": str(exc.detail).lower()}, status_code=exc.status_code, headers=exc.headers)

def healthz(request: Request) -> JSONResponse:
    return json_response(200, {"status": "ok", "pending": request.app.state.store.pending_count()})

async def receive_webhook(request: Request) -> JSONResponse:
    config: Config = request.app.state.config

    length_header = request.headers.get("Content-Length")
    if length_header is None:
        return json_response(411, {"error": "Content-Lengthが必要です"})
    try:
        length = int(length_header)
    except ValueError:
        return json_response(400, {"error": "Content-Lengthが不正です"})
    if length < 0 or length > config.max_body_bytes:
        return json_response(413, {"error": "本文が大きすぎます"})

    body = await request.body()
    client_host = request.client.host if request.client else "-"
    return await run_in_threadpool(handle_delivery, request.app.state, request.headers, body, client_host)

def handle_delivery(state: State, headers: Headers, body: bytes, client_host: str) -> JSONResponse:
    config: Config = state.config
    store: DeliveryStore = state.store
    worker: RelayWorker = state.worker

    if not verify_signature(config.webhook_secret, body, headers.get("X-Hub-Signature-256")):
        log.warning("署名が一致しないリクエストを拒否しました from=%s", client_host)
        return json_response(401, {"error": "署名が一致しません"})

    event = (headers.get("X-GitHub-Event") or "").strip()
    delivery_id = (headers.get("X-GitHub-Delivery") or "").strip()
    if not event or not delivery_id:
        return json_response(400, {"error": "X-GitHub-EventとX-GitHub-Deliveryが必要です"})

    if event == "ping":
        log.info("pingを受け取りました delivery=%s", delivery_id)
        return json_response(200, {"ok": True, "pong": True})

    if config.allowed_events is not None and event not in config.allowed_events:
        log.info("対象外のイベントを無視しました event=%s delivery=%s", event, delivery_id)
        return json_response(202, {"ok": True, "ignored": True, "event": event})

    try:
        payload = parse_payload(body, headers.get("Content-Type", ""))
    except ValueError as exc:
        return json_response(400, {"error": f"payloadを読めません: {exc}"})

    if is_ignored_sender(event, payload, config.ignored_senders):
        log.info("無視するアカウントによるイベントを無視しました event=%s delivery=%s", event, delivery_id)
        return json_response(202, {"ok": True, "ignored": True, "event": event})

    text = build_text(event, delivery_id, payload, include_payload=config.include_payload,
                      metadata_only=config.metadata_only, limit=config.max_text_chars)
    if store.add(delivery_id, event, text):
        worker.notify()
        log.info("受け付けました event=%s delivery=%s chars=%d", event, delivery_id, len(text))
        return json_response(202, {"ok": True, "queued": True, "delivery": delivery_id})
    log.info("重複した配信を無視しました event=%s delivery=%s", event, delivery_id)
    return json_response(200, {"ok": True, "duplicate": True, "delivery": delivery_id})

def is_ignored_sender(event: str, payload: typing.Any, ignored: frozenset[str]) -> bool:
    if not isinstance(payload, dict):
        return False
    sender = payload.get("sender")
    if not isinstance(sender, dict):
        return False
    login = sender.get("login")
    if not isinstance(login, str):
        return False
    login = login.lower()
    return login in ignored or (event in DISCUSSION_EVENTS and login == ACTIONS_BOT_LOGIN)

def parse_payload(body: bytes, content_type: str) -> typing.Any:
    ctype = content_type.split(";")[0].strip().lower()
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("UTF-8ではありません") from exc
    if ctype == "application/x-www-form-urlencoded":
        values = urllib.parse.parse_qs(text).get("payload")
        if not values:
            raise ValueError("payloadフィールドがありません")
        text = values[0]
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("JSONではありません") from exc
