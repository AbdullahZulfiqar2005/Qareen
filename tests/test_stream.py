import queue

from qareen_core.bus import EventBus


def test_event_bus_publish_and_backpressure():
    bus = EventBus(max_subscribers=2, queue_size=2)
    q1 = bus.subscribe()
    q2 = bus.subscribe()
    # Third subscriber is rejected to protect HTTP worker pool
    assert bus.subscribe() is None
    assert bus.active_count() == 2

    bus.publish("event_ingested", {"id": 1})
    bus.publish("event_ingested", {"id": 2})
    bus.publish("event_ingested", {"id": 3})  # Drops oldest (#1) without blocking

    first = q1.get_nowait().decode()
    second = q1.get_nowait().decode()
    assert '"id": 2' in first
    assert '"id": 3' in second
    assert q1.empty()

    bus.unsubscribe(q2)
    assert bus.active_count() == 1
    bus.close()
    assert q1.get_nowait() is None
    assert bus.subscribe() is None


def test_event_bus_unsubscribe_allows_new_subscriber():
    bus = EventBus(max_subscribers=1, queue_size=4)
    q = bus.subscribe()
    assert bus.subscribe() is None
    bus.unsubscribe(q)
    q2 = bus.subscribe()
    assert q2 is not None
    bus.publish("ping", {"ok": True})
    assert b"event: ping" in q2.get(timeout=1)
    bus.close()
    assert q2.get(timeout=1) is None
    with_empty = False
    try:
        q2.get_nowait()
    except queue.Empty:
        with_empty = True
    assert with_empty
