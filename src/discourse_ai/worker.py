import collections.abc
import json
import logging
import threading
import time

from .github_poster import GitHubPoster
from .providers import FATAL, OK, RETRY, UNCERTAIN, FireResult, Provider
from .store import Delivery, DeliveryStore

log = logging.getLogger(__name__)

IDLE_WAIT = 30.0
PRUNE_INTERVAL = 3600.0


class RelayWorker:
    def __init__(
        self,
        store: DeliveryStore,
        client: Provider,
        *,
        github_poster: GitHubPoster | None = None,
        post_replies: bool = False,
        max_attempts: int = 8,
        backoff_base: float = 5.0,
        backoff_max: float = 900.0,
        retention_seconds: float = 7 * 86400,
        retry_uncertain: bool = False,
        clock: collections.abc.Callable[[], float] = time.time,
    ):
        self._store = store
        self._client = client
        self._github_poster = github_poster
        self._post_replies = post_replies
        self._max_attempts = max_attempts
        self._backoff_base = backoff_base
        self._backoff_max = backoff_max
        self._retention = retention_seconds
        self._retry_uncertain = retry_uncertain
        self._clock = clock
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_prune = 0.0

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="relay-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float | None = 10.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def notify(self) -> None:
        self._wake.set()

    def backoff(self, attempts: int) -> float:
        return min(self._backoff_max, self._backoff_base * (2 ** max(0, attempts - 1)))

    def process_once(self) -> Delivery | None:
        now = self._clock()
        delivery = self._store.next_due(now)
        if delivery is None:
            return None
        attempts = delivery.attempts + 1

        if delivery.response_text and self._post_replies:
            result = FireResult(OK, response_text=delivery.response_text)
        else:
            result = self._client.fire(delivery.text)

        if result.outcome == OK:
            post_result = self._maybe_post_reply(delivery, result)
            if post_result is None or post_result.outcome == OK:
                session_url = (post_result.session_url if post_result else None) or result.session_url
                session_id = (post_result.session_id if post_result else None) or result.session_id
                self._store.mark_sent(delivery.delivery_id, attempts, session_id,
                                      session_url, response_text=result.response_text, now=self._clock())
                log.info("Sent delivery=%s event=%s session=%s", delivery.delivery_id, delivery.event,
                         session_url or session_id)
            elif post_result.outcome == UNCERTAIN and not self._retry_uncertain:
                self._store.mark_uncertain(delivery.delivery_id, attempts, post_result.error or "post uncertain",
                                           response_text=result.response_text, now=self._clock())
                log.error("Provider responded but GitHub post result is uncertain; not retrying. "
                          "delivery=%s event=%s error=%s", delivery.delivery_id, delivery.event, post_result.error)
            elif post_result.outcome == FATAL or attempts >= self._max_attempts:
                self._store.mark_failed(delivery.delivery_id, attempts, post_result.error or "post failed",
                                        response_text=result.response_text, now=self._clock())
                log.error("Provider responded but GitHub post failed; giving up delivery=%s event=%s attempts=%d error=%s",
                          delivery.delivery_id, delivery.event, attempts, post_result.error)
            else:
                wait = self.backoff(attempts)
                if post_result.retry_after is not None:
                    wait = max(wait, post_result.retry_after)
                self._store.mark_retry(delivery.delivery_id, attempts, self._clock() + wait,
                                       post_result.error or "post retry", response_text=result.response_text,
                                       now=self._clock())
                log.warning("Provider responded but GitHub post failed; retrying delivery=%s attempts=%d wait=%.0fs error=%s",
                            delivery.delivery_id, attempts, wait, post_result.error)
        elif result.outcome == UNCERTAIN and not self._retry_uncertain:
            self._store.mark_uncertain(delivery.delivery_id, attempts, result.error or "", now=self._clock())
            log.error("Could not confirm whether the request was sent; not retrying to avoid a duplicate. "
                      "Redeliver it from GitHub's Recent Deliveries to send it again "
                      "delivery=%s event=%s error=%s",
                      delivery.delivery_id, delivery.event, result.error)
        elif result.outcome == FATAL or attempts >= self._max_attempts:
            self._store.mark_failed(delivery.delivery_id, attempts, result.error or "", now=self._clock())
            log.error("Gave up sending. Redeliver it from GitHub's Recent Deliveries to send it again "
                      "delivery=%s event=%s attempts=%d error=%s",
                      delivery.delivery_id, delivery.event, attempts, result.error)
        else:
            wait = self.backoff(attempts)
            if result.retry_after is not None:
                wait = max(wait, result.retry_after)
            self._store.mark_retry(delivery.delivery_id, attempts, self._clock() + wait,
                                   result.error or "", now=self._clock())
            log.warning("Retrying delivery=%s attempts=%d wait=%.0fs error=%s",
                        delivery.delivery_id, attempts, wait, result.error)
        return delivery

    def _maybe_prune(self) -> None:
        now = self._clock()
        if now - self._last_prune >= PRUNE_INTERVAL:
            self._last_prune = now
            removed = self._store.prune(self._retention, now=now)
            if removed:
                log.info("Pruned %d old records", removed)

    def _run(self) -> None:
        log.info("Worker started")
        while not self._stop.is_set():
            try:
                self._maybe_prune()
                if self.process_once() is not None:
                    continue
                wait = self._store.seconds_until_next(self._clock())
                wait = IDLE_WAIT if wait is None else min(wait, IDLE_WAIT)
            except Exception:
                log.exception("Unexpected error in the worker")
                wait = 5.0
            self._wake.wait(wait)
            self._wake.clear()
        log.info("Worker stopped")

    def _maybe_post_reply(self, delivery: Delivery, result: FireResult) -> FireResult | None:
        if not self._post_replies:
            return None
        if not result.response_text:
            return None
        if self._github_poster is None:
            return FireResult(FATAL, error="POST_REPLIES is enabled but GitHub poster is not configured")
        payload = None
        if delivery.payload_json:
            try:
                payload = json.loads(delivery.payload_json)
            except json.JSONDecodeError:
                return FireResult(FATAL, error="Stored payload_json is invalid")
        if not isinstance(payload, dict):
            return FireResult(FATAL, error="No stored payload available for GitHub posting")
        return self._github_poster.post_comment(event=delivery.event, payload=payload, body=result.response_text)
