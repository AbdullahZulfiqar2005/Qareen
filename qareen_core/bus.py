"""Bounded, non-blocking in-process pub/sub bus for authenticated SSE streams."""

import json
import queue
import threading


class EventBus:
    """Thread-safe event bus with strict subscriber caps and drop-oldest backpressure."""

    def __init__(self, max_subscribers=4, queue_size=32):
        self.max_subscribers = max_subscribers
        self.queue_size = queue_size
        self._lock = threading.Lock()
        self._subscribers = set()
        self._closed = False

    def subscribe(self):
        with self._lock:
            if self._closed or len(self._subscribers) >= self.max_subscribers:
                return None
            q = queue.Queue(maxsize=self.queue_size)
            self._subscribers.add(q)
            return q

    def unsubscribe(self, q):
        with self._lock:
            self._subscribers.discard(q)

    def publish(self, event_name, payload=None):
        frame = f"event: {event_name}\ndata: {json.dumps(payload or {})}\n\n".encode("utf-8")
        with self._lock:
            if self._closed:
                return
            subscribers = list(self._subscribers)
        for q in subscribers:
            try:
                q.put_nowait(frame)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(frame)
                except queue.Full:
                    pass

    def close(self):
        with self._lock:
            self._closed = True
            subscribers = list(self._subscribers)
            self._subscribers.clear()
        for q in subscribers:
            try:
                q.put_nowait(None)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(None)
                except (queue.Empty, queue.Full):
                    pass

    def active_count(self):
        with self._lock:
            return len(self._subscribers)
