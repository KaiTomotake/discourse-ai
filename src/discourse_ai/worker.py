import collections.abc
import logging
import threading
import time
import typing

from .routine_client import FATAL, OK, UNCERTAIN, FireResult
from .store import Delivery, DeliveryStore

log = logging.getLogger(__name__)

IDLE_WAIT = 30.0
PRUNE_INTERVAL = 3600.0

class Firer(typing.Protocol):
    def fire(self, text: str) -> FireResult: ...

class RelayWorker:
    def __init__(
        self,
        store: DeliveryStore,
        client: Firer,
        *,
        max_attempts: int = 8,
        backoff_base: float = 5.0,
        backoff_max: float = 900.0,
        retention_seconds: float = 7 * 86400,
        retry_uncertain: bool = False,
        clock: collections.abc.Callable[[], float] = time.time,
    ):
        self._store = store
        self._client = client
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
        result = self._client.fire(delivery.text)

        if result.outcome == OK:
            self._store.mark_sent(delivery.delivery_id, attempts, result.session_id,
                                  result.session_url, now=self._clock())
            log.info("Sent delivery=%s event=%s session=%s",
                     delivery.delivery_id, delivery.event, result.session_url or result.session_id)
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
