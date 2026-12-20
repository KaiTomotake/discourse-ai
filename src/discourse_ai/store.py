import dataclasses
import sqlite3
import threading
import time

PENDING = "pending"
SENT = "sent"
FAILED = "failed"
UNCERTAIN = "uncertain"

SCHEMA = """
CREATE TABLE IF NOT EXISTS deliveries (
    delivery_id     TEXT PRIMARY KEY,
    event           TEXT NOT NULL,
    text            TEXT NOT NULL,
    payload_json    TEXT,
    response_text   TEXT,
    status          TEXT NOT NULL,
    attempts        INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    session_id      TEXT,
    session_url     TEXT,
    last_error      TEXT
);
CREATE INDEX IF NOT EXISTS idx_deliveries_due ON deliveries (status, next_attempt_at);
"""

@dataclasses.dataclass(frozen=True)
class Delivery:
    delivery_id: str
    event: str
    text: str
    payload_json: str | None
    response_text: str | None
    status: str
    attempts: int
    next_attempt_at: float
    created_at: float
    session_id: str | None
    session_url: str | None
    last_error: str | None

class DeliveryStore:
    def __init__(self, path: str):
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            if path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)
            cols = {row[1] for row in self._conn.execute("PRAGMA table_info(deliveries)").fetchall()}
            if "payload_json" not in cols:
                self._conn.execute("ALTER TABLE deliveries ADD COLUMN payload_json TEXT")
            if "response_text" not in cols:
                self._conn.execute("ALTER TABLE deliveries ADD COLUMN response_text TEXT")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def add(self, delivery_id: str, event: str, text: str, payload_json: str | None = None,
            now: float | None = None) -> bool:
        now = time.time() if now is None else now
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO deliveries "
                "(delivery_id, event, text, payload_json, status, attempts, next_attempt_at, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?) "
                "ON CONFLICT (delivery_id) DO UPDATE SET "
                "event = excluded.event, text = excluded.text, payload_json = excluded.payload_json, "
                "status = excluded.status, attempts = 0, "
                "next_attempt_at = excluded.next_attempt_at, updated_at = excluded.updated_at, "
                "last_error = NULL "
                "WHERE deliveries.status IN (?, ?)",
                (delivery_id, event, text, payload_json, PENDING, now, now, now, FAILED, UNCERTAIN),
            )
            return cur.rowcount == 1

    def get(self, delivery_id: str) -> Delivery | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM deliveries WHERE delivery_id = ?", (delivery_id,)
            ).fetchone()
        return _to_delivery(row)

    def next_due(self, now: float | None = None) -> Delivery | None:
        now = time.time() if now is None else now
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM deliveries WHERE status = ? AND next_attempt_at <= ? "
                "ORDER BY next_attempt_at, created_at LIMIT 1",
                (PENDING, now),
            ).fetchone()
        return _to_delivery(row)

    def seconds_until_next(self, now: float | None = None) -> float | None:
        now = time.time() if now is None else now
        with self._lock:
            row = self._conn.execute(
                "SELECT MIN(next_attempt_at) FROM deliveries WHERE status = ?", (PENDING,)
            ).fetchone()
        if row is None or row[0] is None:
            return None
        return max(0.0, row[0] - now)

    def pending_count(self) -> int:
        with self._lock:
            return self._conn.execute(
                "SELECT COUNT(*) FROM deliveries WHERE status = ?", (PENDING,)
            ).fetchone()[0]

    def mark_sent(self, delivery_id: str, attempts: int, session_id: str | None,
                  session_url: str | None, response_text: str | None = None, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            self._conn.execute(
                "UPDATE deliveries SET status = ?, attempts = ?, session_id = ?, session_url = ?, "
                "response_text = ?, last_error = NULL, updated_at = ? WHERE delivery_id = ?",
                (SENT, attempts, session_id, session_url, response_text, now, delivery_id),
            )

    def mark_retry(self, delivery_id: str, attempts: int, next_attempt_at: float,
                   error: str, response_text: str | None = None, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            self._conn.execute(
                "UPDATE deliveries SET attempts = ?, next_attempt_at = ?, last_error = ?, "
                "response_text = COALESCE(?, response_text), updated_at = ? WHERE delivery_id = ?",
                (attempts, next_attempt_at, error, response_text, now, delivery_id),
            )

    def mark_failed(self, delivery_id: str, attempts: int, error: str,
                    now: float | None = None, response_text: str | None = None) -> None:
        self._mark_stopped(FAILED, delivery_id, attempts, error, now, response_text=response_text)

    def mark_uncertain(self, delivery_id: str, attempts: int, error: str,
                       now: float | None = None, response_text: str | None = None) -> None:
        self._mark_stopped(UNCERTAIN, delivery_id, attempts, error, now, response_text=response_text)

    def _mark_stopped(self, status: str, delivery_id: str, attempts: int, error: str,
                      now: float | None, response_text: str | None = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            self._conn.execute(
                "UPDATE deliveries SET status = ?, attempts = ?, last_error = ?, "
                "response_text = COALESCE(?, response_text), updated_at = ? WHERE delivery_id = ?",
                (status, attempts, error, response_text, now, delivery_id),
            )

    def prune(self, older_than_seconds: float, now: float | None = None) -> int:
        now = time.time() if now is None else now
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM deliveries WHERE status != ? AND updated_at < ?",
                (PENDING, now - older_than_seconds),
            )
            return cur.rowcount

def _to_delivery(row: sqlite3.Row | None) -> Delivery | None:
    if row is None:
        return None
    keys = set(row.keys())
    return Delivery(
        delivery_id=row["delivery_id"],
        event=row["event"],
        text=row["text"],
        payload_json=row["payload_json"] if "payload_json" in keys else None,
        response_text=row["response_text"] if "response_text" in keys else None,
        status=row["status"],
        attempts=row["attempts"],
        next_attempt_at=row["next_attempt_at"],
        created_at=row["created_at"],
        session_id=row["session_id"],
        session_url=row["session_url"],
        last_error=row["last_error"],
    )
