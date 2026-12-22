"""Small in-process publish/subscribe bus plus ring log handler used by the API."""
from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from typing import Any


class EventBus:
    """Fan-out bus for SSE clients.  Slow subscribers drop old events."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: set[queue.Queue] = set()
        self._seq = 0

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=1000)
        with self._lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subs.discard(q)

    def publish(self, topic: str, payload: Any = None) -> None:
        with self._lock:
            self._seq += 1
            event = {"seq": self._seq, "topic": topic, "ts": time.time(), "data": payload}
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(event)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(event)
                except queue.Full:
                    pass


class RingLogHandler(logging.Handler):
    """Keeps the last N log records and forwards them to the event bus."""

    def __init__(self, bus: EventBus | None = None, capacity: int = 1500) -> None:
        super().__init__()
        self.bus = bus
        self.records: deque[dict] = deque(maxlen=capacity)
        self._lock = threading.Lock()
        self._id = 0
        self.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
        except Exception:  # pragma: no cover - defensive
            return
        with self._lock:
            self._id += 1
            entry = {
                "id": self._id,
                "ts": record.created,
                "level": record.levelname,
                "name": record.name,
                "msg": record.getMessage(),
                "line": msg,
            }
            self.records.append(entry)
        if self.bus is not None:
            self.bus.publish("log", entry)

    def tail(self, since_id: int = 0, limit: int = 300) -> list[dict]:
        with self._lock:
            items = [r for r in self.records if r["id"] > since_id]
        if limit and len(items) > limit:
            items = items[-limit:]
        return items


def setup_logging(bus: EventBus, level: int = logging.INFO, console: bool = True) -> RingLogHandler:
    root = logging.getLogger("goc")
    root.setLevel(level)
    root.handlers.clear()
    root.propagate = False
    ring = RingLogHandler(bus)
    root.addHandler(ring)
    if console:
        sh = logging.StreamHandler()
        sh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%H:%M:%S"))
        root.addHandler(sh)
    return ring
